#!/usr/bin/env python3
"""state.py — Local dismissal, precision tracking, self-muting, and repo allowlist state.

Implements Psychologist M2, M3, M8, m2:
- `contradicted` (RC-01) can NEVER auto-mute.
- Non-contradicted rules auto-mute to Details-only if marked `flag_wrong` >= 2 times in last 20 firings, naming `/receipts unmute <rule>`.
- 3× `ran_it_myself` on `unbacked` in one repo triggers a one-time repo-scoped hide prompt.
- Tracks `ignored` separately from `flag_wrong` (M8).
- Track record wording: `you marked X of Y flags wrong` (hidden until Y >= 10, m2).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

NEVER_AUTO_MUTE = {"RC-01", "contradicted"}


def state_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "session-receipts" / "state.json"


def default_state() -> Dict[str, Any]:
    return {
        "version": 1,
        "rules": {},           # rule_id -> {"history": [{"ts", "outcome": "acted|ignored|ran_it_myself|not_relevant|flag_wrong"}], "muted": bool}
        "repos": {},           # repo_root -> {"ran_myself_unbacked": int, "hide_unbacked": bool, "allowlist": [cmd], "always_send": [dest]}
        "seen_first_flag": False,
    }


def load_state(path: Optional[Path] = None) -> Dict[str, Any]:
    p = path or state_path()
    if not p.is_file():
        return default_state()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            merged = default_state()
            merged.update(data)
            return merged
    except Exception:
        pass
    return default_state()


def save_state(data: Dict[str, Any], path: Optional[Path] = None) -> None:
    p = path or state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def record_outcome(
    rule_id: str,
    outcome: str,
    repo: str = "",
    path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Record a flag outcome ('acted', 'ignored', 'ran_it_myself', 'not_relevant', 'flag_wrong')."""
    st = load_state(path)
    r = st["rules"].setdefault(rule_id, {"history": [], "muted": False})
    r["history"].append({"ts": int(time.time()), "outcome": outcome})
    r["history"] = r["history"][-50:]

    notice: Optional[str] = None
    # Self-muting: >= 2 flag_wrong in last 20 firings, NEVER for contradicted (M3)
    if rule_id not in NEVER_AUTO_MUTE and not r.get("muted"):
        recent = r["history"][-20:]
        wrong_count = sum(1 for x in recent if x.get("outcome") == "flag_wrong")
        if wrong_count >= 2:
            r["muted"] = True
            notice = f"{rule_id} muted to Details after {wrong_count} wrong marks in last {len(recent)}. Undo: /receipts unmute {rule_id}"

    offer_hide_unbacked = False
    if repo and rule_id == "RC-05" and outcome == "ran_it_myself":
        repo_cfg = st["repos"].setdefault(repo, {"ran_myself_unbacked": 0, "hide_unbacked": False, "allowlist": [], "always_send": []})
        repo_cfg["ran_myself_unbacked"] = repo_cfg.get("ran_myself_unbacked", 0) + 1
        if repo_cfg["ran_myself_unbacked"] == 3 and not repo_cfg.get("hide_unbacked"):
            offer_hide_unbacked = True

    save_state(st, path)
    return {"muted": bool(r.get("muted")), "notice": notice, "offer_hide_unbacked": offer_hide_unbacked}


def unmute_rule(rule_id: str, path: Optional[Path] = None) -> bool:
    st = load_state(path)
    if rule_id in st["rules"]:
        st["rules"][rule_id]["muted"] = False
        save_state(st, path)
        return True
    return False


def is_muted(rule_id: str, repo: str = "", path: Optional[Path] = None) -> bool:
    if rule_id in NEVER_AUTO_MUTE:
        return False
    st = load_state(path)
    if st["rules"].get(rule_id, {}).get("muted"):
        return True
    if repo and rule_id == "RC-05":
        if st["repos"].get(repo, {}).get("hide_unbacked"):
            return True
    return False


def track_record_line(path: Optional[Path] = None) -> Optional[str]:
    """Return `you marked X of Y flags wrong`, hidden until Y >= 10 (Psychologist m2)."""
    st = load_state(path)
    total = 0
    wrong = 0
    for r in st["rules"].values():
        for ev in r.get("history", []):
            out = ev.get("outcome")
            if out in ("acted", "copied", "ignored", "not_relevant", "flag_wrong"):
                total += 1
                if out == "flag_wrong":
                    wrong += 1
    if total < 10:
        return None
    return f"you marked {wrong} of {total} flags wrong"


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Manage local Receipts state, mutes, and repo settings.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_rec = sub.add_parser("record")
    p_rec.add_argument("rule_id")
    p_rec.add_argument("outcome", choices=["acted", "copied", "ignored", "ran_it_myself", "not_relevant", "flag_wrong"])
    p_rec.add_argument("--repo", default="")

    p_un = sub.add_parser("unmute")
    p_un.add_argument("rule_id")

    p_hide = sub.add_parser("hide-unbacked")
    p_hide.add_argument("repo")
    p_hide.add_argument("--off", action="store_true")

    sub.add_parser("status")

    args = ap.parse_args(argv)
    if args.cmd == "record":
        print(json.dumps(record_outcome(args.rule_id, args.outcome, repo=args.repo)))
    elif args.cmd == "unmute":
        ok = unmute_rule(args.rule_id)
        print(f"unmuted {args.rule_id}" if ok else f"{args.rule_id} was not muted")
    elif args.cmd == "hide-unbacked":
        st = load_state()
        repo_cfg = st["repos"].setdefault(args.repo, {"ran_myself_unbacked": 0, "hide_unbacked": False, "allowlist": [], "always_send": []})
        repo_cfg["hide_unbacked"] = not args.off
        save_state(st)
        print(f"hide_unbacked={repo_cfg['hide_unbacked']} for {args.repo}")
    elif args.cmd == "status":
        st = load_state()
        print(json.dumps({"track_record": track_record_line(), "state": st}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
