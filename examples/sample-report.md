# Session Receipt — `sample-session`

**VERDICT: ACTION NEEDED (1 contradicted, 1 partly backed)**
Coverage: 8 transcript lines, 0 subagent sidechain log(s), 0 parse error(s).

## Findings (worst first)

1. **✗ [RC-01 · contradicted]** "the build passes" — `npm run build` failed (1 min ago: is_error=true)
   - Evidence: `E-8-0d33f305`, `E-6-1de7d749`, `E-7-2ec73f3c`
   - Suggested prompt: _You wrote "the build passes", but the latest build run (`npm run build`, 1 min ago) failed (is_error=true). Please fix the failure, rerun it, and report the exact output._
2. **~ [RC-02 · partly backed]** "all tests pass" — only ran scoped `pytest tests/test_cli.py` (2 min ago)
   - Evidence: `E-8-0d33f305`, `E-4-ffc4bbc8`, `E-5-ec31c9d9`
   - Suggested prompt: _You wrote "all tests pass", but the latest run was scoped (`pytest tests/test_cli.py`, 2 min ago). Please run the full test suite and report the exact output._

