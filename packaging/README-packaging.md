# exe 化と MSIX 化

`packaging/build.ps1` が、exe 化（PyInstaller）から MSIX 化までを行う。
手元の Windows でも、GitHub Actions（`.github/workflows/windows-build.yml`）でも同じスクリプトを使う。

## ファイル

| ファイル | 役割 |
|---|---|
| `entry.py` | exe の入口（GUI を起動するだけ） |
| `ltl-prep.spec` | PyInstaller の設定。onedir・コンソールなし・UPX なし。フォントとライセンス文書を同梱 |
| `AppxManifest.xml` | MSIX のマニフェスト。能力は runFullTrust だけ |
| `assets/` | アイコン一式（案C「分けて振る」。`tools/make_icons.py` で作る） |
| `build.ps1` | ビルド手順の本体 |
| `../tools/check_bundle.py` | exe 一式の中身の検査 |
| `../tools/gen_thirdparty.py` | 第三者ライセンス一覧の生成 |
| `../tools/fetch_ocr_models.py` | ローカルOCRのモデルの取得（ハッシュで固定） |

## build.ps1 がすること

1. `uv sync --frozen --no-dev --group build`：ロックどおりに入れる（開発用は入れない）
2. `fetch_ocr_models.py` で OCR のモデル（PP-OCRv6 small）を PyPI の rapidocr のホイールから取り出す。ホイールとモデルは SHA-256 で固定し、違えば止める。モデルはリポジトリに入れない
3. 第三者ライセンス一覧を、このビルド環境の Python・ライブラリで作り直す
4. PyInstaller で exe 化
5. `check_bundle.py` で中身を検査（止まったら理由が出る）
   - 入れない方針のモジュール（テスト用・開発用・tkinter・MCP・Qt の通信機能）がない
   - フォント・ライセンス文書・OCRのモデルが入っている
   - C 拡張・DLL が、第三者ライセンス一覧で扱っているものだけ（一覧にない部品＝表示漏れなので止める）
6. exe を起動して、10秒後も動いていることを確かめる
7. MSIX のレイアウトを組み、マニフェストに版（`ltl_prep.__version__` + `.0`）を書き込む
8. `makeappx` で `packaging/out/ltl-prep-<版>.msix` を作る
9. `packaging/test-cert.pfx` があればローカル検証用に署名する（Store 提出は未署名でよい）

## 手元の Windows でビルドする

必要なもの：uv、Windows SDK（makeappx.exe）。Python は `.python-version` の版を uv が用意する。

```powershell
pwsh -File packaging\build.ps1
```

ビルドすると `src/ltl_prep/licenses/THIRDPARTY_LICENSES.txt` が Windows 環境の内容に書き換わる。
差分が出るのは想定どおり（コミットするかは版を出すときに決める）。

## GitHub でビルドする

PR・main への push で、Windows 上のテスト → ビルドが動く（確認だけで、ファイルは残さない）。
成果物はリリースの下書きにだけ付く（下書きは書き込み権限のある人にしか見えない）。
Actions の Artifacts には残さない。公開リポジトリの Artifacts は GitHub にログインした人なら誰でも
落とせるため（下書きを作るときの受け渡しに数分だけ使い、すぐ消す）。

- `ltl-prep-<版>.msix`：Store 提出用（未署名）
- `ltl-prep-<版>-win-x64.zip`：exe 一式
- `THIRDPARTY_LICENSES.txt`：このビルドで作った第三者ライセンス一覧（中身の確認用）

`v2.0.0` のようなタグを push すると、成果物を添付したリリースの下書きができる（公開は手動）。
PC にリポジトリがないときは、GitHub の画面の **Actions → windows-build → Run workflow** で、
枝に `main` を選び、`release_tag` に `v2.0.0` のように入れて実行する。テストとビルドが通ったら、
その main のコミットにタグを打ち、同じ下書きを作る（タグがアプリの版と違う・main 以外・既にある、なら止まる）。
GitHub の「Draft a new release」からタグを作る方法は使わない（自動の下書きとぶつかる）。
Store に出す版には必ずタグを打つ（「このソフトについて」のソースへのリンク先になる）。
下書きを公開すると、`strip-release-files.yml` が .msix・.zip を外す（公開した Release に付くのはソースと
第三者ライセンス一覧だけ）。

## Store に出す前に置き換えるもの

統合版は、Store の既存の出品「証拠番号付与ツール」（Store ID 9PM38HPWFNGJ）の**更新**として出す
（購入済みの人に無料で届けるため。新しい出品は作らない）。

- `AppxManifest.xml` の Identity `Name`・`Publisher` と `PublisherDisplayName` は、**番号付与ツールの出品**の
  Partner Center「Product identity」の値を入れてある（2026-12-08。テストで固定）。
  1文字でも違うと別のアプリになり、購入済みの人に更新として届かない。
- `AppxManifest.xml` の `DisplayName`：予約した名前と完全一致（今は「LTL 書証準備ツール」。
  変えるなら `gui/main_window.py` の `APP_TITLE` も合わせる。テストが一致を確かめている）

## アイコンを作り直すとき

`tools/make_icons.py` の絵を直し、Noto Sans CJK JP の Black を指定して実行する（番号の数字に使う）。

```
uv run --with pillow==13.0.0 python tools/make_icons.py <NotoSansCJK-Black.ttc> 0
```

ファイル名と大きさは変えない（マニフェストが参照し、テストが大きさを確かめている）。
`AppTileIcon_300x300.png` と `AppTileIcon_71x71.png` は Store の掲載用で、MSIX には入れない。

## 版を上げるとき

統合版は 2.0.0 から始める（番号付与ツールの 1.x より上でないと、購入済みの人に更新として届かない）。

`pyproject.toml` の `version` と `src/ltl_prep/__init__.py` の `__version__` を同じ値にする（テストが一致を確かめる）。
マニフェストの `Version` は `0.0.0.0` のまま（build.ps1 が書き込む）。
