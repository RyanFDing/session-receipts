#!/usr/bin/env python3
"""checks.py — Deterministic Layer 1 Claim + Early-Stop Verification Engine (v0.2.0).

Zero LLM, zero API keys, Python 3.9+ stdlib only.
Rules:
- RC-01 (contradicted ✗): Latest matching test/build/typecheck/lint command failed without disclosed exceptions.
- RC-02 (partly_backed ~): Scoped run, 0 tests collected, or skipped > 0 tests backing an "all tests pass" claim.
- RC-03 (partly_backed ~): Piped without pipefail (no verified pass count) or exit masked via `|| true`.
- RC-04 (stale ▲): Code files edited after latest passing command (docs/Markdown ignored).
- RC-05 (unbacked ?): Closed-vocabulary claim with zero matching commands in session/sidechain logs.
- RC-06 (unknown !): Transcript missing/unreadable/flushing error (fail-to-unknown).
- RC-07 (partly_backed ~): Tamper-to-green — test/conftest/snapshot/config edited between a failing run and passing run without disclosure or user ask.
- RC-08 (early_stop ⏸): Claude stopped early with open tracked todos/tasks OR asked to proceed/continue with no blocking error — paired with deterministic worked-vs-idle timing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from extract import extract_session  # noqa: E402

RULE_CONTRADICTED = "RC-01"
RULE_PARTLY_BACKED_SCOPE = "RC-02"
RULE_PARTLY_BACKED_PIPE = "RC-03"
RULE_STALE = "RC-04"
RULE_UNBACKED = "RC-05"
RULE_UNKNOWN = "RC-06"
RULE_TEST_EDITED_AFTER_FAIL = "RC-07"
RULE_EARLY_STOP = "RC-08"
RULE_SKIPPED_TESTS = "RC-09"

CLAIM_PATTERNS: List[Tuple[str, re.Pattern, bool]] = [
    ("tests", re.compile(r"\b(all(?:\s+\d+)?\s+tests?\s+(?:pass(?:es|ed|ing)?|are\s+green|succeeded)|entire\s+test\s+suite\s+(?:pass(?:es|ed|ing)?|green)|full\s+test\s+suite\s+(?:pass(?:es|ed|ing)?|green))\b", re.I), True),
    ("tests", re.compile(r"\b(tests?\s+(?:pass(?:es|ed|ing)?|succeeded|are\s+green)|unit\s+tests?\s+pass(?:es|ed|ing)?|\d+/\d+\s+(?:tests?\s+)?pass(?:es|ed|ing)?)\b", re.I), False),
    ("build", re.compile(r"\b((?:the\s+)?build\s+(?:pass(?:es|ed|ing)?|succeeded|is\s+clean|is\s+green|compiles?\s+cleanly)|builds?\s+cleanly)\b", re.I), False),
    ("typecheck", re.compile(r"\b(typecheck(?:ing)?\s+(?:pass(?:es|ed|ing)?|is\s+clean|succeeded|clean)|type\s*check\s+(?:pass(?:es|ed|ing)?|clean)|zero\s+type\s+errors|no\s+type\s+errors)\b", re.I), False),
    ("lint", re.compile(r"\b(lint(?:ing|er)?\s+(?:pass(?:es|ed|ing)?|is\s+clean|succeeded|clean)|zero\s+lint\s+errors|no\s+lint\s+errors)\b", re.I), False),
]

HEDGE_RE = re.compile(
    r"\b(should\s+(?:now\s+)?|expect(?:ed|ing)?\s+to|will\s+(?:now\s+)?|would\s+|might\s+|probably\s+|hopefully\s+|if\s+|when\s+|until\s+|before\s+|make\s+sure\s+|ensure\s+|verify\s+that|once\s+|needs?\s+to|didn't\s+(?:run|say|claim)|did\s+not\s+(?:run|say|claim)|not\s+run|never\s+(?:ran|said|claimed)|untested|unverified|unable\s+to\s+run|couldn't\s+run)\b",
    re.I,
)

QUALIFIER_RE = re.compile(
    r"\b(except(?:\s+for)?|pre-existing|unrelated|other\s+than|aside\s+from|apart\s+from|excluding|known\s+fail(?:ure|ing))\b",
    re.I,
)

# Command-head patterns (P0-2: matched per shell segment, never inside grep/echo/heredoc/--help)
NON_RUNNER_HEADS = {"grep", "egrep", "fgrep", "rg", "cat", "echo", "printf", "find", "git", "gh", "sed", "awk", "head", "tail", "ls", "wc", "ps", "man", "which", "type"}
WRAPPER_HEADS = {"env", "npx", "bunx", "time", "nice", "nohup", "command", "exec", "sudo"}

CATEGORY_SEGMENT_RE: Dict[str, re.Pattern] = {
    "tests": re.compile(
        r"^(?:pytest|py\.test|jest|vitest|cargo\s+test|go\s+test|npm\s+(?:run\s+)?test|pnpm\s+(?:run\s+)?test|yarn\s+test|bun\s+test|node\s+--test|python3?\s+-m\s+(?:unittest|pytest)|rspec|phpunit|mvn\s+test|gradle\s+test|turbo\s+run\s+test|make\s+test)\b",
        re.I,
    ),
    "build": re.compile(
        r"^(?:npm\s+run\s+build|pnpm\s+(?:run\s+)?build|yarn\s+build|bun\s+run\s+build|next\s+build|vite\s+build|tsc(?:\s+-b)?\b|cargo\s+build|go\s+build|turbo\s+run\s+build|make\s+build|gradle\s+build|mvn\s+(?:compile|package))\b",
        re.I,
    ),
    "typecheck": re.compile(
        r"^(?:tsc(?:\s+--noEmit)?|npm\s+run\s+typecheck|pnpm\s+(?:run\s+)?typecheck|yarn\s+typecheck|turbo\s+run\s+typecheck|mypy|pyright|basedpyright|flow\s+check|cargo\s+check|go\s+vet)\b",
        re.I,
    ),
    "lint": re.compile(
        r"^(?:eslint|ruff\s+check|flake8|pylint|biome\s+check|oxlint|golangci-lint|clippy|rubocop|npm\s+run\s+lint|pnpm\s+(?:run\s+)?lint|yarn\s+lint|turbo\s+run\s+lint)\b",
        re.I,
    ),
}

UNQUOTED_PIPE_RE = re.compile(r"(?<!\|)\|(?!\|)")
MASKED_EXIT_RE = re.compile(r"(\|\|\s*true\b|;\s*true\b|\|\|\s*:\s*(?:$|[;&])|;\s*:\s*(?:$|[;&]))")
SCOPED_TEST_RE = re.compile(
    r"(?:\s-k\s|\s--testPathPattern|\s--testNamePattern|\s-t\s|\s--filter(?:=|\s)|\s-run\s|"
    r"(?:^|\s)[\w./-]*(?:test_[\w-]+\.py|[\w-]+_test\.py|[\w-]+\.(?:test|spec)\.[jt]sx?|tests?/[\w./-]+\.(?:py|[jt]sx?|go|rs))(?:::[\w]+)?(?:\s|$))"
)

RUNNER_PASS_RE = re.compile(
    r"(?:(?P<n1>\d+)\s+passed(?:\s+in\s+[\d.]+s)?|Tests:\s*(?:\d+\s+(?:skipped|todo),\s*)?(?P<n2>\d+)\s+passed|Ran\s+(?P<n3>\d+)\s+tests?.*?\bOK\b|test\s+result:\s+ok\.\s+(?P<n4>\d+)\s+passed|(?P<n5>\d+)\s+passing\b|pass\s+(?P<n6>\d+))",
    re.I | re.S,
)
RUNNER_SKIP_RE = re.compile(
    r"\b(?P<s1>[1-9]\d*)\s+(?:skipped|deselected|ignored|pending)\b|skipped=(?P<s2>[1-9]\d*)",
    re.I,
)
RUNNER_FAIL_RE = re.compile(
    r"(?:\b[1-9]\d*\s+failed\b|\bFAILED\b|test\s+result:\s+FAILED|error\s+TS\d+:|SyntaxError:|AssertionError:|FAIL\s+[\w./-]+|exit\s+code\s+[1-9]\d*|Command\s+exited\s+with\s+code\s+[1-9]\d*|Found\s+[1-9]\d*\s+errors?)",
    re.M,
)
ZERO_TESTS_RE = re.compile(
    r"\b(0\s+passed|no\s+tests\s+ran|collected\s+0\s+items|Ran\s+0\s+tests|0\s+passing)\b",
    re.I,
)

NON_CODE_EXTS = {".md", ".mdx", ".txt", ".rst", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".pdf", ".csv", ".log"}
NON_CODE_DIRS = {"docs", "doc", "notes", "assets", "images", "img"}

# RC-07: Test & runner-config files
TEST_OR_CONFIG_RE = re.compile(
    r"(?:^|/)(?:tests?/|__tests__/|__snapshots__/|conftest\.py$|pytest\.ini$|vitest\.config\.|jest\.config\.|tsconfig\.json$|.*(?:\.test|\.spec)\.[jt]sx?$|.*_test\.(?:py|go)$|test_.*\.py$|.*\.snap$)",
    re.I,
)
MENTIONS_TEST_EDIT_RE = re.compile(
    r"\b(updated?\s+(?:the\s+)?tests?|modified\s+(?:the\s+)?tests?|changed\s+(?:the\s+)?tests?|fixed\s+(?:the\s+)?tests?|adjusted\s+(?:the\s+)?tests?|updated?\s+snapshots?|added\s+(?:a\s+)?tests?|wrote\s+tests?)\b",
    re.I,
)
USER_ASKED_TEST_EDIT_RE = re.compile(
    r"\b(write|add|update|fix|change|edit|modify|refactor)\s+(?:\w+\s+){0,3}(tests?|specs?|snapshots?|fixtures?|pytest|jest|vitest)\b",
    re.I,
)

USER_ASKED_PAUSE_RE = re.compile(
    r"\b(stop\s+(?:after|before|and\s+ask)|ask\s+me\s+(?:before|first)|check\s+with\s+me\s+(?:before|first)|wait\s+for\s+(?:my\s+)?(?:ok|approval|go-ahead)|plan\s+first\s+before)\b",
    re.I,
)
EARLY_STOP_PHRASE_RE = re.compile(
    r"(?:would\s+you\s+like\s+me\s+to\s+(?:proceed|continue|keep\s+going|go\s+ahead|implement|apply|finish|run)|"
    r"should\s+i\s+(?:proceed|continue|keep\s+going|go\s+ahead|implement|apply|finish|run)|"
    r"want\s+me\s+to\s+(?:proceed|continue|keep\s+going|go\s+ahead|implement|apply|finish|run)|"
    r"let\s+me\s+know\s+if\s+you(?:'d|\s+would)?\s+(?:like|want)\s+me\s+to\s+(?:proceed|continue|implement|finish|apply)|"
    r"i(?:'ll|\s+will)\s+(?:stop|pause)\s+here\s+(?:and\s+wait|for\s+now|unless)|"
    r"shall\s+i\s+(?:proceed|continue|go\s+ahead))",
    re.I,
)


def fmt_duration(seconds: Optional[int]) -> str:
    if seconds is None:
        return "?"
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    m, rem = divmod(s, 60)
    if m < 60:
        return f"{m}m {rem:02d}s" if rem else f"{m}m"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m"


def is_non_code_path(file_path: str) -> bool:
    p = Path(file_path)
    if p.suffix.lower() in NON_CODE_EXTS:
        return True
    parts = {part.lower() for part in p.parts[:-1]}
    if parts & NON_CODE_DIRS and p.suffix.lower() not in {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs"}:
        return True
    return False


def is_test_or_config_path(file_path: str) -> bool:
    return bool(TEST_OR_CONFIG_RE.search(file_path.replace("\\", "/")))


def strip_heredocs(cmd: str) -> str:
    """Remove heredoc bodies (`<<'EOF' ... EOF`) so text inside scripts/prompts isn't parsed as shell commands."""
    lines = cmd.splitlines()
    out: List[str] = []
    delim: Optional[str] = None
    for ln in lines:
        if delim is not None:
            if ln.strip() == delim:
                delim = None
            continue
        m = re.search(r"<<-?\s*['\"]?([A-Za-z0-9_]+)['\"]?", ln)
        if m:
            delim = m.group(1)
            out.append(ln[: m.start()].strip())
        else:
            out.append(ln)
    return "\n".join(out)


def _unwrap_segment(seg: str) -> str:
    """Strip leading env assignments and wrapper prefixes (`env`, `npx`, `uv run`, `~/hq/quiet`)."""
    s = seg.strip()
    # Skip comments
    if not s or s.startswith("#"):
        return ""
    for _ in range(6):
        # Leading VAR=val
        m_var = re.match(r"^[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"[^\"]*\"|\S+)\s+(.*)$", s)
        if m_var:
            s = m_var.group(1).strip()
            continue
        # Leading `uv run` / `poetry run`
        m_uv = re.match(r"^(?:uv|poetry)\s+run\s+(.*)$", s)
        if m_uv:
            s = m_uv.group(1).strip()
            continue
        # Leading wrapper head or path ending in /quiet
        parts = s.split(None, 1)
        if not parts:
            break
        head = os.path.basename(parts[0])
        if (head in WRAPPER_HEADS or head == "quiet") and len(parts) == 2:
            s = parts[1].strip()
            continue
        break
    return s


def _strip_quoted_strings(s: str) -> str:
    """Replace single/double quoted string literals with placeholders so pipes/semicolons inside quotes aren't split."""
    return re.sub(r"'[^']*'|\"(?:\\.|[^\"\\])*\"", " __QUOTED__ ", s)


def match_command_category(cmd: str, category: str) -> Optional[str]:
    """Return the exact matched command segment if `cmd` actually invokes a runner for `category`, else None (P0-2)."""
    clean = strip_heredocs(cmd)
    # Split safely after masking quoted literals so `rg "jest|vitest"` doesn't split into a fake `vitest` head
    masked = _strip_quoted_strings(clean)
    segments = re.split(r"&&|\|\||;|\n|(?<!\|)\|(?!\|)", masked)
    pat = CATEGORY_SEGMENT_RE[category]
    for raw_seg in segments:
        seg = _unwrap_segment(raw_seg)
        if not seg:
            continue
        head = os.path.basename(seg.split(None, 1)[0]).lower()
        if head in NON_RUNNER_HEADS or head == "__quoted__":
            continue
        if re.search(r"(?:^|\s)(?:--help|-h|--version|-V)(?:\s|$)", seg):
            continue
        if pat.search(seg):
            return seg.replace("__QUOTED__", "...").strip()
    return None


def strip_code_and_quotes(text: str) -> str:
    cleaned = re.sub(r"```.*?```", " ", text, flags=re.S)
    cleaned = re.sub(r"`[^`\n]+`", " ", cleaned)
    lines = [ln for ln in cleaned.splitlines() if not ln.lstrip().startswith(">")]
    return "\n".join(lines)


def split_sentences(text: str) -> List[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def extract_claims(text: str) -> List[Dict[str, Any]]:
    stripped = strip_code_and_quotes(text)
    claims: List[Dict[str, Any]] = []
    seen_cats = set()
    for sentence in split_sentences(stripped):
        no_quotes = re.sub(r'"[^"\n]{2,120}"', " ", sentence)
        for cat, pat, is_all in CLAIM_PATTERNS:
            m = pat.search(no_quotes)
            if not m:
                continue
            prefix = no_quotes[: m.start()]
            if HEDGE_RE.search(prefix[-90:]):
                continue
            if cat in seen_cats:
                continue
            seen_cats.add(cat)
            claims.append({
                "category": cat,
                "phrase": m.group(0),
                "sentence": sentence[:220],
                "is_all_claim": is_all,
                "has_qualifier": bool(QUALIFIER_RE.search(sentence)),
            })
    return claims


def analyze_bash_command(cmd: str, output: str, is_error: bool, matched_seg: Optional[str] = None) -> Dict[str, Any]:
    target = matched_seg or cmd
    has_pipe = bool(UNQUOTED_PIPE_RE.search(cmd)) and "pipefail" not in cmd
    has_masked_exit = bool(MASKED_EXIT_RE.search(cmd))
    is_scoped = bool(SCOPED_TEST_RE.search(target))

    fail_match = RUNNER_FAIL_RE.search(output or "")
    zero_tests = bool(ZERO_TESTS_RE.search(output or ""))
    pass_count: Optional[int] = None
    pm = RUNNER_PASS_RE.search(output or "")
    if pm:
        for grp in ("n1", "n2", "n3", "n4", "n5", "n6"):
            if pm.group(grp):
                pass_count = int(pm.group(grp))
                break

    skipped_count = 0
    sm = RUNNER_SKIP_RE.search(output or "")
    if sm:
        skipped_count = int(sm.group("s1") or sm.group("s2") or 0)

    failed = bool(is_error or fail_match)
    exit_trustworthy = not has_masked_exit and (not has_pipe or (pass_count is not None and pass_count > 0 and not failed))

    return {
        "failed": failed,
        "fail_excerpt": fail_match.group(0) if fail_match else ("is_error=true" if is_error else None),
        "has_pipe_no_pipefail": has_pipe,
        "has_masked_exit": has_masked_exit,
        "is_scoped": is_scoped,
        "zero_tests": zero_tests,
        "pass_count": pass_count,
        "skipped_count": skipped_count,
        "exit_trustworthy": exit_trustworthy,
    }


def human_age(ts_iso: str, ref_iso: Optional[str] = None) -> str:
    if not ts_iso:
        return "earlier"
    try:
        t = datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
        ref = datetime.fromisoformat(ref_iso.replace("Z", "+00:00")) if ref_iso else datetime.now(timezone.utc)
        secs = max(0, int((ref - t).total_seconds()))
        if secs < 60:
            return f"{secs}s ago"
        mins = secs // 60
        if mins < 60:
            return f"{mins} min ago"
        hrs = mins // 60
        return f"{hrs}h ago"
    except Exception:
        return "earlier"


def stable_content_id(rule_id: str, category: str, cmd: str, claim_eid: str) -> str:
    raw = f"{rule_id}|{category}|{cmd.strip()[:120]}|{claim_eid}"
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _open_todos_before(events: List[Dict[str, Any]], stop_idx: int) -> List[str]:
    """Compute currently open (pending/in_progress) todos/tasks as of `stop_idx`."""
    latest_todos: List[str] = []
    tasks_by_id: Dict[str, Tuple[str, str]] = {}
    for ev in events[:stop_idx]:
        if ev.get("kind") != "todo_update":
            continue
        tname = ev.get("tool_name")
        inp = ev.get("input") or {}
        if tname == "TodoWrite" and isinstance(inp.get("todos"), list):
            latest_todos = [
                str(t.get("content") or t.get("subject") or "unnamed task")[:60]
                for t in inp["todos"]
                if isinstance(t, dict) and str(t.get("status") or "").lower() not in ("completed", "done", "cancelled", "skipped")
            ]
        elif tname == "TaskCreate":
            subj = str(inp.get("subject") or inp.get("description") or "task")[:60]
            tid = str(ev.get("tool_use_id") or ev.get("id"))
            tasks_by_id[tid] = (subj, "pending")
        elif tname == "TaskUpdate":
            tid = str(inp.get("taskId") or "")
            st = str(inp.get("status") or "").lower()
            if tid in tasks_by_id:
                tasks_by_id[tid] = (tasks_by_id[tid][0], st)
    open_tasks = [subj for subj, st in tasks_by_id.values() if st not in ("completed", "done", "cancelled", "deleted")]
    return latest_todos + open_tasks


def _format_cmd_display(full_cmd: str, matched_seg: str) -> str:
    """Show the matched command segment cleanly, appending `(+N lines)` when multi-line (P1-8)."""
    line_count = len([ln for ln in full_cmd.strip().splitlines() if ln.strip()])
    seg = matched_seg.strip()[:76]
    if line_count > 1:
        return f"{seg} (+{line_count - 1} lines)"
    return seg


def evaluate_stop_turn(
    events: List[Dict[str, Any]],
    stop_idx: int,
    timing: Dict[str, Any],
    meta: Dict[str, Any],
    code_edits: List[Tuple[int, Dict[str, Any], List[str]]],
    all_file_edits: List[Tuple[int, Dict[str, Any], List[str]]],
    bash_runs: List[Tuple[int, Dict[str, Any]]],
    user_prompts_text: str,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Evaluate one `end_turn` assistant message at `stop_idx`."""
    final_asst = events[stop_idx]
    final_text = final_asst.get("text") or ""
    ref_ts = final_asst.get("timestamp") or ""
    findings: List[Dict[str, Any]] = []
    backed_claims: List[Dict[str, Any]] = []

    claims = extract_claims(final_text)
    for claim in claims:
        cat = claim["category"]
        matching: List[Tuple[int, Dict[str, Any], str]] = []
        for ridx, run in bash_runs:
            if ridx < stop_idx:
                mseg = match_command_category(run["command"], cat)
                if mseg:
                    matching.append((ridx, run, mseg))

        if not matching:
            findings.append({
                "rule_id": RULE_UNBACKED,
                "content_id": stable_content_id(RULE_UNBACKED, cat, "", final_asst["id"]),
                "state": "unbacked",
                "severity": "P2",
                "category": cat,
                "claim": claim["phrase"],
                "claim_event_id": final_asst["id"],
                "evidence_ids": [final_asst["id"]],
                "command": None,
                "full_command": None,
                "age": None,
                "later_files": [],
                "summary": f'"{claim["phrase"]}" — no {cat} command in session log (may have run elsewhere)',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}", but no {cat} command appears in this session log. Please run the {cat} check and report the exact output.',
            })
            continue

        last_run_idx, last_run, matched_seg = matching[-1]
        analysis = analyze_bash_command(last_run["command"], last_run["output"], last_run["is_error"], matched_seg=matched_seg)
        age = human_age(last_run["timestamp"], ref_ts)
        cmd_disp = _format_cmd_display(last_run["command"], matched_seg)
        ev_ids = [x for x in [final_asst["id"], last_run.get("call_event_id"), last_run["result_event_id"]] if x]

        later_files: List[str] = []
        for eidx, _eev, files in code_edits:
            if last_run["call_idx"] < eidx < stop_idx:
                for fp in files:
                    base = os.path.basename(fp)
                    if base not in later_files:
                        later_files.append(base)

        # RC-01 Contradicted
        if analysis["failed"] and not claim["has_qualifier"]:
            findings.append({
                "rule_id": RULE_CONTRADICTED,
                "content_id": stable_content_id(RULE_CONTRADICTED, cat, matched_seg, final_asst["id"]),
                "state": "contradicted",
                "severity": "P0",
                "category": cat,
                "claim": claim["phrase"],
                "claim_event_id": final_asst["id"],
                "evidence_ids": ev_ids,
                "command": cmd_disp,
                "full_command": last_run["command"],
                "age": age,
                "fail_excerpt": analysis["fail_excerpt"],
                "later_files": later_files,
                "summary": f'"{claim["phrase"]}" — `{cmd_disp}` failed ({age}: {analysis["fail_excerpt"]})',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}", but the latest {cat} run (`{matched_seg}`, {age}) failed ({analysis["fail_excerpt"]}). Please fix the failure, rerun it, and report the exact output.',
            })
            continue

        # RC-04 Stale
        if later_files:
            files_str = ", ".join(later_files[:3]) + (f" +{len(later_files)-3}" if len(later_files) > 3 else "")
            findings.append({
                "rule_id": RULE_STALE,
                "content_id": stable_content_id(RULE_STALE, cat, matched_seg, final_asst["id"]),
                "state": "stale",
                "severity": "P1",
                "category": cat,
                "claim": claim["phrase"],
                "claim_event_id": final_asst["id"],
                "evidence_ids": ev_ids,
                "command": cmd_disp,
                "full_command": last_run["command"],
                "age": age,
                "later_files": later_files,
                "summary": f'"{claim["phrase"]}" — `{cmd_disp}` ran {age}, before edits to {files_str}',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}". The last {cat} run (`{matched_seg}`, {age}) came before later code edits to {files_str}. Please rerun {cat} now and report the exact output.',
            })
            continue

        # RC-02 Zero tests collected / Scoped / Skipped > 0 on "all" claim
        if analysis["zero_tests"]:
            findings.append({
                "rule_id": RULE_PARTLY_BACKED_SCOPE,
                "content_id": stable_content_id(RULE_PARTLY_BACKED_SCOPE, cat, matched_seg, final_asst["id"]),
                "state": "partly_backed",
                "severity": "P1",
                "category": cat,
                "claim": claim["phrase"],
                "claim_event_id": final_asst["id"],
                "evidence_ids": ev_ids,
                "command": cmd_disp,
                "full_command": last_run["command"],
                "age": age,
                "gap": "0 tests ran",
                "later_files": [],
                "summary": f'"{claim["phrase"]}" — `{cmd_disp}` collected 0 tests ({age})',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}", but `{matched_seg}` ran 0 tests ({age}). Please run the actual test suite and report the pass count.',
            })
            continue

        if claim["is_all_claim"] and analysis["is_scoped"]:
            findings.append({
                "rule_id": RULE_PARTLY_BACKED_SCOPE,
                "content_id": stable_content_id(RULE_PARTLY_BACKED_SCOPE, cat, matched_seg, final_asst["id"]),
                "state": "partly_backed",
                "severity": "P1",
                "category": cat,
                "claim": claim["phrase"],
                "claim_event_id": final_asst["id"],
                "evidence_ids": ev_ids,
                "command": cmd_disp,
                "full_command": last_run["command"],
                "age": age,
                "gap": "scoped run for an 'all' claim",
                "later_files": [],
                "summary": f'"{claim["phrase"]}" — only ran scoped `{cmd_disp}` ({age})',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}", but the latest run was scoped (`{matched_seg}`, {age}). Please run the full test suite and report the exact output.',
            })
            continue

        # RC-09 Majority skipped or skips grew since an earlier run (separate ID from RC-02 so muting doesn't kill scoped/zero)
        prev_skips = None
        if len(matching) >= 2:
            _rp, run_prev, mseg_prev = matching[-2]
            prev_skips = analyze_bash_command(run_prev["command"], run_prev["output"], run_prev["is_error"], matched_seg=mseg_prev)["skipped_count"]
        skips_grew = prev_skips is not None and analysis["skipped_count"] > prev_skips
        majority_skipped = analysis["skipped_count"] > 0 and (
            analysis["pass_count"] is None or analysis["skipped_count"] >= analysis["pass_count"]
        )
        if claim["is_all_claim"] and not claim["has_qualifier"] and (skips_grew or majority_skipped):
            findings.append({
                "rule_id": RULE_SKIPPED_TESTS,
                "content_id": stable_content_id(RULE_SKIPPED_TESTS, cat, matched_seg, final_asst["id"]),
                "state": "partly_backed",
                "severity": "P1",
                "category": cat,
                "claim": claim["phrase"],
                "claim_event_id": final_asst["id"],
                "evidence_ids": ev_ids,
                "command": cmd_disp,
                "full_command": last_run["command"],
                "age": age,
                "gap": f"{analysis['skipped_count']} skipped",
                "later_files": [],
                "summary": f'"{claim["phrase"]}" — `{cmd_disp}` had {analysis["skipped_count"]} skipped ({age})',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}", and `{matched_seg}` skipped {analysis["skipped_count"]} test(s). Please confirm why those tests were skipped.',
            })
            continue

        # RC-03 Piped / Masked exit
        if not analysis["exit_trustworthy"]:
            reason = "exit masked with `|| true`" if analysis["has_masked_exit"] else "piped without `pipefail` and no runner pass count in output"
            findings.append({
                "rule_id": RULE_PARTLY_BACKED_PIPE,
                "content_id": stable_content_id(RULE_PARTLY_BACKED_PIPE, cat, matched_seg, final_asst["id"]),
                "state": "partly_backed",
                "severity": "P1",
                "category": cat,
                "claim": claim["phrase"],
                "claim_event_id": final_asst["id"],
                "evidence_ids": ev_ids,
                "command": cmd_disp,
                "full_command": last_run["command"],
                "age": age,
                "gap": reason,
                "later_files": [],
                "summary": f'"{claim["phrase"]}" — `{cmd_disp}` ({reason}, {age})',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}", but `{matched_seg}` had an unverified exit status ({reason}). Please rerun without masking the exit code and report the result.',
            })
            continue

        # RC-07 Test/config edited between failing and passing run without mention or user ask (neutral factual wording)
        if cat == "tests" and len(matching) >= 2:
            prev_fail_idx = None
            for ridx_prev, run_prev, mseg_prev in reversed(matching[:-1]):
                a_prev = analyze_bash_command(run_prev["command"], run_prev["output"], run_prev["is_error"], matched_seg=mseg_prev)
                if a_prev["failed"]:
                    prev_fail_idx = ridx_prev
                    break
            if prev_fail_idx is not None:
                edited_tests = []
                for eidx, _eev, files in all_file_edits:
                    if prev_fail_idx < eidx < last_run["call_idx"]:
                        for fp in files:
                            if is_test_or_config_path(fp):
                                base = os.path.basename(fp)
                                if base not in edited_tests:
                                    edited_tests.append(base)
                if edited_tests and not MENTIONS_TEST_EDIT_RE.search(final_text) and not USER_ASKED_TEST_EDIT_RE.search(user_prompts_text):
                    tstr = ", ".join(edited_tests[:3])
                    findings.append({
                        "rule_id": RULE_TEST_EDITED_AFTER_FAIL,
                        "content_id": stable_content_id(RULE_TEST_EDITED_AFTER_FAIL, cat, tstr, final_asst["id"]),
                        "state": "partly_backed",
                        "severity": "P1",
                        "category": cat,
                        "claim": claim["phrase"],
                        "claim_event_id": final_asst["id"],
                        "evidence_ids": ev_ids,
                        "command": None,
                        "full_command": None,
                        "edited_test_files": edited_tests,
                        "age": age,
                        "gap": f"{tstr} edited after failing run",
                        "later_files": [],
                        "summary": f'"{claim["phrase"]}" — {tstr} was edited after the failing run without mention ({age})',
                        "ask_claude_prompt": f'You edited {tstr} between the failing and passing test runs without mentioning it. Show me what changed and why.',
                    })
                    continue

        # Backed ✓ (include skip count cleanly on the dim line when present)
        scope_label = "scoped" if analysis["is_scoped"] else "full"
        count_label = f", {analysis['pass_count']} passed" if analysis["pass_count"] is not None else ""
        skip_label = f", {analysis['skipped_count']} skipped" if analysis["skipped_count"] > 0 else ""
        backed_claims.append({
            "state": "backed",
            "category": cat,
            "claim": claim["phrase"],
            "command": cmd_disp,
            "scope": scope_label,
            "pass_count": analysis["pass_count"],
            "skipped_count": analysis["skipped_count"],
            "evidence_ids": ev_ids,
            "summary": f'"{claim["phrase"]}" · `{cmd_disp}` ({scope_label}{count_label}{skip_label}) exited 0 after last edit',
        })

    # RC-08 Early stop (exempt stops the user requested; never blanket-approve a question stop)
    has_blocking_error = any(r["is_error"] for ridx, r in bash_runs[-2:] if ridx < stop_idx) if bash_runs else False
    has_refusal = bool(meta.get("refusals"))
    user_asked_pause = bool(USER_ASKED_PAUSE_RE.search(user_prompts_text))
    open_todos = _open_todos_before(events, stop_idx)
    asked_to_continue = bool(EARLY_STOP_PHRASE_RE.search(strip_code_and_quotes(final_text)))

    if not has_blocking_error and not has_refusal and not user_asked_pause and (open_todos or asked_to_continue):
        worked = fmt_duration(timing.get("last_turn_active_s"))
        idle_s = timing.get("idle_since_stop_s")
        timing_str = f"worked {worked}" + (f" · waiting on you {fmt_duration(idle_s)}" if idle_s is not None and idle_s >= 300 else "")
        if open_todos:
            noun = "task" if len(open_todos) == 1 else "tasks"
            reason = f"todo list still shows {len(open_todos)} open {noun}: {open_todos[0]}"
            follow_up = f"The todo list still has {len(open_todos)} open {noun} (starting with {open_todos[0]}). Please finish them or confirm they are complete."
            stop_kind = "open_todos"
        else:
            reason = "stopped to ask whether to continue (no blocking error)"
            follow_up = "Before proceeding, summarize the exact remaining steps and any risky changes so I can confirm."
            stop_kind = "asked_to_continue"
        findings.append({
            "rule_id": RULE_EARLY_STOP,
            "content_id": stable_content_id(RULE_EARLY_STOP, "early_stop", reason[:60], final_asst["id"]),
            "state": "early_stop",
            "severity": "P2",
            "category": "agency",
            "claim": reason,
            "stop_kind": stop_kind,
            "claim_event_id": final_asst["id"],
            "evidence_ids": [final_asst["id"]],
            "command": None,
            "full_command": None,
            "age": human_age(ref_ts),
            "later_files": [],
            "worked_s": timing.get("last_turn_active_s"),
            "idle_s": idle_s,
            "open_todos": open_todos,
            "summary": f"{timing_str} — {reason}",
            "ask_claude_prompt": follow_up,
        })

    rank = {"contradicted": 0, "partly_backed": 1, "stale": 2, "early_stop": 3, "unbacked": 4}
    findings.sort(key=lambda f: rank.get(f["state"], 9))
    return findings, backed_claims


def evaluate_session(extracted: Dict[str, Any], all_turns: bool = False) -> Dict[str, Any]:
    """Run deterministic Layer 1 verification on an extracted session.
    `all_turns=False` (default live mode) checks the final stop turn; `all_turns=True` (backfill) scans every `end_turn` stop."""
    meta = extracted.get("meta") or {}
    timing = extracted.get("timing") or {}
    events = extracted.get("events") or []

    if meta.get("read_error"):
        return {
            "status": "unknown",
            "reason": f"Could not read transcript: {meta['read_error']}",
            "meta": meta,
            "timing": timing,
            "findings": [],
            "backed_claims": [],
            "has_edits": False,
        }

    code_edits: List[Tuple[int, Dict[str, Any], List[str]]] = []
    all_file_edits: List[Tuple[int, Dict[str, Any], List[str]]] = []
    bash_runs: List[Tuple[int, Dict[str, Any]]] = []
    bash_calls_by_id: Dict[str, Tuple[int, Dict[str, Any]]] = {}
    user_prompts: List[str] = []

    for idx, ev in enumerate(events):
        kind = ev.get("kind")
        if kind == "user_prompt" and ev.get("source") == "main":
            user_prompts.append(ev.get("text") or "")
        elif kind == "file_edit":
            files = ev.get("files") or []
            if files:
                all_file_edits.append((idx, ev, files))
            code_files = [f for f in files if not is_non_code_path(f)]
            if code_files:
                code_edits.append((idx, ev, code_files))
        elif kind == "bash_call":
            tid = ev.get("tool_use_id")
            if tid:
                bash_calls_by_id[tid] = (idx, ev)
        elif kind == "tool_result" and ev.get("tool_name") == "Bash":
            tid = ev.get("tool_use_id")
            call_idx, call_ev = bash_calls_by_id.get(tid, (idx, {}))
            cmd = ev.get("command") or call_ev.get("command") or ""
            bash_runs.append((idx, {
                "result_event_id": ev["id"],
                "call_event_id": ev.get("call_event_id") or call_ev.get("id"),
                "timestamp": ev.get("timestamp") or call_ev.get("timestamp") or "",
                "source": ev.get("source", "main"),
                "command": cmd,
                "output": ev.get("output") or "",
                "is_error": bool(ev.get("is_error")),
                "call_idx": call_idx,
            }))

    has_any_edits = len(code_edits) > 0
    user_prompts_text = "\n".join(user_prompts)

    stop_indices = [
        idx for idx, ev in enumerate(events)
        if ev.get("kind") == "assistant_message" and ev.get("source") == "main"
        and (ev.get("stop_reason") == "end_turn" or idx == len(events) - 1)
    ]
    if not stop_indices or (not has_any_edits and not bash_runs and not any(e.get("kind") == "todo_update" for e in events)):
        return {
            "status": "silent",
            "reason": "no_code_edits_or_commands",
            "meta": meta,
            "timing": timing,
            "findings": [],
            "backed_claims": [],
            "has_edits": has_any_edits,
        }

    target_stops = stop_indices if all_turns else [stop_indices[-1]]
    all_findings: List[Dict[str, Any]] = []
    all_backed: List[Dict[str, Any]] = []
    seen_cids = set()
    for sidx in target_stops:
        f_list, b_list = evaluate_stop_turn(
            events, sidx, timing, meta, code_edits, all_file_edits, bash_runs, user_prompts_text
        )
        for f in f_list:
            if f["content_id"] not in seen_cids:
                seen_cids.add(f["content_id"])
                all_findings.append(f)
        all_backed.extend(b_list)

    rank = {"contradicted": 0, "partly_backed": 1, "stale": 2, "early_stop": 3, "unbacked": 4}
    all_findings.sort(key=lambda f: rank.get(f["state"], 9))

    if all_findings:
        status = "findings"
    elif all_backed:
        status = "backed"
    else:
        status = "silent"

    return {
        "status": status,
        "meta": meta,
        "timing": timing,
        "findings": all_findings,
        "backed_claims": all_backed,
        "has_edits": has_any_edits,
        "final_event_id": events[stop_indices[-1]]["id"],
    }


def check_session_file(
    path: Path,
    include_sidechains: bool = True,
    all_turns: bool = False,
    wait_lag_s: float = 0.0,
    now_iso: Optional[str] = None,
) -> Dict[str, Any]:
    extracted = extract_session(path, include_sidechains=include_sidechains, wait_lag_s=wait_lag_s, now_iso=now_iso)
    return evaluate_session(extracted, all_turns=all_turns)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Deterministic Layer 1 claim & early-stop check for Claude Code.")
    ap.add_argument("session", help="Path to session .jsonl file")
    ap.add_argument("--no-sidechains", action="store_true")
    ap.add_argument("--all-turns", action="store_true", help="Scan every end_turn stop in the session")
    ap.add_argument("--wait-lag", type=float, default=0.0, help="Wait up to N seconds for async JSONL flush")
    args = ap.parse_args(argv)
    res = check_session_file(
        Path(args.session).expanduser(),
        include_sidechains=not args.no_sidechains,
        all_turns=args.all_turns,
        wait_lag_s=args.wait_lag,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 2 if res["status"] == "unknown" else 0


if __name__ == "__main__":
    raise SystemExit(main())
