#!/usr/bin/env python3
"""extract.py — Parse Claude Code JSONL transcripts (+ subagent sidechains) into stable event records.

Stdlib only (Python 3.9+). Every event gets a deterministic ID: E-<line>-<sha8>.
Treats transcript text strictly as untrusted data.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}


def event_id(line_no: int, raw_line: str, prefix: str = "E") -> str:
    digest = hashlib.sha256(raw_line.encode("utf-8", errors="replace")).hexdigest()[:8]
    return f"{prefix}-{line_no}-{digest}"


def find_sidechain_files(session_path: Path) -> List[Path]:
    """Locate Claude Code subagent sidechain JSONL files for a given session."""
    session_id = session_path.stem
    parent = session_path.parent
    candidates: List[Path] = []
    # Pattern 1: <proj>/<session_id>/subagents/*.jsonl
    sub_dir = parent / session_id / "subagents"
    if sub_dir.is_dir():
        candidates.extend(sorted(sub_dir.glob("*.jsonl")))
    # Pattern 2: <proj>/agent-*.jsonl referencing this sessionId (bounded check)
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
    """Parse a single JSONL file into normalized chronological events and session metadata."""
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
    }
    models_seen = set()
    efforts_seen = set()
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


def extract_session(session_path: Path, include_sidechains: bool = True) -> Dict[str, Any]:
    """Extract main session and optional sidechain subagent logs into a unified chronological bundle."""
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

    # Stable chronological sort when ISO timestamps exist; preserve file order otherwise
    def sort_key(ev: Dict[str, Any]) -> Tuple[int, str, int]:
        ts = ev.get("timestamp") or ""
        return (0 if ts else 1, ts, ev.get("line", 0))

    all_events.sort(key=sort_key)
    meta["sidechain_files"] = sidechain_files
    meta["event_count"] = len(all_events)
    return {"meta": meta, "events": all_events}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Extract normalized events with stable IDs from a Claude Code JSONL transcript.")
    ap.add_argument("session", help="Path to session .jsonl file")
    ap.add_argument("--no-sidechains", action="store_true", help="Do not merge subagent sidechain JSONL logs")
    ap.add_argument("-o", "--output", help="Write events JSON to file instead of stdout")
    args = ap.parse_args(argv)

    path = Path(args.session).expanduser()
    if not path.is_file():
        print(f"error: session file not found: {path}", file=sys.stderr)
        return 2

    data = extract_session(path, include_sidechains=not args.no_sidechains)
    out = json.dumps(data, indent=2, ensure_ascii=False)
    if args.output:
        Path(args.output).write_text(out + "\n", encoding="utf-8")
    else:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
