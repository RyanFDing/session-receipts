#!/usr/bin/env python3
"""scripts/validate_package.py — CI guard enforcing single-version sync, SKILL.md budgets, rule IDs, links, and bench pass."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def fail(msg: str) -> None:
    print(f"VALIDATE FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def main() -> int:
    # 1. Single source of truth for version in .claude-plugin/plugin.json
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    version = plugin.get("version")
    if not version or not re.match(r"^\d+\.\d+\.\d+$", version):
        fail(f"invalid version in plugin.json: {version!r}")

    mkt = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    if "version" in mkt:
        fail("marketplace.json must not duplicate top-level version")

    # 2. SKILL.md size and frontmatter budgets (P2)
    skill_md = ROOT / "skills" / "receipts" / "SKILL.md"
    text = skill_md.read_text(encoding="utf-8")
    lines = text.splitlines()
    if len(lines) > 200:
        fail(f"SKILL.md exceeds 200 lines ({len(lines)})")
    m_fm = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m_fm:
        fail("SKILL.md missing YAML frontmatter")
    fm = m_fm.group(1)
    m_name = re.search(r"^name:\s*(.+)$", fm, re.M)
    m_desc = re.search(r"^description:\s*(.+)$", fm, re.M)
    if not m_name or m_name.group(1).strip() != "receipts":
        fail("SKILL.md frontmatter name must be 'receipts'")
    if not m_desc:
        fail("SKILL.md frontmatter missing description")
    desc = m_desc.group(1).strip()
    if len(desc) > 300:
        fail(f"SKILL.md description exceeds 300 chars ({len(desc)})")
    if "not for" not in desc.lower():
        fail("SKILL.md description must include an explicit negative trigger ('Not for ...')")

    # 3. Referenced files exist
    for rel in re.findall(r"`(references/[a-z0-9_.-]+\.md)`", text):
        if not (ROOT / "skills" / "receipts" / rel).is_file():
            fail(f"SKILL.md references missing file: {rel}")

    # 4. Rule IDs in checks.py match references/checks.md
    checks_py = (ROOT / "skills" / "receipts" / "scripts" / "checks.py").read_text(encoding="utf-8")
    checks_md = (ROOT / "skills" / "receipts" / "references" / "checks.md").read_text(encoding="utf-8")
    py_ids = set(re.findall(r'"(RC-\d+)"', checks_py))
    md_ids = set(re.findall(r"`(RC-\d+)`", checks_md))
    if py_ids != md_ids:
        fail(f"rule ID drift between checks.py ({sorted(py_ids)}) and checks.md ({sorted(md_ids)})")

    # 5. Run bench and verify README docs-sync
    r = subprocess.run([sys.executable, str(ROOT / "bench" / "run_bench.py")], capture_output=True, text=True)
    if r.returncode != 0:
        fail(f"bench failed: {r.stderr}")
    bench = json.loads(r.stdout.strip())
    if bench["fp"] != 0 or bench["fn"] != 0:
        fail(f"bench not clean: {bench}")

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    expected_line = f"Passes its own {bench['cases']} test cases ({bench['tp']} failure cases it should catch, {bench['tn']} normal sessions it should stay quiet on)"
    if expected_line not in readme:
        fail(f"README docs-sync drift: expected '{expected_line}' in README.md")

    print(f"OK: version={version}, SKILL.md={len(lines)} lines, desc={len(desc)} chars, rules={len(py_ids)}, bench={bench['cases']}/{bench['cases']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
