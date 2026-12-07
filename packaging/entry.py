"""exe（PyInstaller）の入口。GUI を起動する。"""

import os
import sys

# onnxruntime（ローカルOCR）の公式版はテレメトリが既定でオン。読み込まれる前に止める
# （ORT_DISABLE_TELEMETRY=1 なら送信の部品も端末IDも作られない。core/ocr.py でも設定する）
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

from ltl_prep.gui.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
