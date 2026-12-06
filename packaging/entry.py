"""exe（PyInstaller）の入口。GUI を起動する。"""

import sys

from ltl_prep.gui.app import main

if __name__ == "__main__":
    sys.exit(main())
