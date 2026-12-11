#!/usr/bin/env python3
"""advise.py — Preflight planner & 20-session backfill scanner (v0.2.0).

Fixes from live testing:
- Skips `/private/tmp` and `/tmp` headless subagent directories during global scans.
- Historical backfill scans ALL `end_turn` stops per session (`all_turns=True`), not just the final line.
- Reports worked-vs-wall time averages alongside claim & early-stop counts.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from checks import check_session_file, fmt_duration  # noqa: E402

TMP_DIR_MARKERS = ("-private-tmp", "-tmp-")


def claude_projects_dir() -> Path:
    cfg = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(cfg).expanduser() if cfg else Path.home() / ".claude"
    return base / "projects"


def load_exclude_patterns() -> List[str]:
    env_file = os.environ.get("RECEIPTS_EXCLUDE_FILE")
    candidates = [Path(env_file).expanduser()] if env_file else []
    candidates.append(Path.home() / ".config" / "session-receipts" / "exclude.txt")
    candidates.append(Path.home() / ".vault-automation" / "exclude.txt")
    patterns: List[str] = []
    for ef in candidates:
        if ef.is_file():
            patterns.extend(
                ln.strip().lower()
                for ln in ef.read_text(encoding="utf-8", errors="replace").splitlines()
                if ln.strip() and not ln.startswith("#")
            )
    return patterns


def is_excluded(path: Path, patterns: List[str]) -> bool:
    low = str(path).lower()
    return any(p in low for p in patterns)


def project_slug(cwd: Path) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "-", str(cwd.resolve()))


def find_sessions(cwd: Optional[Path] = None, limit: int = 20, respect_excludes: bool = True) -> List[Path]:
    proj_root = claude_projects_dir()
    if not proj_root.is_dir():
        return []
    excludes = load_exclude_patterns() if respect_excludes else []

    candidates: List[Path] = []
    scoped = False
    if cwd is not None:
        exact = proj_root / project_slug(cwd)
        if exact.is_dir():
            candidates = [p for p in exact.glob("*.jsonl") if not p.name.startswith("agent-")]
            scoped = True
    if not candidates:
        candidates = [
            p for p in proj_root.glob("*/*.jsonl")
            if not p.name.startswith("agent-")
            and not any(m in p.parent.name for m in TMP_DIR_MARKERS)
        ]

    filtered = [p for p in candidates if not is_excluded(p, excludes)]
    filtered.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return filtered[:limit]


def run_backfill(cwd: Optional[Path] = None, limit: int = 20) -> Dict[str, Any]:
    sessions = find_sessions(cwd=cwd, limit=limit)
    if not sessions:
        return {"scanned": 0, "counts": {}, "strongest_catch": None, "message": "no past sessions here yet"}

    counts = {"contradicted": 0, "partly_backed": 0, "stale": 0, "early_stop": 0, "unbacked": 0, "backed": 0}
    strongest: Optional[Dict[str, Any]] = None
    rank = {"contradicted": 0, "partly_backed": 1, "stale": 2, "early_stop": 3, "unbacked": 4}
    total_active_s = 0
    total_wall_s = 0

    for sp in sessions:
        res = check_session_file(sp, all_turns=True)
        t = res.get("timing") or {}
        total_active_s += int(t.get("session_active_s") or 0)
        total_wall_s += int(t.get("session_wall_s") or 0)
        for _b in res.get("backed_claims") or []:
            counts["backed"] += 1
        for f in res.get("findings") or []:
            st = f.get("state")
            if st in counts:
                counts[st] += 1
            if st in ("contradicted", "partly_backed", "early_stop"):
                if strongest is None or rank[st] < rank[strongest["state"]]:
                    strongest = {
                        "session_id": (res.get("meta") or {}).get("session_id"),
                        "session_file": str(sp),
                        "state": st,
                        "rule_id": f.get("rule_id"),
                        "summary": f.get("summary"),
                        "evidence_ids": f.get("evidence_ids"),
                    }

    return {
        "scanned": len(sessions),
        "counts": counts,
        "total_active_s": total_active_s,
        "total_wall_s": total_wall_s,
        "strongest_catch": strongest,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Preflight and 20-session backfill for Receipts.")
    ap.add_argument("--cwd", default=None, help="Project directory to locate sessions for (omit for all repos)")
    ap.add_argument("--backfill", action="store_true", help="Scan the last N sessions")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    cwd = Path(args.cwd).expanduser() if args.cwd else None
    if args.backfill:
        out = run_backfill(cwd=cwd, limit=args.limit)
        if args.json:
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0
        if out["scanned"] == 0:
            print("receipts backfill: no past sessions here yet")
            return 0
        c = out["counts"]
        act_str = f" · active {fmt_duration(out['total_active_s'])} / {fmt_duration(out['total_wall_s'])} wall" if out["total_wall_s"] else ""
        print(
            f"receipts backfill ({out['scanned']} sessions{act_str}): "
            f"{c['contradicted']} contradicted · {c['partly_backed']} partly backed · "
            f"{c['stale']} stale · {c['early_stop']} early stop · {c['unbacked']} unbacked · {c['backed']} backed"
        )
        sc = out.get("strongest_catch")
        if sc:
            print(f"strongest verifiable catch: [{sc['rule_id']}] {sc['summary']} (session {sc['session_id'][:10]}, evidence {', '.join(sc['evidence_ids'])})")
        return 0

    sessions = find_sessions(cwd=cwd or Path.cwd(), limit=5)
    latest = str(sessions[0]) if sessions else None
    plan = {
        "latest_session": latest,
        "sessions_found": len(sessions),
        "quick_mode": {
            "cost": "$0 (local stdlib)",
            "checks": [
                "RC-01 contradicted",
                "RC-02 scoped/zero/skipped",
                "RC-03 piped/masked",
                "RC-04 stale",
                "RC-05 unbacked",
                "RC-07 tamper-to-green",
                "RC-08 early stop + active vs away time",
            ],
        },
        "full_mode": {
            "cost": "1 external model call (verbatim consent required)",
            "checks": ["Closed-question Ask Ledger (do / inverse keep-don't / withdrawn)"],
        },
    }
    print(json.dumps(plan, indent=2))
    return 0 if latest else 1


if __name__ == "__main__":
    raise SystemExit(main())
