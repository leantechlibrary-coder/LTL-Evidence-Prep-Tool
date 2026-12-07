# LTL 書証準備ツール — exe 化（PyInstaller）と MSIX 化
#
# 使い方（リポジトリ直下で）:  pwsh -File packaging\build.ps1
#   GitHub Actions（.github/workflows/windows-build.yml）からも同じスクリプトを呼ぶ。
#
# 必要なもの:
#   - uv（Python 3.14.x は .python-version の版を uv が用意する）
#   - Windows SDK（makeappx.exe。署名するなら signtool.exe）
#   - 署名（任意）: packaging\test-cert.pfx を置くとローカル検証用に署名する。
#     Store に出すときは不要（Store が署名する）。パスワードは環境変数 LTL_PFX_PASSWORD。
#
# 流れ: 依存をロックどおりに入れる → 第三者ライセンス一覧を作り直す → exe 化 → 中身を検査
#       → 起動の確認 → MSIX のレイアウトを組む → makeappx → （任意で）署名
$ErrorActionPreference = "Stop"
# ここから動かす Python は UTF-8 で入出力する（英語版 Windows の既定 cp1252 では日本語を表示できない）
$env:PYTHONUTF8 = "1"

function Assert-ExitCode($what) {
  if ($LASTEXITCODE -ne 0) { throw "$what が失敗しました（終了コード $LASTEXITCODE）" }
}

$App   = "ltl-prep"
$Pkg   = Split-Path -Parent $MyInvocation.MyCommand.Path   # packaging\
$Root  = Split-Path -Parent $Pkg                            # リポジトリ直下
$Stage = Join-Path $Pkg "stage"
$Out   = Join-Path $Pkg "out"
$Dist  = Join-Path $Root "dist\$App"
Set-Location $Root

function Find-SdkTool($name) {
  $p = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\bin\*\x64\$name" -ErrorAction SilentlyContinue |
       Sort-Object FullName | Select-Object -Last 1 -Expand FullName
  if (-not $p) { throw "$name が見つかりません（Windows SDK を入れてください）" }
  return $p
}

# 1) 依存をロックどおりに入れる（開発用は入れない。ロックと pyproject がずれていたら止まる）
& uv sync --frozen --no-dev --group build
Assert-ExitCode "uv sync"
$Version = (& uv run --frozen --no-dev --group build python -c "import ltl_prep; print(ltl_prep.__version__)").Trim()
Assert-ExitCode "版の読み取り"
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw "版の形式が想定外です: $Version" }
$MsixVersion = "$Version.0"   # MSIX は4桁。4桁目は常に 0（Store の決まり）
Write-Host "版: $Version（MSIX: $MsixVersion）"

# 1b) OCRのモデルを取ってくる（ハッシュで固定。置いてあって合っていれば何もしない）
& uv run --frozen --no-dev --group build python tools/fetch_ocr_models.py
Assert-ExitCode "OCRのモデルの取得"

# 2) 第三者ライセンス一覧を、このビルド環境の Python・ライブラリで作り直す
#    （Windows 版 Python の LICENSE.txt には同梱の OpenSSL 等の条件が追加されているため）
& uv run --frozen --no-dev --group build python tools/gen_thirdparty.py
Assert-ExitCode "第三者ライセンス一覧の作成"

# 3) exe 化
Remove-Item (Join-Path $Root "build"), (Join-Path $Root "dist") -Recurse -Force -ErrorAction SilentlyContinue
& uv run --frozen --no-dev --group build pyinstaller --noconfirm --clean (Join-Path $Pkg "ltl-prep.spec")
Assert-ExitCode "PyInstaller"

# 4) 中身の検査（入れない方針のモジュール、同梱ファイル、ライセンス一覧で扱っていない部品）
& uv run --frozen --no-dev --group build python tools/check_bundle.py $Dist (Join-Path $Root "build\ltl-prep\PYZ-00.toc")
Assert-ExitCode "exe の中身の検査"

# 5) 起動の確認：exe を起動して10秒たっても動いていれば成功とし、終わらせる
#    （DLL の取りこぼしなどは、ここで「すぐ終了する」形で見つかる）
$proc = Start-Process -FilePath (Join-Path $Dist "$App.exe") -PassThru
Start-Sleep -Seconds 10
if ($proc.HasExited) { throw "exe が起動直後に終了しました（終了コード $($proc.ExitCode)）" }
Stop-Process -Id $proc.Id -Force
Write-Host "起動の確認: OK"

# 6) MSIX のレイアウトを組む（exe 一式 + マニフェスト + アセット）
Remove-Item $Stage -Recurse -Force -ErrorAction SilentlyContinue
Copy-Item $Dist $Stage -Recurse
New-Item -ItemType Directory -Force -Path (Join-Path $Stage "Assets") | Out-Null
foreach ($a in @("Square150x150Logo.png", "Square44x44Logo.png", "StoreLogo.png", "Wide310x150Logo.png")) {
  Copy-Item (Join-Path $Pkg "assets\$a") (Join-Path $Stage "Assets\$a")
}
#    マニフェストの版を書き込む（XML として扱い、文字列置換はしない）
[xml]$manifest = Get-Content (Join-Path $Pkg "AppxManifest.xml") -Encoding UTF8
if ($manifest.Package.Identity.Version -ne "0.0.0.0") { throw "AppxManifest.xml の Version は 0.0.0.0 のままにしてください" }
$manifest.Package.Identity.Version = $MsixVersion
$manifest.Save((Join-Path $Stage "AppxManifest.xml"))

# 7) パッケージ化
New-Item -ItemType Directory -Force -Path $Out | Out-Null
$msix = Join-Path $Out "$App-$Version.msix"
Remove-Item $msix -ErrorAction SilentlyContinue
$makeappx = Find-SdkTool "makeappx.exe"
& $makeappx pack /d $Stage /p $msix /o
Assert-ExitCode "makeappx"

# 8) 署名（ローカル検証用。Store に出すときは不要）
#    自己署名証明書の Subject は AppxManifest の Publisher と完全一致が必須。
$pfx = Join-Path $Pkg "test-cert.pfx"
if (Test-Path $pfx) {
  if (-not $env:LTL_PFX_PASSWORD) { throw "test-cert.pfx のパスワード（LTL_PFX_PASSWORD）がありません" }
  $signtool = Find-SdkTool "signtool.exe"
  & $signtool sign /fd SHA256 /f $pfx /p $env:LTL_PFX_PASSWORD $msix
  Assert-ExitCode "signtool"
  Write-Host "署名済み: $msix"
} else {
  Write-Host "未署名: $msix（Store に出すときはこのままでよい）"
}

# exe を直接使う人向けの zip（MSIX を使わない場合）
Compress-Archive -Path "$Dist\*" -DestinationPath (Join-Path $Out "$App-$Version-win-x64.zip") -Force
Write-Host "完了: $Out"
