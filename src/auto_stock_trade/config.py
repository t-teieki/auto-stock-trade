"""設定値（環境変数で上書きできるもの）。"""

from __future__ import annotations

import os
from pathlib import Path


def db_path() -> Path:
    """SQLite の DB ファイルの場所。

    `/mnt/c`（Windows 側）に置くと SQLite のファイルロックが不安定になりうるため、
    既定では WSL 側の `~/.local/share/auto-stock-trade/market.db` に置く（D-19）。
    環境変数 AST_DB_PATH で変えられる（GitHub Actions などで使う）。
    """
    if env := os.environ.get("AST_DB_PATH"):
        return Path(env).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "auto-stock-trade" / "market.db"
