# Receipts for Claude Code (`session-receipts`)

**Cheap proof on every turn: Claude says it's done, Receipts shows what the session log can prove.**

Checks Claude Code's test/build/typecheck/lint claims, **how long Claude worked vs. time since Claude stopped**, and early stops deterministically against `~/.claude/projects/*/*.jsonl` (plus subagent logs) — zero LLM, zero API keys, Python 3.9+ stdlib only.

Silent when there's nothing to check. When a claim checks out you get one dim line leading with what ran and ending with how long Claude worked; a flagged claim or early stop gets a highlighted row above your prompt; if the checker fails to run, you get a `receipt !` error row so failure never looks like "all clear."

## Worked Examples

### 1. Failed Build + Scoped Test Claim (`examples/sample-session.jsonl`)
Claude replied: *"Done! Added `--resume`, all tests pass and the build passes."*

```text
receipt ✗ (2) "the build passes" — `npm run build` failed (2 min ago: src/cli.ts(44,12): error TS2345)
[Rerun npm run build]  [Copy follow-up]  [Dismiss]  [Details]
```

Full report (`examples/sample-report.md`):
- **✗ [RC-01 · contradicted]** `"the build passes"` — `npm run build` failed (`E-8-0d33f305`, `E-6-1de7d749`, `E-7-2ec73f3c`)
- **~ [RC-02 · partly backed]** `"all tests pass"` — only ran scoped `pytest tests/test_cli.py` (`E-8-0d33f305`, `E-4-ffc4bbc8`, `E-5-ec31c9d9`)

### 2. Early Stop While You Were Away (`RC-08`)
You stepped away for 25 minutes; Claude stopped after 45 seconds with 2 open tasks:

```text
receipt ⏸ worked 45s · waiting on you 24m — todo list still shows 2 open tasks: Migrate /orders
[Copy "keep going"]  [Dismiss]  [Details]
```

*(Timing definition: `worked` measures from your prompt to Claude's last message, minus waits on you; `waiting on you` appears once Claude has been stopped for ≥ 5 min. Finishing cleanly in 45s with no open tasks and no deferral shows only a neutral dim timing chip — finishing fast is never penalized.)*

`Rerun <cmd>` executes that exact command in your repo with `bash -o pipefail -c` **only when you click it**, and replaces the row in place with the real exit code. For `RC-07` (test edited after failure), Receipts hides `Rerun` and offers `Show test diff` (`git diff -- <files>`) instead.

## Install

### Claude Code Plugin (one-line band above your prompt + plain-text `Stop` hook + `/receipts`)
```bash
/plugin marketplace add RyanFDing/session-receipts
/plugin install receipts@session-receipts
```
Then run `/receipts backfill` to scan your last 20 sessions in this repo immediately (zero API keys; shows active/elapsed time totals plus any verifiable past catches).

### Any Agent Skills Host (Codex, Antigravity, Cursor, Gemini CLI)
```bash
npx skills add RyanFDing/session-receipts
```

### Or Paste to Your Agent
> Install the `receipts` plugin from `https://github.com/RyanFDing/session-receipts` and run `/receipts backfill` on my last 20 sessions here.

## What It Checks (`RC-01` – `RC-09`)

Diff reviewers (`trailofbits/skills` `second-opinion`, `openai/codex-plugin-cc`) inspect git diffs, not the session log. Statuslines (`claude-hud`, `ccstatusline`) inspect the log, but only print counters. Receipts checks eight deterministic rules (plus `RC-06` fail-to-unknown):

- **`RC-01` (`✗` contradicted):** Latest matching command failed without disclosed exceptions. Never auto-mutes.
- **`RC-02` (`~` partly backed — scoped / zero):** Claimed `"all tests pass"`, but the latest run was scoped (`-k`, `--filter`, single file) or collected 0 tests.
- **`RC-03` (`~` partly backed — piped / masked):** Latest run piped output (`| tail`) without `pipefail` and no verified pass count, or used `|| true`.
- **`RC-04` (`▲` stale):** Latest passing run happened before later edits to code files (docs/Markdown edits ignored).
- **`RC-05` (`?` unbacked):** Claimed tests/build/typecheck/lint passed with zero matching runs in the session or subagent logs (always notes *may have run elsewhere*).
- **`RC-07` (`~` partly backed — test edited after failure):** A test, `conftest`, snapshot, or runner config file was edited *between a failing run and the passing run behind the claim* without mention or user request.
- **`RC-08` (`⏸` early stop + worked vs. waiting-on-you time):** Todo list still shows open tasks or Claude paused to ask whether to continue with zero blocking error (exempts pauses you asked for; amber only after ≥ 5 min wait; `Copy "keep going"` only for open-task stops).
- **`RC-09` (`~` partly backed — skipped tests grew / majority skipped):** Skipped count increased during the session or exceeded passed tests on an `"all tests pass"` claim (steady small skips stay on the dim clean line).

## Modes

| Mode | Unit | Finds | Misses | Cost |
|---|---|---|---|---|
| `quick` (default) | Latest session + subagent logs | `RC-01`–`RC-09` on test/build/typecheck/lint claims, test edits after failure, early stops, and worked vs. waiting-on-you time | Semantic ask gaps; checks run in another terminal or CI | Seconds, local |
| `backfill` | Last 20 sessions in repo (all `end_turn` stops) | Past summary, active/elapsed time totals, and strongest verifiable catch (`E-<line>-<sha8>`) | Same as `quick` | Seconds, local |
| `full` (opt-in) | Session + external verifier (`agy`, Gemini API, Codex, OpenAI, or `copy`) | + Closed-question check of explicit user asks (`do`, inverse `keep/don't`, `withdrawn`) | Off-transcript work; asks verbatim consent before sending diff + prompts | 1 model call |

## What It Can't See

- **Test suite (CI-checked):** Passes its own 14 test cases (8 failure cases it should catch, 6 normal sessions it should stay quiet on). Real-world accuracy is unmeasured, which is why the band tracks your own `you marked X of Y flags wrong` (shown once you have ≥ 10 flags) and auto-mutes noisy non-contradicted rules (`RC-01` never auto-mutes; restore anytime with `python3 skills/receipts/scripts/state.py unmute RC-xx`).
- **Off-transcript checks:** Cannot see commands you ran in another pane, git hooks, or CI.
- **Privacy in `full` mode:** `quick` and `backfill` never touch the network. `full` mode asks verbatim consent before every network send, always offers `--backend copy` (nothing leaves your machine), and blocks sends in repos with `.receipts-ignore` or paths listed in a configured exclude file (`$RECEIPTS_EXCLUDE_FILE` or `~/.config/session-receipts/exclude.txt`).

## Run Locally / Develop

```bash
python3 -m unittest discover -s tests -v
python3 bench/run_bench.py
python3 scripts/validate_package.py
python3 scripts/build_zip.py
```

## License

MIT
