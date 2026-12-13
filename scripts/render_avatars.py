#!/usr/bin/env python3
"""Leave the committed assistant portraits in place.

The market avatars are the character portraits checked in at:

- agents/engineering/avatar.png
- agents/knowledge/avatar.png
- agents/operations/avatar.png

This script used to draw symbol icons into those paths. It no longer writes
them, so a later run does not replace the portraits.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AVATARS = (
    ROOT / "agents/engineering/avatar.png",
    ROOT / "agents/knowledge/avatar.png",
    ROOT / "agents/operations/avatar.png",
)


def main() -> int:
    missing = [path.relative_to(ROOT) for path in AVATARS if not path.is_file()]
    if missing:
        print("missing portraits: " + ", ".join(str(path) for path in missing), file=sys.stderr)
        return 1
    print("leaving committed portraits in place")
    return 0


if __name__ == "__main__":
    sys.exit(main())
