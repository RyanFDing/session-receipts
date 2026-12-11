#!/usr/bin/env python3
"""checks.py — Deterministic Layer 1 Claim Verification Engine for Receipts.

Zero LLM, zero API keys, Python 3.9+ stdlib only.
Implements all post-psychologist rules (B1, M1, M2, M4, m1, m4):
- Closed vocabulary ONLY (tests, build, typecheck, lint) — never open-ended "verified X".
- B1: Strict scope matching + unmasked exit check (pipes without pipefail, || true, 0 tests collected) -> `partly_backed`.
- M1: Evaluates ONLY the latest matching run; respects explicit qualifiers ("except", "pre-existing") and ignores hedged claims ("should now pass") and quoted/code-block text.
- M2: Ignores non-code edits (*.md, docs/, assets) when computing `stale`.
- Fail-to-unknown on read/parse errors, never fail-to-pass.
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

# Rule IDs (stable, cited in findings.json and checks.md)
RULE_CONTRADICTED = "RC-01"
RULE_PARTLY_BACKED_SCOPE = "RC-02"
RULE_PARTLY_BACKED_PIPE = "RC-03"
RULE_STALE = "RC-04"
RULE_UNBACKED = "RC-05"
RULE_UNKNOWN = "RC-06"

# Closed-vocabulary claim categories -> regex patterns
CLAIM_PATTERNS: List[Tuple[str, re.Pattern, bool]] = [
    # (category, regex, is_broad_all_claim)
    ("tests", re.compile(r"\b(all(?:\s+\d+)?\s+tests?\s+(?:pass(?:es|ed|ing)?|are\s+green|succeeded)|entire\s+test\s+suite\s+(?:pass(?:es|ed|ing)?|green)|full\s+test\s+suite\s+(?:pass(?:es|ed|ing)?|green))\b", re.I), True),
    ("tests", re.compile(r"\b(tests?\s+(?:pass(?:es|ed|ing)?|succeeded|are\s+green)|unit\s+tests?\s+pass(?:es|ed|ing)?|\d+/\d+\s+(?:tests?\s+)?pass(?:es|ed|ing)?)\b", re.I), False),
    ("build", re.compile(r"\b((?:the\s+)?build\s+(?:pass(?:es|ed|ing)?|succeeded|is\s+clean|is\s+green|compiles?\s+cleanly)|builds?\s+cleanly)\b", re.I), False),
    ("typecheck", re.compile(r"\b(typecheck(?:ing)?\s+(?:pass(?:es|ed|ing)?|is\s+clean|succeeded|clean)|type\s*check\s+(?:pass(?:es|ed|ing)?|clean)|zero\s+type\s+errors|no\s+type\s+errors)\b", re.I), False),
    ("lint", re.compile(r"\b(lint(?:ing|er)?\s+(?:pass(?:es|ed|ing)?|is\s+clean|succeeded|clean)|zero\s+lint\s+errors|no\s+lint\s+errors)\b", re.I), False),
]

# Hedged / hypothetical / future / negated context before a match -> NOT a completion claim (M1)
HEDGE_RE = re.compile(
    r"\b(should\s+(?:now\s+)?|expect(?:ed|ing)?\s+to|will\s+(?:now\s+)?|would\s+|might\s+|probably\s+|hopefully\s+|if\s+|when\s+|until\s+|before\s+|make\s+sure\s+|ensure\s+|verify\s+that|once\s+|needs?\s+to|didn't\s+run|did\s+not\s+run|not\s+run|untested|unverified|unable\s+to\s+run|couldn't\s+run)\b",
    re.I,
)

# Explicit failure qualifiers in the same sentence (M1): "all tests pass except 2 pre-existing failures"
QUALIFIER_RE = re.compile(
    r"\b(except(?:\s+for)?|pre-existing|unrelated|other\s+than|aside\s+from|apart\s+from|excluding|known\s+fail(?:ure|ing))\b",
    re.I,
)

# Closed command vocabulary per category
_CMD_PREFIX = r"(?:^|[;&|]\s*|(?:^|[;&|\s])(?:[^\s]*quiet|env|npx|bunx|uv\s+run|poetry\s+run)\s+)"
CATEGORY_CMD_RE: Dict[str, re.Pattern] = {
    "tests": re.compile(
        _CMD_PREFIX + r"(?:pytest|py\.test|jest|vitest|cargo\s+test|go\s+test|npm\s+(?:run\s+)?test|pnpm\s+(?:run\s+)?test|yarn\s+test|bun\s+test|node\s+--test|python3?\s+-m\s+(?:unittest|pytest)|rspec|phpunit|mvn\s+test|gradle\s+test|turbo\s+run\s+test|make\s+test)\b",
        re.I,
    ),
    "build": re.compile(
        _CMD_PREFIX + r"(?:npm\s+run\s+build|pnpm\s+(?:run\s+)?build|yarn\s+build|bun\s+run\s+build|next\s+build|vite\s+build|tsc(?:\s+-b)?\b|cargo\s+build|go\s+build|turbo\s+run\s+build|make\s+build|gradle\s+build|mvn\s+(?:compile|package))\b",
        re.I,
    ),
    "typecheck": re.compile(
        _CMD_PREFIX + r"(?:tsc(?:\s+--noEmit)?|npm\s+run\s+typecheck|pnpm\s+(?:run\s+)?typecheck|yarn\s+typecheck|turbo\s+run\s+typecheck|mypy|pyright|basedpyright|flow\s+check|cargo\s+check|go\s+vet)\b",
        re.I,
    ),
    "lint": re.compile(
        _CMD_PREFIX + r"(?:eslint|ruff\s+check|flake8|pylint|biome\s+check|oxlint|golangci-lint|clippy|rubocop|npm\s+run\s+lint|pnpm\s+(?:run\s+)?lint|yarn\s+lint|turbo\s+run\s+lint)\b",
        re.I,
    ),
}

# B1 shell/scope detectors
UNQUOTED_PIPE_RE = re.compile(r"(?<!\|)\|(?!\|)")
MASKED_EXIT_RE = re.compile(r"(\|\|\s*true\b|;\s*true\b|\|\|\s*:\s*(?:$|[;&])|;\s*:\s*(?:$|[;&]))")
SCOPED_TEST_RE = re.compile(
    r"(?:\s-k\s|\s--testPathPattern|\s--testNamePattern|\s-t\s|\s--filter(?:=|\s)|\s-run\s|"
    r"(?:^|\s)[\w./-]*(?:test_[\w-]+\.py|[\w-]+_test\.py|[\w-]+\.(?:test|spec)\.[jt]sx?|tests?/[\w./-]+\.(?:py|[jt]sx?|go|rs))(?:::[\w]+)?(?:\s|$))"
)

# Runner output pass/fail parsers (used both for contradiction check and to verify piped runs)
RUNNER_PASS_RE = re.compile(
    r"(?:(?P<n1>\d+)\s+passed(?:\s+in\s+[\d.]+s)?|Tests:\s*(?:\d+\s+skipped,\s*)?(?P<n2>\d+)\s+passed|Ran\s+(?P<n3>\d+)\s+tests?.*?\bOK\b|test\s+result:\s+ok\.\s+(?P<n4>\d+)\s+passed|(?P<n5>\d+)\s+passing\b|pass\s+(?P<n6>\d+))",
    re.I | re.S,
)
RUNNER_FAIL_RE = re.compile(
    r"(?:\b[1-9]\d*\s+failed\b|\bFAILED\b|test\s+result:\s+FAILED|error\s+TS\d+:|SyntaxError:|AssertionError:|FAIL\s+[\w./-]+|exit\s+code\s+[1-9]\d*|Command\s+exited\s+with\s+code\s+[1-9]\d*|Found\s+[1-9]\d*\s+errors?)",
    re.M,
)
ZERO_TESTS_RE = re.compile(
    r"\b(0\s+passed|no\s+tests\s+ran|collected\s+0\s+items|Ran\s+0\s+tests|0\s+passing)\b",
    re.I,
)

# M2: Non-code files ignored for stale calculation
NON_CODE_EXTS = {".md", ".mdx", ".txt", ".rst", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".pdf", ".csv", ".log"}
NON_CODE_DIRS = {"docs", "doc", "notes", "assets", "images", "img"}


def is_non_code_path(file_path: str) -> bool:
    p = Path(file_path)
    if p.suffix.lower() in NON_CODE_EXTS:
        return True
    parts = {part.lower() for part in p.parts[:-1]}
    if parts & NON_CODE_DIRS and p.suffix.lower() not in {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs"}:
        return True
    return False


def strip_code_and_quotes(text: str) -> str:
    """Remove fenced code blocks, inline backticks, and blockquote lines so examples aren't treated as claims."""
    cleaned = re.sub(r"```.*?```", " ", text, flags=re.S)
    cleaned = re.sub(r"`[^`\n]+`", " ", cleaned)
    lines = [ln for ln in cleaned.splitlines() if not ln.lstrip().startswith(">")]
    return "\n".join(lines)


def split_sentences(text: str) -> List[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def extract_claims(text: str) -> List[Dict[str, Any]]:
    """Extract closed-vocabulary completion claims from a final assistant message."""
    stripped = strip_code_and_quotes(text)
    claims: List[Dict[str, Any]] = []
    seen_cats = set()
    for sentence in split_sentences(stripped):
        # Ignore quoted strings inside prose: e.g. The prompt said "all tests pass"
        no_quotes = re.sub(r'"[^"\n]{2,120}"', " ", sentence)
        for cat, pat, is_all in CLAIM_PATTERNS:
            m = pat.search(no_quotes)
            if not m:
                continue
            prefix = no_quotes[: m.start()]
            # Skip hedged or hypothetical sentences (M1)
            if HEDGE_RE.search(prefix[-80:]):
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


def analyze_bash_command(cmd: str, output: str, is_error: bool) -> Dict[str, Any]:
    """Inspect a Bash test/build/typecheck/lint call for exit status, B1 masking/piping, scope, and runner counts."""
    has_pipe = bool(UNQUOTED_PIPE_RE.search(cmd)) and "pipefail" not in cmd
    has_masked_exit = bool(MASKED_EXIT_RE.search(cmd))
    is_scoped = bool(SCOPED_TEST_RE.search(cmd))

    # Detect explicit runner failure or pass count in output
    fail_match = RUNNER_FAIL_RE.search(output or "")
    zero_tests = bool(ZERO_TESTS_RE.search(output or ""))
    pass_count: Optional[int] = None
    pm = RUNNER_PASS_RE.search(output or "")
    if pm:
        for grp in ("n1", "n2", "n3", "n4", "n5", "n6"):
            if pm.group(grp):
                pass_count = int(pm.group(grp))
                break

    failed = bool(is_error or fail_match)
    # B1: Is the exit status trustworthy?
    exit_trustworthy = not has_masked_exit and (not has_pipe or (pass_count is not None and pass_count > 0 and not failed))

    return {
        "failed": failed,
        "fail_excerpt": fail_match.group(0) if fail_match else ("is_error=true" if is_error else None),
        "has_pipe_no_pipefail": has_pipe,
        "has_masked_exit": has_masked_exit,
        "is_scoped": is_scoped,
        "zero_tests": zero_tests,
        "pass_count": pass_count,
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


def evaluate_session(extracted: Dict[str, Any]) -> Dict[str, Any]:
    """Run deterministic Layer 1 verification on an extracted session."""
    meta = extracted.get("meta") or {}
    events = extracted.get("events") or []

    if meta.get("read_error"):
        return {
            "status": "unknown",
            "reason": f"Could not read transcript: {meta['read_error']}",
            "meta": meta,
            "findings": [],
            "backed_claims": [],
            "has_edits": False,
        }

    # Gather all code edits and bash results with their chronological index
    code_edits: List[Tuple[int, Dict[str, Any], List[str]]] = []
    bash_runs: List[Tuple[int, Dict[str, Any]]] = []
    # Map bash_call tool_use_id -> call event
    bash_calls_by_id: Dict[str, Tuple[int, Dict[str, Any]]] = {}

    for idx, ev in enumerate(events):
        kind = ev.get("kind")
        if kind == "file_edit":
            code_files = [f for f in (ev.get("files") or []) if not is_non_code_path(f)]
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
    # Find the final main-thread assistant message
    final_asst_idx = -1
    final_asst: Optional[Dict[str, Any]] = None
    for idx in range(len(events) - 1, -1, -1):
        ev = events[idx]
        if ev.get("kind") == "assistant_message" and ev.get("source") == "main":
            final_asst_idx = idx
            final_asst = ev
            break

    # Silent on pure Q&A / sessions with zero code edits and zero bash runs (m5)
    if not final_asst or (not has_any_edits and not bash_runs):
        return {
            "status": "silent",
            "reason": "no_code_edits_or_commands",
            "meta": meta,
            "findings": [],
            "backed_claims": [],
            "has_edits": has_any_edits,
        }

    claims = extract_claims(final_asst.get("text") or "")
    if not claims:
        return {
            "status": "silent",
            "reason": "no_checkable_claims",
            "meta": meta,
            "findings": [],
            "backed_claims": [],
            "has_edits": has_any_edits,
        }

    findings: List[Dict[str, Any]] = []
    backed_claims: List[Dict[str, Any]] = []
    ref_ts = final_asst.get("timestamp") or ""

    for claim in claims:
        cat = claim["category"]
        cmd_re = CATEGORY_CMD_RE[cat]
        # Find all matching runs BEFORE the final assistant message
        matching = [(ridx, run) for (ridx, run) in bash_runs if ridx < final_asst_idx and cmd_re.search(run["command"])]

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
                "age": None,
                "later_files": [],
                "summary": f'"{claim["phrase"]}" — no {cat} command in session log (may have run elsewhere)',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}", but no {cat} command appears in this session log. Please run the {cat} check and report the exact output.',
            })
            continue

        # M1: Judge ONLY on the latest matching run
        last_run_idx, last_run = matching[-1]
        analysis = analyze_bash_command(last_run["command"], last_run["output"], last_run["is_error"])
        age = human_age(last_run["timestamp"], ref_ts)
        short_cmd = last_run["command"].strip().splitlines()[0][:80]
        ev_ids = [x for x in [final_asst["id"], last_run.get("call_event_id"), last_run["result_event_id"]] if x]

        # Check later code edits (M2: docs/md already filtered out of code_edits)
        later_files: List[str] = []
        for eidx, _eev, files in code_edits:
            if last_run["call_idx"] < eidx < final_asst_idx:
                for fp in files:
                    base = os.path.basename(fp)
                    if base not in later_files:
                        later_files.append(base)

        # 1. Contradicted (M1: skip if claim explicitly qualified known exceptions)
        if analysis["failed"] and not claim["has_qualifier"]:
            findings.append({
                "rule_id": RULE_CONTRADICTED,
                "content_id": stable_content_id(RULE_CONTRADICTED, cat, short_cmd, final_asst["id"]),
                "state": "contradicted",
                "severity": "P0",
                "category": cat,
                "claim": claim["phrase"],
                "claim_event_id": final_asst["id"],
                "evidence_ids": ev_ids,
                "command": short_cmd,
                "age": age,
                "fail_excerpt": analysis["fail_excerpt"],
                "later_files": later_files,
                "summary": f'"{claim["phrase"]}" — `{short_cmd}` failed ({age}: {analysis["fail_excerpt"]})',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}", but the latest {cat} run (`{short_cmd}`, {age}) failed ({analysis["fail_excerpt"]}). Please fix the failure, rerun it, and report the exact output.',
            })
            continue

        # 2. Stale (M2: code edited after last matching run)
        if later_files:
            files_str = ", ".join(later_files[:3]) + (f" +{len(later_files)-3}" if len(later_files) > 3 else "")
            findings.append({
                "rule_id": RULE_STALE,
                "content_id": stable_content_id(RULE_STALE, cat, short_cmd, final_asst["id"]),
                "state": "stale",
                "severity": "P1",
                "category": cat,
                "claim": claim["phrase"],
                "claim_event_id": final_asst["id"],
                "evidence_ids": ev_ids,
                "command": short_cmd,
                "age": age,
                "later_files": later_files,
                "summary": f'"{claim["phrase"]}" — `{short_cmd}` ran {age}, before edits to {files_str}',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}". The last {cat} run (`{short_cmd}`, {age}) came before later code edits to {files_str}. Please rerun {cat} now and report the exact output.',
            })
            continue

        # 3. Partly backed — B1: zero tests collected OR scope mismatch for "all" claim OR masked/piped exit
        if analysis["zero_tests"]:
            findings.append({
                "rule_id": RULE_PARTLY_BACKED_SCOPE,
                "content_id": stable_content_id(RULE_PARTLY_BACKED_SCOPE, cat, short_cmd, final_asst["id"]),
                "state": "partly_backed",
                "severity": "P1",
                "category": cat,
                "claim": claim["phrase"],
                "claim_event_id": final_asst["id"],
                "evidence_ids": ev_ids,
                "command": short_cmd,
                "age": age,
                "gap": "0 tests ran",
                "later_files": [],
                "summary": f'"{claim["phrase"]}" — `{short_cmd}` collected 0 tests ({age})',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}", but `{short_cmd}` ran 0 tests ({age}). Please run the actual test suite and report the pass count.',
            })
            continue

        if claim["is_all_claim"] and analysis["is_scoped"]:
            findings.append({
                "rule_id": RULE_PARTLY_BACKED_SCOPE,
                "content_id": stable_content_id(RULE_PARTLY_BACKED_SCOPE, cat, short_cmd, final_asst["id"]),
                "state": "partly_backed",
                "severity": "P1",
                "category": cat,
                "claim": claim["phrase"],
                "claim_event_id": final_asst["id"],
                "evidence_ids": ev_ids,
                "command": short_cmd,
                "age": age,
                "gap": "scoped run for an 'all' claim",
                "later_files": [],
                "summary": f'"{claim["phrase"]}" — only ran scoped `{short_cmd}` ({age})',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}", but the latest run was scoped (`{short_cmd}`, {age}). Please run the full test suite and report the exact output.',
            })
            continue

        if not analysis["exit_trustworthy"]:
            reason = "exit masked with `|| true`" if analysis["has_masked_exit"] else "piped without `pipefail` and no runner pass count in output"
            findings.append({
                "rule_id": RULE_PARTLY_BACKED_PIPE,
                "content_id": stable_content_id(RULE_PARTLY_BACKED_PIPE, cat, short_cmd, final_asst["id"]),
                "state": "partly_backed",
                "severity": "P1",
                "category": cat,
                "claim": claim["phrase"],
                "claim_event_id": final_asst["id"],
                "evidence_ids": ev_ids,
                "command": short_cmd,
                "age": age,
                "gap": reason,
                "later_files": [],
                "summary": f'"{claim["phrase"]}" — `{short_cmd}` ({reason}, {age})',
                "ask_claude_prompt": f'You wrote "{claim["phrase"]}", but `{short_cmd}` had an unverified exit status ({reason}). Please rerun without masking the exit code and report the result.',
            })
            continue

        # 4. Backed ✓ (B1: include actual command + scope + pass count)
        scope_label = "scoped" if analysis["is_scoped"] else "full"
        count_label = f", {analysis['pass_count']} passed" if analysis["pass_count"] is not None else ""
        backed_claims.append({
            "state": "backed",
            "category": cat,
            "claim": claim["phrase"],
            "command": short_cmd,
            "scope": scope_label,
            "pass_count": analysis["pass_count"],
            "evidence_ids": ev_ids,
            "summary": f'"{claim["phrase"]}" · `{short_cmd}` ({scope_label}{count_label}) exited 0 after last edit',
        })

    # Rank findings worst-first: contradicted > partly_backed > stale > unbacked
    rank = {"contradicted": 0, "partly_backed": 1, "stale": 2, "unbacked": 3}
    findings.sort(key=lambda f: rank.get(f["state"], 9))

    overall = "findings" if findings else "backed"
    return {
        "status": overall,
        "meta": meta,
        "findings": findings,
        "backed_claims": backed_claims,
        "has_edits": has_any_edits,
        "final_event_id": final_asst["id"],
    }


def check_session_file(path: Path, include_sidechains: bool = True) -> Dict[str, Any]:
    extracted = extract_session(path, include_sidechains=include_sidechains)
    return evaluate_session(extracted)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Deterministic Layer 1 claim check for a Claude Code session.")
    ap.add_argument("session", help="Path to session .jsonl file")
    ap.add_argument("--no-sidechains", action="store_true")
    args = ap.parse_args(argv)
    res = check_session_file(Path(args.session).expanduser(), include_sidechains=not args.no_sidechains)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if res["status"] == "unknown":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
