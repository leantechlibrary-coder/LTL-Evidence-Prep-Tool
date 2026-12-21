#!/usr/bin/env bash
# 作業が「終わった」と言ってよいかを決めるチェック。CIも同じものを回す。
# 通れば0、どこかで失敗すれば0以外で終わる。
# 先に `uv sync --frozen` で依存を入れておく（OCRのテストはモデルも要る: tools/fetch_ocr_models.py）。
set -euo pipefail
cd "$(dirname "$0")/.."

export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-offscreen}"  # 画面のテストを窓なしで回す
export PYTHONIOENCODING=utf-8  # Windowsで日本語を表示するため（ファイルの読み書きの既定は変えない）

echo "== テスト =="
if command -v uv >/dev/null 2>&1; then
  # 依存は uv.lock どおり（ずれていたら止まる）
  uv run --frozen pytest -q -rs
else
  echo "uv が見つかりません。uv を入れて uv sync --frozen を実行してください" >&2
  exit 1
fi
