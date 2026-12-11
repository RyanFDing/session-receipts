#!/usr/bin/env python3
"""report.py — Deterministic verdict, compact band row, worked-vs-idle timing, baseline diff, and citation gate (v0.2.0)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from checks import check_session_file, fmt_duration  # noqa: E402
from state import is_muted, track_record_line  # noqa: E402

GLYPHS = {
    "contradicted": "✗",
    "partly_backed": "~",
    "stale": "▲",
    "early_stop": "⏸",
    "unbacked": "?",
    "backed": "✓",
    "unknown": "!",
}


def filter_baseline(findings: List[Dict[str, Any]], baseline_path: Optional[Path]) -> List[Dict[str, Any]]:
    if not baseline_path or not baseline_path.is_file():
        return findings
    try:
        known: Set[str] = set(json.loads(baseline_path.read_text(encoding="utf-8")).get("content_ids") or [])
    except Exception:
        return findings
    return [f for f in findings if f.get("content_id") not in known]


def verify_citations(findings: List[Dict[str, Any]], valid_event_ids: Set[str], diff_files: Optional[Set[str]] = None) -> Dict[str, Any]:
    confirmed: List[Dict[str, Any]] = []
    needs_validation: List[Dict[str, Any]] = []
    for f in findings:
        eids = f.get("evidence_ids") or []
        f_file = f.get("file")
        has_valid_ev = any(eid in valid_event_ids for eid in eids)
        has_valid_file = bool(f_file and diff_files and f_file in diff_files)
        if has_valid_ev or has_valid_file:
            confirmed.append(f)
        else:
            copy = dict(f)
            copy["status"] = "needs_validation"
            copy["validation_note"] = "citation did not resolve in events.json or git diff"
            needs_validation.append(copy)
    return {"confirmed": confirmed, "needs_validation": needs_validation}


def format_timing_badge(timing: Dict[str, Any]) -> str:
    """Short factual timing summary: worked time vs waiting-on-you time (threshold 5 min)."""
    worked = timing.get("last_turn_active_s")
    idle = timing.get("idle_since_stop_s")
    if worked is None:
        return ""
    if idle is not None and idle >= 300:
        return f"worked {fmt_duration(worked)} · waiting on you {fmt_duration(idle)}"
    return f"worked {fmt_duration(worked)}"


def format_compact_row(result: Dict[str, Any], repo: str = "", first_live: bool = False) -> str:
    status = result.get("status")
    timing = result.get("timing") or {}
    if status == "silent":
        return ""
    if status == "unknown":
        return f"receipt ! unknown — {result.get('reason', 'could not parse session log')}"

    findings = [f for f in (result.get("findings") or []) if not is_muted(f.get("rule_id", ""), repo=repo)]
    backed = result.get("backed_claims") or []

    if not findings:
        if not backed:
            return ""
        first = backed[0]
        tbadge = format_timing_badge(timing)
        tpart = f" · {tbadge}" if tbadge else ""
        extra = f" (+{len(backed) - 1} more)" if len(backed) > 1 else ""
        return f"receipt · {first['summary']}{extra}{tpart}"

    top = findings[0]
    glyph = GLYPHS.get(top["state"], "?")
    count_prefix = f"({len(findings)}) " if len(findings) > 1 else ""
    suffix = " · Receipts plugin, checks Claude's claims against the session log" if first_live else ""
    return f"receipt {glyph} {count_prefix}{top['summary']}{suffix}"


def format_markdown_report(result: Dict[str, Any], include_harness_facts: bool = False) -> str:
    status = result.get("status")
    meta = result.get("meta") or {}
    timing = result.get("timing") or {}
    findings = result.get("findings") or []
    backed = result.get("backed_claims") or []

    if status == "unknown":
        verdict = f"VERDICT: UNKNOWN ({result.get('reason', 'unreadable transcript')})"
    elif status == "silent":
        verdict = "VERDICT: SILENT (no checkable completion claims or early stops)"
    elif findings:
        by_state: Dict[str, int] = {}
        for f in findings:
            by_state[f["state"]] = by_state.get(f["state"], 0) + 1
        parts = [f"{v} {k.replace('_', ' ')}" for k, v in by_state.items()]
        verdict = f"VERDICT: ACTION NEEDED ({', '.join(parts)})"
    else:
        verdict = f"VERDICT: BACKED ({len(backed)} claim{'s' if len(backed) != 1 else ''} verified against session log)"

    lines = [
        f"# Session Receipt — `{meta.get('session_id', 'unknown')}`",
        "",
        f"**{verdict}**",
        f"Coverage: {meta.get('total_lines', 0)} transcript lines, {len(meta.get('sidechain_files') or [])} subagent log(s), {meta.get('parse_errors', 0)} parse error(s).",
    ]

    if timing.get("session_wall_s") or timing.get("last_turn_active_s") is not None:
        wall = fmt_duration(timing.get("session_wall_s"))
        act = fmt_duration(timing.get("session_active_s"))
        pct = f" ({timing['active_pct']}%)" if timing.get("active_pct") is not None else ""
        tbadge = format_timing_badge(timing)
        lines.append(
            f"Activity: {tbadge or 'n/a'} · session active {act} / {wall} wall{pct} · "
            f"{timing.get('tool_calls', 0)} tool calls · {timing.get('files_edited', 0)} file(s) edited."
        )
    lines.append("")

    tr = track_record_line()
    if tr:
        lines.append(f"Local track record: {tr}.")
        lines.append("")

    if findings:
        lines.append("## Findings (worst first)")
        lines.append("")
        for i, f in enumerate(findings, 1):
            glyph = GLYPHS.get(f["state"], "?")
            eids = ", ".join(f"`{e}`" for e in (f.get("evidence_ids") or []))
            lines.append(f"{i}. **{glyph} [{f['rule_id']} · {f['state'].replace('_', ' ')}]** {f['summary']}")
            lines.append(f"   - Evidence: {eids}")
            lines.append(f"   - Suggested follow-up: _{f['ask_claude_prompt']}_")
        lines.append("")

    if backed:
        lines.append("## Backed Claims")
        lines.append("")
        for b in backed:
            eids = ", ".join(f"`{e}`" for e in (b.get("evidence_ids") or []))
            lines.append(f"- **✓** {b['summary']} ({eids})")
        lines.append("")

    if include_harness_facts:
        lines.append("## Harness Facts (not quality signals)")
        lines.append("")
        lines.append(f"- Models: {', '.join(meta.get('models') or ['none'])}")
        lines.append(f"- Efforts: {', '.join(meta.get('efforts') or ['none'])}")
        lines.append(f"- Disclosed refusals: {len(meta.get('refusals') or [])}")
        lines.append(f"- Thinking blocks dropped (`prefix_binding_mismatch`): {meta.get('thinking_dropped', 0)}")
        lines.append(f"- Cache misses logged: {meta.get('cache_misses', 0)}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Compute deterministic Receipt verdict and formatted output.")
    ap.add_argument("session", help="Path to session .jsonl file")
    ap.add_argument("--format", choices=["compact", "markdown", "json"], default="markdown")
    ap.add_argument("--baseline", help="Optional baseline.json path to filter previously seen findings")
    ap.add_argument("--session-facts", action="store_true")
    ap.add_argument("--write-baseline", help="Write current finding content_ids to baseline.json")
    ap.add_argument("--all-turns", action="store_true")
    ap.add_argument("--no-sidechains", action="store_true")
    args = ap.parse_args(argv)

    res = check_session_file(
        Path(args.session).expanduser(),
        include_sidechains=not args.no_sidechains,
        all_turns=args.all_turns,
    )
    if args.baseline:
        res["findings"] = filter_baseline(res.get("findings") or [], Path(args.baseline))
        if not res["findings"] and res.get("status") == "findings":
            res["status"] = "backed" if res.get("backed_claims") else "silent"

    if args.write_baseline:
        cids = sorted({f["content_id"] for f in (res.get("findings") or []) if f.get("content_id")})
        Path(args.write_baseline).write_text(json.dumps({"content_ids": cids}, indent=2) + "\n", encoding="utf-8")

    if args.format == "json":
        print(json.dumps(res, indent=2, ensure_ascii=False))
    elif args.format == "compact":
        row = format_compact_row(res, repo=(res.get("meta") or {}).get("cwd") or "")
        if row:
            print(row)
    else:
        print(format_markdown_report(res, include_harness_facts=args.session_facts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
