# LTL-Evidence-Prep-Tool

書証準備ツール（PDF分割・証拠番号付与・証拠説明書作成支援・ファイル名変換の統合版）。Microsoft Store で販売する Windows デスクトップアプリ。

## 前提

- 設計の全体像は `docs/design.md`。判断の経緯は `docs/notes.md`。
- 移行元は leantechlibrary-coder の4リポジトリ（Splitter / Marker / Schedule / Filename）。
- Python + PyQt6 + PyMuPDF。PyMuPDF が AGPL v3 のため本リポジトリも AGPL v3。

## 方針（堅牢性が最優先）

- 外に出すものを最小にする。ネットワーク通信は `ai/` 配下の許可済みエンドポイント（Anthropic / Google / OpenAI / Bedrock、および自PC内の Ollama・LM Studio）だけ。Ollama・LM Studio の接続先は 127.0.0.1 / localhost の決まったポート（11434 / 1234）に固定し、任意のURLは受け付けない。テレメトリ・自動更新・外部フォント取得は入れない。
- 保存するものを最小にする。APIキー等の秘密情報は Windows 資格情報マネージャーにだけ保存する。使えなければ保存せず、起動中だけメモリに保持する。平文ファイルや自作の暗号化は使わない。
- 暗号は自作しない。TLS と OS の仕組みに任せる。
- 元ファイルは絶対に変更しない。出力は上書きしない（新しいフォルダか、作業フォルダの中の新しい名前に書く）。置き換わった出力は消さずに作業フォルダの「旧版」へ移す。
- AI に送る前に、送る内容（ファイル名・ページ）を画面で見せて確認を取る。
- AI の返答は、決めたスキーマで検証してから使う。
- 依存ライブラリはバージョンを固定する。新しい依存の追加は notes.md に理由を書いてから。
- 処理（`core/`）は GUI から独立させ、pytest でテストする。
- 依存を変えたら `tools/gen_thirdparty.py` で第三者ライセンス一覧を作り直す。Store に出す版は、ビルドする Windows 環境で作り直してから包む。
- exe・MSIX のビルドは `packaging/build.ps1` だけで行う（手元も GitHub Actions も同じ）。exe の中身は `tools/check_bundle.py` で検査する。
- Store に出す版には GitHub のタグ `v<版>` を打つ（「このソフトについて」のソースへのリンク先）。

## 記録ルール

- このファイルには方針・ルール・前提だけを短く書く。
- 作業ログと判断の経緯は `docs/notes.md` に日付つきで追記する。
- セッションの終わりに、その日決めたことと理由を `docs/notes.md` に追記してコミットする。
- 経緯が必要なときは `docs/notes.md` を読む。
