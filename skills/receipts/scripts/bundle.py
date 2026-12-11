#!/usr/bin/env python3
"""bundle.py — Build size-capped, secret-scanned Layer 2/3 handoff bundles with honest disclosure (M6).

Honors ~/.vault-automation/exclude.txt and repo `.receipts-ignore`.
Never guarantees zero secrets — explicitly reports `Secret scan found N matches (scans aren't perfect)`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from advise import is_excluded, load_exclude_patterns  # noqa: E402
from checks import evaluate_session  # noqa: E402
from extract import extract_session  # noqa: E402

SECRET_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{20,}\b")),
    ("anthropic_or_openai_key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{20,}\b")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----.*?-----END [A-Z ]+ PRIVATE KEY-----", re.S)),
    ("env_secret_assign", re.compile(r"(?i)\b([A-Z0-9_]*(?:SECRET|TOKEN|API_KEY|PASSWORD|PRIVATE_KEY)[A-Z0-9_]*)\s*=\s*['\"]?([^\s'\"`]{8,})['\"]?")),
]


def scrub_secrets(text: str) -> Tuple[str, int]:
    count = 0
    out = text
    for name, pat in SECRET_PATTERNS:
        def repl(m: re.Match) -> str:
            nonlocal count
            count += 1
            return f"[REDACTED:{name}]"
        out = pat.sub(repl, out)
    return out, count


def check_repo_excluded(repo_dir: Path) -> Optional[str]:
    if (repo_dir / ".receipts-ignore").exists():
        return "repo contains .receipts-ignore"
    excludes = load_exclude_patterns()
    if is_excluded(repo_dir, excludes):
        return "repo matches configured exclude list"
    return None


def read_git_diff(repo_dir: Path, max_bytes: int = 45000) -> str:
    try:
        r = subprocess.run(
            ["git", "-C", str(repo_dir), "diff", "HEAD", "--", ".", ":(exclude)*lock*", ":(exclude)*.min.*"],
            capture_output=True, text=True, timeout=15,
        )
        diff = r.stdout
        if not diff.strip():
            r2 = subprocess.run(
                ["git", "-C", str(repo_dir), "diff", "HEAD~1..HEAD", "--", ".", ":(exclude)*lock*", ":(exclude)*.min.*"],
                capture_output=True, text=True, timeout=15,
            )
            diff = r2.stdout
        return diff[:max_bytes]
    except Exception:
        return ""


def build_bundle(session_path: Path, repo_dir: Optional[Path] = None, max_bytes: int = 65000) -> Dict[str, Any]:
    extracted = extract_session(session_path)
    meta = extracted["meta"]
    events = extracted["events"]
    cwd = repo_dir or (Path(meta["cwd"]) if meta.get("cwd") else Path.cwd())

    blocked_reason = check_repo_excluded(cwd)
    if blocked_reason:
        return {"blocked": True, "reason": blocked_reason}

    receipt = evaluate_session(extracted)
    user_prompts = [
        {"event_id": ev["id"], "text": ev["text"][:3000]}
        for ev in events
        if ev.get("kind") == "user_prompt" and ev.get("source") == "main"
    ]
    diff_raw = read_git_diff(cwd, max_bytes=max_bytes // 2)
    diff_clean, n_diff_secrets = scrub_secrets(diff_raw)

    prompts_clean = []
    n_prompt_secrets = 0
    for p in user_prompts:
        txt, n = scrub_secrets(p["text"])
        n_prompt_secrets += n
        prompts_clean.append({"event_id": p["event_id"], "text": txt})

    payload = {
        "session_id": meta.get("session_id"),
        "user_prompts": prompts_clean,
        "layer1_receipt": {
            "status": receipt.get("status"),
            "findings": receipt.get("findings"),
            "backed_claims": receipt.get("backed_claims"),
        },
        "git_diff": diff_clean,
        "valid_event_ids": [ev["id"] for ev in events],
    }
    serialized = json.dumps(payload, indent=2, ensure_ascii=False)
    total_secrets = n_diff_secrets + n_prompt_secrets
    kb = max(1, round(len(serialized.encode("utf-8")) / 1024))
    scan_note = (
        f"Secret scan redacted {total_secrets} pattern(s) (scans aren't perfect)."
        if total_secrets
        else "Secret scan found none (scans aren't perfect)."
    )
    return {
        "blocked": False,
        "bytes": len(serialized.encode("utf-8")),
        "kb": kb,
        "secrets_redacted": total_secrets,
        "consent_line": f"Send {kb} KB: your diff + ask list. {scan_note}",
        "payload": payload,
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build a redacted Layer 2/3 bundle with honest consent metadata.")
    ap.add_argument("session", help="Path to session .jsonl file")
    ap.add_argument("--repo", help="Repo root for git diff (defaults to session cwd)")
    ap.add_argument("--summary-only", action="store_true", help="Print size and consent line without payload")
    args = ap.parse_args(argv)

    res = build_bundle(Path(args.session).expanduser(), repo_dir=Path(args.repo).expanduser() if args.repo else None)
    if res.get("blocked"):
        print(json.dumps(res, indent=2))
        return 3
    if args.summary_only:
        print(json.dumps({k: v for k, v in res.items() if k != "payload"}, indent=2))
    else:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
