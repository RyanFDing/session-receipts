# Report & Baseline Schema

## `findings.json` (`report.py <session> --format json`)
- `status`: `"silent" | "backed" | "findings" | "unknown"`
- `findings`: array sorted worst-first (`contradicted` → `partly_backed` → `stale` → `unbacked`), each containing:
  - `rule_id`: `RC-01`..`RC-06`
  - `content_id`: stable `sha256:...` hash for `baseline.json` diffing
  - `state`, `severity` (`P0`/`P1`/`P2`), `category`, `claim`, `claim_event_id`, `evidence_ids`, `command`, `age`, `later_files`, `summary`, `ask_claude_prompt`
- `backed_claims`: array of verified claims with exact `command`, `scope` (`full`/`scoped`), `pass_count`, and `evidence_ids`.

## `baseline.json`
Write known findings once with `--write-baseline baseline.json`, then pass `--baseline baseline.json` on subsequent runs to surface only new findings.

## Separate Harness Facts (`--session-facts`)
Model, effort, disclosed refusals, and `thinking_dropped` counts are excluded from default reports so users never mistake harness metadata for causal proof. Pass `--session-facts` (or `/receipts session`) to inspect them separately.
