"""Windows file-association entry point for the current source checkout."""

from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    from app.main import main as open_app

    return open_app(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
