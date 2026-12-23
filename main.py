"""拡張ファイル（Claude Desktop）とプラグイン（Claude Code）から起動するときの入口。

ai-memory 自体はインストールせず、隣の src をそのまま読む。インストールの組み立てに使う部品を
取ってこなくてよく、置き場所のパスにどんな文字があっても動く。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from ai_memory.server import main  # noqa: E402 上の行で場所を足してから読む

if __name__ == "__main__":
    main()
