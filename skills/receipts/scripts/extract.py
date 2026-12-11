#!/usr/bin/env python3
"""extract.py — Parse Claude Code JSONL transcripts (+ subagent sidechains) into stable event records.

v0.2.0 upgrades:
- UUID deduplication (prevents double-counting across resume/compaction).
- Async log-lag settling helper (`wait_for_log_settle`, up to 2.0s) for Stop-hook reads.
- Tracks `TodoWrite` / `TaskCreate` / `TaskUpdate` state for `RC-08` early-stop detection.
- Computes deterministic session & last-turn timing (active work time vs wall/away time).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
TODO_TOOLS = {"TodoWrite", "TaskCreate", "TaskUpdate"}
# Cap single intra-turn gap at 5 minutes so human approval pauses don't count as agent work time
MAX_ACTIVE_STEP_SECONDS = 300


def event_id(line_no: int, raw_line: str, prefix: str = "E") -> str:
    digest = hashlib.sha256(raw_line.encode("utf-8", errors="replace")).hexdigest()[:8]
    return f"{prefix}-{line_no}-{digest}"


def parse_iso(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except Exception:
        return None


def wait_for_log_settle(path: Path, max_wait_s: float = 2.0, poll_s: float = 0.15) -> bool:
    """Wait briefly for async JSONL writes to flush at Stop time (P0 log-lag mitigation)."""
    if max_wait_s <= 0:
        return path.is_file()
    deadline = time.monotonic() + max_wait_s
    last_size = -1
    stable_ticks = 0
    while time.monotonic() < deadline:
        if not path.is_file():
            time.sleep(poll_s)
            continue
        try:
            sz = path.stat().st_size
        except OSError:
            return False
        if sz == last_size and sz > 0:
            stable_ticks += 1
            if stable_ticks >= 2:
                return True
        else:
            last_size = sz
            stable_ticks = 0
        time.sleep(poll_s)
    return path.is_file()


def find_sidechain_files(session_path: Path) -> List[Path]:
    session_id = session_path.stem
    parent = session_path.parent
    candidates: List[Path] = []
    sub_dir = parent / session_id / "subagents"
    if sub_dir.is_dir():
        candidates.extend(sorted(sub_dir.glob("*.jsonl")))
    for p in sorted(parent.glob("agent-*.jsonl")):
        try:
            with p.open("r", encoding="utf-8", errors="replace") as fh:
                head = fh.read(2048)
            if session_id in head:
                candidates.append(p)
        except OSError:
            continue
    return candidates


def _extract_tool_result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return str(content or "")


def _extract_edit_paths(tool_name: str, tool_input: Dict[str, Any]) -> List[str]:
    paths: List[str] = []
    for key in ("file_path", "path", "notebook_path"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            paths.append(val.strip())
    if tool_name == "MultiEdit" and isinstance(tool_input.get("edits"), list):
        fp = tool_input.get("file_path")
        if isinstance(fp, str) and fp.strip() and fp.strip() not in paths:
            paths.append(fp.strip())
    return paths


def parse_jsonl_file(path: Path, source: str = "main") -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    meta: Dict[str, Any] = {
        "session_id": path.stem,
        "source_file": str(path),
        "cwd": None,
        "models": [],
        "efforts": [],
        "refusals": [],
        "thinking_dropped": 0,
        "cache_misses": 0,
        "parse_errors": 0,
        "total_lines": 0,
        "duplicate_uuids_skipped": 0,
    }
    models_seen: Set[str] = set()
    efforts_seen: Set[str] = set()
    seen_uuids: Set[str] = set()
    pending_tools: Dict[str, Dict[str, Any]] = {}
    prefix = "E" if source == "main" else "S"

    try:
        fh = path.open("r", encoding="utf-8", errors="replace")
    except OSError as exc:
        meta["read_error"] = str(exc)
        return events, meta

    with fh:
        for line_no, raw in enumerate(fh, start=1):
            meta["total_lines"] = line_no
            raw_stripped = raw.strip()
            if not raw_stripped:
                continue
            try:
                obj = json.loads(raw_stripped)
            except json.JSONDecodeError:
                meta["parse_errors"] += 1
                continue

            if not isinstance(obj, dict):
                continue

            # P0: dedupe JSONL entries by uuid (claude-hud #666 pattern)
            uid = obj.get("uuid")
            if isinstance(uid, str) and uid:
                if uid in seen_uuids:
                    meta["duplicate_uuids_skipped"] += 1
                    continue
                seen_uuids.add(uid)

            if not meta["cwd"] and isinstance(obj.get("cwd"), str):
                meta["cwd"] = obj["cwd"]

            rec_type = obj.get("type")
            ts = obj.get("timestamp") or ""
            eid = event_id(line_no, raw_stripped, prefix=prefix)
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            content = msg.get("content")

            if rec_type == "user":
                if isinstance(content, str) and content.strip():
                    events.append({
                        "id": eid,
                        "line": line_no,
                        "source": source,
                        "timestamp": ts,
                        "kind": "user_prompt",
                        "text": content,
                    })
                elif isinstance(content, list):
                    user_texts = []
                    for blk in content:
                        if not isinstance(blk, dict):
                            continue
                        btype = blk.get("type")
                        if btype == "text" and isinstance(blk.get("text"), str):
                            user_texts.append(blk["text"])
                        elif btype == "tool_result":
                            tid = blk.get("tool_use_id")
                            rtext = _extract_tool_result_text(blk.get("content"))
                            is_err = bool(blk.get("is_error"))
                            call = pending_tools.pop(tid, None) if isinstance(tid, str) else None
                            events.append({
                                "id": eid,
                                "line": line_no,
                                "source": source,
                                "timestamp": ts,
                                "kind": "tool_result",
                                "tool_use_id": tid,
                                "tool_name": call["tool_name"] if call else None,
                                "command": call.get("command") if call else None,
                                "call_event_id": call["id"] if call else None,
                                "is_error": is_err,
                                "output": rtext[:12000],
                            })
                    joined = "\n".join(t for t in user_texts if t.strip()).strip()
                    if joined:
                        events.append({
                            "id": eid,
                            "line": line_no,
                            "source": source,
                            "timestamp": ts,
                            "kind": "user_prompt",
                            "text": joined,
                        })

            elif rec_type == "assistant":
                model = msg.get("model")
                if isinstance(model, str) and model and model not in models_seen:
                    models_seen.add(model)
                    meta["models"].append(model)
                effort = obj.get("perTurnEffort") or obj.get("effort")
                if isinstance(effort, str) and effort and effort not in efforts_seen:
                    efforts_seen.add(effort)
                    meta["efforts"].append(effort)

                stop_details = msg.get("stop_details")
                if isinstance(stop_details, dict) and stop_details.get("type") == "refusal":
                    meta["refusals"].append({
                        "event_id": eid,
                        "category": stop_details.get("category") or "unknown",
                    })
                for xform in (msg.get("input_transformations") or []):
                    if isinstance(xform, dict) and xform.get("type") == "thinking_dropped":
                        meta["thinking_dropped"] += 1
                diag = msg.get("diagnostics")
                if isinstance(diag, dict) and diag.get("cache_miss_reason"):
                    meta["cache_misses"] += 1

                if isinstance(content, list):
                    asst_texts: List[str] = []
                    for blk in content:
                        if not isinstance(blk, dict):
                            continue
                        btype = blk.get("type")
                        if btype == "tool_use":
                            tname = str(blk.get("name") or "")
                            tid = str(blk.get("id") or "")
                            tinp = blk.get("input") if isinstance(blk.get("input"), dict) else {}
                            if tname in EDIT_TOOLS:
                                paths = _extract_edit_paths(tname, tinp)
                                ev = {
                                    "id": eid,
                                    "line": line_no,
                                    "source": source,
                                    "timestamp": ts,
                                    "kind": "file_edit",
                                    "tool_name": tname,
                                    "tool_use_id": tid,
                                    "files": paths,
                                }
                                events.append(ev)
                                pending_tools[tid] = ev
                            elif tname == "Bash":
                                cmd = str(tinp.get("command") or "")
                                ev = {
                                    "id": eid,
                                    "line": line_no,
                                    "source": source,
                                    "timestamp": ts,
                                    "kind": "bash_call",
                                    "tool_name": "Bash",
                                    "tool_use_id": tid,
                                    "command": cmd,
                                }
                                events.append(ev)
                                pending_tools[tid] = ev
                            elif tname in TODO_TOOLS:
                                ev = {
                                    "id": eid,
                                    "line": line_no,
                                    "source": source,
                                    "timestamp": ts,
                                    "kind": "todo_update",
                                    "tool_name": tname,
                                    "tool_use_id": tid,
                                    "input": tinp,
                                }
                                events.append(ev)
                                pending_tools[tid] = ev
                            else:
                                ev = {
                                    "id": eid,
                                    "line": line_no,
                                    "source": source,
                                    "timestamp": ts,
                                    "kind": "tool_call",
                                    "tool_name": tname,
                                    "tool_use_id": tid,
                                }
                                events.append(ev)
                                pending_tools[tid] = ev
                        elif btype == "text" and isinstance(blk.get("text"), str):
                            asst_texts.append(blk["text"])

                    joined = "\n".join(t for t in asst_texts if t.strip()).strip()
                    if joined:
                        events.append({
                            "id": eid,
                            "line": line_no,
                            "source": source,
                            "timestamp": ts,
                            "kind": "assistant_message",
                            "stop_reason": msg.get("stop_reason"),
                            "text": joined,
                        })

    return events, meta


def compute_timing(events: List[Dict[str, Any]], now_iso: Optional[str] = None) -> Dict[str, Any]:
    """Deterministically measure agent active work time vs wall/away time from JSONL timestamps."""
    now_dt = parse_iso(now_iso) if now_iso else datetime.now(timezone.utc)
    if now_dt is None:
        now_dt = datetime.now(timezone.utc)

    main_events = [e for e in events if e.get("source") == "main"]
    timestamps = [(idx, parse_iso(e.get("timestamp") or ""), e) for idx, e in enumerate(main_events)]
    valid_ts = [(idx, dt, e) for idx, dt, e in timestamps if dt is not None]

    if not valid_ts:
        return {
            "session_wall_s": 0,
            "session_active_s": 0,
            "active_pct": None,
            "last_turn_active_s": None,
            "last_prompt_age_s": None,
            "idle_since_stop_s": None,
            "last_prompt_ts": None,
            "last_stop_ts": None,
            "tool_calls": 0,
            "files_edited": 0,
        }

    first_dt = valid_ts[0][1]
    last_dt = valid_ts[-1][1]
    session_wall_s = max(0, int((last_dt - first_dt).total_seconds()))

    # Sum active work intervals between a user_prompt and the following assistant stop (capping human pauses)
    in_turn = False
    prev_dt: Optional[datetime] = None
    session_active_s = 0.0
    for _idx, dt, e in valid_ts:
        k = e.get("kind")
        if k == "user_prompt":
            in_turn = True
            prev_dt = dt
        elif in_turn:
            if prev_dt is not None:
                delta = max(0.0, (dt - prev_dt).total_seconds())
                session_active_s += min(delta, MAX_ACTIVE_STEP_SECONDS)
            prev_dt = dt
            if k == "assistant_message" and e.get("stop_reason") == "end_turn":
                in_turn = False

    # Last turn: time from last main user_prompt -> final assistant message, plus idle time since stop
    last_prompt_dt: Optional[datetime] = None
    last_stop_dt: Optional[datetime] = None
    last_prompt_ts: Optional[str] = None
    last_stop_ts: Optional[str] = None
    for _idx, dt, e in reversed(valid_ts):
        if last_stop_dt is None and e.get("kind") == "assistant_message":
            last_stop_dt = dt
            last_stop_ts = e.get("timestamp")
        elif last_stop_dt is not None and e.get("kind") == "user_prompt":
            last_prompt_dt = dt
            last_prompt_ts = e.get("timestamp")
            break

    last_turn_active_s = None
    last_prompt_age_s = None
    idle_since_stop_s = None
    if last_prompt_dt and last_stop_dt:
        last_turn_active_s = max(0, int((last_stop_dt - last_prompt_dt).total_seconds()))
        last_prompt_age_s = max(0, int((now_dt - last_prompt_dt).total_seconds()))
        idle_since_stop_s = max(0, int((now_dt - last_stop_dt).total_seconds()))

    tool_calls = sum(1 for e in events if e.get("kind") in ("bash_call", "file_edit", "tool_call", "todo_update"))
    edited_files = {fp for e in events if e.get("kind") == "file_edit" for fp in (e.get("files") or [])}
    active_pct = round(min(100.0, (session_active_s / session_wall_s) * 100.0)) if session_wall_s >= 5 else None

    return {
        "session_wall_s": session_wall_s,
        "session_active_s": int(round(session_active_s)),
        "active_pct": active_pct,
        "last_turn_active_s": last_turn_active_s,
        "last_prompt_age_s": last_prompt_age_s,
        "idle_since_stop_s": idle_since_stop_s,
        "last_prompt_ts": last_prompt_ts,
        "last_stop_ts": last_stop_ts,
        "tool_calls": tool_calls,
        "files_edited": len(edited_files),
    }


def extract_session(
    session_path: Path,
    include_sidechains: bool = True,
    wait_lag_s: float = 0.0,
    now_iso: Optional[str] = None,
) -> Dict[str, Any]:
    if wait_lag_s > 0:
        wait_for_log_settle(session_path, max_wait_s=wait_lag_s)

    main_events, meta = parse_jsonl_file(session_path, source="main")
    sidechain_files: List[str] = []
    all_events = list(main_events)

    if include_sidechains:
        for sc in find_sidechain_files(session_path):
            sidechain_files.append(str(sc))
            sc_events, sc_meta = parse_jsonl_file(sc, source=f"subagent:{sc.stem[:12]}")
            all_events.extend(sc_events)
            meta["thinking_dropped"] += sc_meta.get("thinking_dropped", 0)
            meta["refusals"].extend(sc_meta.get("refusals", []))

    def sort_key(ev: Dict[str, Any]) -> Tuple[int, str, int]:
        ts = ev.get("timestamp") or ""
        return (0 if ts else 1, ts, ev.get("line", 0))

    all_events.sort(key=sort_key)
    meta["sidechain_files"] = sidechain_files
    meta["event_count"] = len(all_events)
    timing = compute_timing(all_events, now_iso=now_iso)
    return {"meta": meta, "timing": timing, "events": all_events}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Extract normalized events with stable IDs and timing from Claude Code JSONL.")
    ap.add_argument("session", help="Path to session .jsonl file")
    ap.add_argument("--no-sidechains", action="store_true")
    ap.add_argument("--wait-lag", type=float, default=0.0, help="Seconds to wait for async log flush (Stop hook)")
    ap.add_argument("-o", "--output", help="Write events JSON to file instead of stdout")
    args = ap.parse_args(argv)

    path = Path(args.session).expanduser()
    if not path.is_file():
        print(f"error: session file not found: {path}", file=sys.stderr)
        return 2

    data = extract_session(path, include_sidechains=not args.no_sidechains, wait_lag_s=args.wait_lag)
    out = json.dumps(data, indent=2, ensure_ascii=False)
    if args.output:
        Path(args.output).write_text(out + "\n", encoding="utf-8")
    else:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
