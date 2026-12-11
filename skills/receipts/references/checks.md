# Deterministic Rule Catalog (`RC-01` – `RC-06`)

Layer 1 checks closed-vocabulary completion claims ONLY: **tests**, **build**, **typecheck**, **lint**. Open-ended claims ("verified visually", "verified on GPU") are intentionally excluded from Layer 1 to keep false positives near zero.

| Rule ID | State | Severity | Tell | Why | Evidence Required | Cannot See |
|---|---|---|---|---|---|---|
| `RC-01` | `contradicted ✗` | P0 | Latest matching command exited non-zero or emitted failure output, while final turn claimed pass without naming exceptions. | Directly false completion report. **Never auto-mutes.** | Claim event ID + latest matching call/result IDs + failure excerpt. | Failures that happened only in CI or another terminal. |
| `RC-02` | `partly_backed ~` | P1 | Claimed `"all tests pass"` (or `"full suite"`), but latest run was scoped (`-k`, `--filter`, single file) or collected 0 tests. | Scoped green run does not prove full suite passes. | Claim event ID + scoped Bash command ID. | Custom wrapper scripts that hide `-k` inside a Makefile. |
| `RC-03` | `partly_backed ~` | P1 | Latest command was piped without `pipefail` (`\| tail`) with no verified pass count in output, or masked with `\|\| true`. | In bash/zsh without `pipefail`, exit 0 belongs to `tail`, not the runner. | Claim event ID + masked/piped Bash command ID. | Silent non-zero exit when `pipefail` is set inside an external wrapper script. |
| `RC-04` | `stale ⚠` | P1 | Latest passing command ran before subsequent edits to code files (`*.md`, docs, assets ignored). | Later code edits can break previously passing checks. | Claim event ID + command ID + list of later code-edit files. | Whether the later edit was a harmless comment-only change. |
| `RC-05` | `unbacked ?` | P2 | Closed-vocabulary claim (`tests`, `build`, `typecheck`, `lint`) with zero matching runs in session + sidechain logs. | No evidence in log that the check ran. | Claim event ID. | Runs executed by the user in another pane, git hooks, or CI. |
| `RC-06` | `unknown !` | — | Transcript file missing, unreadable, or corrupt. | Fail-to-unknown; never guess `backed`. | File path + error text. | Anything inside an unreadable log. |

## Explicit False-Positive Protections
- **Latest run wins (M1):** If a test failed earlier, was fixed, and passed on the latest run, the claim is `backed`, not `contradicted`.
- **Disclosed exceptions (M1):** Sentences containing `except`, `pre-existing`, `unrelated`, `other than`, or `known failure` are not flagged as `contradicted`.
- **Hedges & quotes ignored (M1):** `"should now pass"`, `"I expect tests to pass"`, code blocks, and quoted text are ignored.
- **Subagent sidechains merged:** Checks run by subagents count as real session runs.
