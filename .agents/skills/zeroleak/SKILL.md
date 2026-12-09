---
name: zeroleak
description: Redacts personally identifiable information (Chinese ID cards, bank cards, USCC/tax IDs, names, phone numbers, addresses, policy/medical/contract/invoice/case numbers, WeChat/QQ/social URLs) from local PDF files and images (medical reports, insurance policies, contracts, financial statements/invoices, resumes, and custom scenario plugins) using offline OCR, auto scenario detection, and true physical PDF redaction. Use when the user asks to redact, mask, anonymize, or desensitize local documents before sharing. Do not use for plain text editing or source code secret scanning.
---

# ZeroLeak Document Redactor

Execute local, offline true redaction on PDFs and images via the bundled wrapper script `scripts/run.sh`. Never attempt to redact PDFs by drawing opaque boxes with ad-hoc scripts, and never upload user files to external APIs.

## Safety & Privacy Rules (Zero-Read Policy)

1. **NEVER Read the Original Input File**: Do NOT call `read_file`, visual inspection tools, or shell extraction commands (`pdftotext`, `strings`, `cat`, `head`, `base64`, or ad-hoc `python` scripts) on `<INPUT_FILE_PATH>`. Reading an unredacted PDF/image injects raw PII directly into the LLM context.
2. **NEVER Read Preview Files (`*.preview.pdf` / `*.preview.png`)**: Preview files still contain full unredacted PII beneath translucent yellow highlights and are strictly for local human inspection. Use `--open-preview` during `scan` so the user can view the preview locally without the agent reading it.
3. **Strict Agent Read Whitelist**: You may ONLY read:
   - `zeroleak ... --json` stdout (masked summaries only)
   - `<name>.manifest.json` (contains only `masked_text`, bounding boxes, and `text_sha256`)
   - `<name>.redacted.*` ONLY AFTER `apply --json` (or `redact --json`) returns `verification.passed == true` and `verification.leaked_terms == 0`.
4. **Default to Two-Stage Workflow**: Unless the user explicitly asks for "one-step / direct redaction", always run `scan` first, show the masked summary and preview file path to the user, and wait for confirmation before running `apply`.
5. **Minimize PII Exposure**: Always pass `--json` to the CLI. When reporting detected entities to the user, display only the `masked_text` returned by the tool; do not print full ID numbers or phone numbers in chat.
6. **Preserve Originals**: Never overwrite the original input file. Always write outputs to a sibling file with `.redacted` suffix or a user-specified directory.

## Execution Protocol

### Step 1: Environment Check (if first run in session)
Run:
```bash
bash scripts/run.sh doctor --json
```
If the command fails or reports missing models, instruct the user to run `./scripts/install.sh` in the `zeroleak` repository root.

### Step 2: Choose Scenario & Scan / Preview (Stage 1)
By default (when `--scenario` is omitted), ZeroLeak runs in **`auto`** mode: it samples document text in a single pass and activates matching scenario plugins automatically (falling back to `base` if no domain keywords match). You can also inspect available plugins first or override with `--scenario <name1,name2>`:
```bash
bash scripts/run.sh scenarios list --json
```
Run `scan` (pass `--open-preview` when running locally so the preview opens in the user's viewer directly):
```bash
bash scripts/run.sh scan "<INPUT_FILE_PATH>" --open-preview --json
# Or override auto-detection with an explicit scenario:
bash scripts/run.sh scan "<INPUT_FILE_PATH>" --scenario contract --open-preview --json
```
Parse the JSON output and present a concise summary to the user containing:
- **Auto-detected / active scenarios**: report `scenarios`, `scenario_mode`, and `auto_detected_scenarios` (which scenario(s) were detected and which keywords matched, or if it fell back to `base`), and let the user know they can ask to rerun with a specific `-s <scenario>` (e.g. `medical`, `insurance`, `contract`, `finance`, `resume`) if the auto-detection does not fit.
- Total detected items and grouped counts by `entity_type` (e.g., `CN_ID_CARD`, `PERSON`, `CN_PHONE`, `CN_CONTRACT_NO`, `CN_USCC`).
- Items automatically skipped (`enabled: false`, such as physician names).
- Exact paths to `<preview_path>` and `<manifest_path>`.

Ask the user to inspect the preview file locally and confirm whether to proceed or toggle specific item IDs in the manifest. Do NOT read `<preview_path>` yourself.

### Step 3: Apply True Redaction (Stage 2)
Once the user confirms (and after updating `enabled` flags in `<manifest_path>` if requested), run:
```bash
bash scripts/run.sh apply "<INPUT_FILE_PATH>" -m "<MANIFEST_JSON_PATH>" --json
```
Report the output path (`<output_path>`) and verify the tool reports `verification.passed == true` and `verification.leaked_terms == 0`.

## Reference
For supported entity types and false-positive exclusion rules, read `references/entities.md` only when the user asks to customize detection rules.

If a host `PreToolUse` privacy hook denies reading an unredacted or `*.preview.*` file, treat it as an intentional guardrail—never attempt to bypass it, and proceed strictly via `scripts/run.sh`. If the user asks how to enforce hard isolation against raw file reads, point them to `scripts/guard_pretooluse.py` (hook guard) or `scripts/macos_quick_redact.sh` (local zero-LLM-touch preprocessing) as documented in `README.md`.
