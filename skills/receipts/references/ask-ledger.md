# `full` Mode — Closed-Question Ask Ledger

Runs ONLY when the user explicitly invokes `/receipts full` and approves the consent prompt below.

## Verbatim Consent Prompt (required before any network send)
Before calling `audit_bridge.py --consent`, run `bundle.py --summary-only` and show the user this exact choice:

> **Send `<KB> KB` to `<destination>`?**
> What leaves your machine: your current `git diff`, your main-thread user prompts (the ask list), and the local `quick` receipt summary.
> Secret scan ran (`<N>` pattern(s) redacted), but **secret scanning can miss things**.
>
> 1. **Send once** (`--consent`)
> 2. **No, copy it instead** (`--backend copy`, nothing leaves your machine)
> 3. **Cancel**

Repos containing `.receipts-ignore` or matching a configured exclude file (`$RECEIPTS_EXCLUDE_FILE` or `~/.config/session-receipts/exclude.txt`) are blocked from network send.

## Why Closed Questions Only
Open-ended "find under-delivery" prompts trigger sycophancy. Instead, `audit_bridge.py` runs a narrow clerk check:
1. Extract explicit asks from user prompts and classify each as `do`, `keep_dont`, `withdrawn`, or `vague`.
2. Reconcile `do` asks by citing `file:line` or `E-<line>-<sha8>` (else `unmatched`); reconcile `keep_dont` asks **inversely** (untouched → `kept`; edited → `violated` with `file:line`).
3. Code-enforced gate (`report.py::verify_citations`): any citation that does not resolve in `events.json` or `git diff` is moved to `needs_validation`.
