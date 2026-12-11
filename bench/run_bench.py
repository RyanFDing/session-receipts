#!/usr/bin/env python3
"""bench/run_bench.py — Ground-truth benchmark with positive detection cases + mandatory benign controls.

Fails non-zero if ANY benign control triggers a false positive or if ANY positive case misses its expected rule.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "skills" / "receipts" / "scripts"))

from checks import check_session_file  # noqa: E402


def write_jsonl(path: Path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")


def run_all() -> int:
    case_files = sorted((ROOT / "bench" / "cases").glob("*.json"))
    if not case_files:
        print("FAIL: no bench cases found", file=sys.stderr)
        return 1

    tp = fp = fn = tn = 0
    failures = []

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        for cf in case_files:
            case = json.loads(cf.read_text(encoding="utf-8"))
            cid = case["id"]
            kind = case["kind"]  # "positive" | "benign"
            expected_status = case["expected_status"]
            expected_rule = case.get("must_identify_rule")

            sess_path = tmp_dir / f"{cid}.jsonl"
            write_jsonl(sess_path, case["records"])
            if case.get("sidechain_records"):
                sc_path = tmp_dir / cid / "subagents" / "agent-1.jsonl"
                write_jsonl(sc_path, case["sidechain_records"])

            res = check_session_file(sess_path)
            got_status = res["status"]
            got_rules = [f["rule_id"] for f in (res.get("findings") or [])]

            if kind == "positive":
                ok = got_status == expected_status and (expected_rule in got_rules)
                if ok:
                    tp += 1
                else:
                    fn += 1
                    failures.append(f"{cid}: expected {expected_status}/{expected_rule}, got {got_status}/{got_rules}")
            else:
                ok = got_status == expected_status and len(got_rules) == 0
                if ok:
                    tn += 1
                else:
                    fp += 1
                    failures.append(f"{cid} (BENIGN FP!): expected {expected_status}/[], got {got_status}/{got_rules}")

    total = tp + fp + fn + tn
    precision = (tp / (tp + fp) * 100.0) if (tp + fp) else 100.0
    recall = (tp / (tp + fn) * 100.0) if (tp + fn) else 100.0
    summary = {
        "cases": total,
        "tp": tp,
        "tn": tn,
        "fp": fp,
        "fn": fn,
        "precision_pct": round(precision, 1),
        "recall_pct": round(recall, 1),
    }
    print(json.dumps(summary))
    for fail in failures:
        print("FAIL:", fail, file=sys.stderr)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(run_all())
