#!/usr/bin/env python3
"""scripts/build_zip.py — Package skills/receipts/ into a Claude Desktop-compatible ZIP (<200 files)."""
from __future__ import annotations

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / "skills" / "receipts"
OUT_ZIP = ROOT / "dist" / "receipts-skill.zip"


def main() -> int:
    OUT_ZIP.parent.mkdir(parents=True, exist_ok=True)
    files = sorted(p for p in SKILL_DIR.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    if len(files) >= 200:
        raise RuntimeError(f"ZIP exceeds 200-file Claude Desktop limit ({len(files)})")
    with zipfile.ZipFile(OUT_ZIP, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in files:
            zf.write(p, arcname=str(Path("receipts") / p.relative_to(SKILL_DIR)))
    print(f"Built {OUT_ZIP} ({len(files)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
