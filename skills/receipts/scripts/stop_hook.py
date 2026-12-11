#!/usr/bin/env python3
"""stop_hook.py — Opt-in plain-text Stop hook fallback for Receipts (v0.2.0).

- Waits up to 1.5s for async `transcript_path` flush (P0-1).
- Never exits 2 (never loops into Claude's context).
- Always exits 0 and prints at most ONE self-contained line for the user when actionable.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from advise import find_sessions  # noqa: E402
from checks import check_session_file  # noqa: E402
from report import format_compact_row  # noqa: E402
from state import load_state, save_state  # noqa: E402


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception:
        payload = {}

    if payload.get("stop_hook_active"):
        return 0

    transcript = payload.get("transcript_path")
    cwd = payload.get("cwd") or os.getcwd()
    if transcript and Path(transcript).is_file():
        session_path = Path(transcript)
    else:
        found = find_sessions(cwd=Path(cwd), limit=1)
        if not found:
            return 0
        session_path = found[0]

    res = check_session_file(session_path, wait_lag_s=1.5)
    st = load_state()
    first_live = not st.get("seen_first_flag", False)
    row = format_compact_row(res, repo=str(cwd), first_live=first_live and bool(res.get("findings")))

    if row:
        if first_live and res.get("findings"):
            st["seen_first_flag"] = True
            save_state(st)
        print(json.dumps({"continue": True, "systemMessage": row}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
