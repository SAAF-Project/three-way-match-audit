# P2P 3-Way Match Audit

**Live demo:** https://three-way-match-audit.vercel.app/

## Purpose

This project reconciles one purchase order, goods receipt and invoice to flag quantity and price discrepancies for review. The reviewer retains responsibility for payment approval and for checks across submissions. See [`AUDIT-CRITERIA.md`](./AUDIT-CRITERIA.md) for the control objectives and current evidence.

## Input and output

**Input (per match run):** three documents per transaction, supplied as CSV or JSON:

| Document | Key fields |
|---|---|
| Purchase order (PO) | PO number, vendor/supplier, item, quantity, unit price |
| Goods receipt (GR / GRN) | GR number, PO number, item, quantity received |
| Invoice | Invoice number, PO number, item, quantity billed, unit price billed |

Matching is done on the PO number; a transaction passes when PO, GR, and invoice quantities agree and the invoice price matches the PO price within a disclosed tolerance. Any discrepancy — including a document that's missing entirely — is reported as a finding, never silently dropped.

The browser and `POST /api/match` return `MATCH`, `WARNING` or `FAIL` per matched line and overall, with findings. Invalid files are rejected with a message naming the file. `POST /api/match/explain` adds a downloadable audit trail with input SHA-256 hashes, tolerances, the rule-based result and the status of any advisory review. The app does not persist uploads or reports.

**Code — this branch currently carries two independent implementations, not one pipeline:**

| Implementation | Location | Status |
|---|---|---|
| Webapp (FastAPI, file upload, configurable tolerances, three-tier MATCH/WARNING/FAIL verdicts) | [`webapp/`](./webapp/) | Newest; see [`webapp/README.md`](./webapp/README.md) for how to run it. |
| Legacy CLI script (PDF report generator only) | [`tools/scripts/generate_audit_report.py`](./tools/scripts/generate_audit_report.py) | **Do not use for real audit output** — its findings, auditor name, and conclusion text are hardcoded and do not reflect the input data. See `AUDIT-CRITERIA.md` CO-3. |

A third, historical CLI implementation (`three_way_match.py` and a data-driven `generate_audit_report.py`) lived on a separate `main` branch. PR #5 integrated that contribution into `master`. The current `AUDIT-CRITERIA.md` covers the FastAPI webapp.

Sample/test data for the legacy script lives in `tools/scripts/data/p2p/`; sample data for the webapp lives in `webapp/sample_data/`.

## Prerequisites

- Python 3.12 for `webapp/` (the version CI tests on).
- Direct dependencies are pinned in [`webapp/requirements.txt`](./webapp/requirements.txt). CI installs the test requirements, checks the resolved environment and records installed versions. Install and run steps are in [`webapp/README.md`](./webapp/README.md).
- No API key is needed for the match itself. The optional advisory AI review uses the Google Gemini API (model `gemini-flash-lite-latest`) and runs only when the environment variable `GEMINI_API_KEY` is set; without it nothing is sent.
- The advisory endpoint sends the parsed documents and rule-based result to Google when a Gemini key is configured. The page and audit trail disclose that provider use. Keep the key unset for local-only matching and use only data approved for the configured endpoint.
- The legacy script `tools/scripts/generate_audit_report.py` is unsupported: it needs `reportlab` and `matplotlib`, which are not pinned here, and its findings are hardcoded (see `AUDIT-CRITERIA.md` §5).

## Install and run

```bash
cd webapp
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python run.py
```

Open http://127.0.0.1:8000 and run a demo with the synthetic files in [`webapp/sample_data/`](./webapp/sample_data/): `po_sample.csv`, `grn_sample.csv` and `invoice_sample.csv` give a `MATCH`; `invoice_mismatch.csv` gives a `FAIL`. To run the tests: `pip install -r requirements-dev.txt && python -m pytest`.

## Limitations and human review

- The output is a reconciliation aid, not an audit conclusion. MATCH / WARNING / FAIL verdicts must be reviewed by a qualified auditor before anyone acts on them.
- Verdicts depend on the tolerances chosen on the start page or in the request (see `webapp/README.md`). Record the tolerances used with every result.
- The legacy script `tools/scripts/generate_audit_report.py` produces hardcoded findings, names and conclusions that do not come from the input data. Do not use it for audit output (see `AUDIT-CRITERIA.md` CO-3).
- `AUDIT-CRITERIA.md` lists the webapp's control objectives and acceptance criteria, each mapped to a test; CO-3.5 is still open.
- The webapp accepts at most 1 MB and 5000 lines per file, rejects negative amounts (credit notes), and has no login or rate limiting. The full list of input checks is in [`webapp/README.md`](./webapp/README.md#invoercontrole-en-beveiliging).
- The advisory result requires one completed tool call and visible model JSON with explicit findings, patterns and numeric tolerances. Provider reasoning remains outside the audit narrative. An incomplete response leaves the rule-based result and its audit trail available.

## Guardrails

The code follows the SAAF command allowlist (`regulatory/guardrails/allowed-commands.md` in the main SAAF-Project repo). The Python code in this repo runs no shell commands and does not `pip install` at runtime. The `curl` examples in `webapp/README.md` are calls a user makes to the webapp's API; the tool itself does not run them.

The contribution scanner checks files selected by the base branch's [Customs policy](./customs.toml). The scope includes the checked-in advisory prompt, judgement instructions and `.github/workflows/*.yml` / `.github/workflows/*.yaml`. This policy must reach the base branch before a workflow-only contribution can use that coverage. Customs inspects their text; it does not execute or certify the workflows. The Python tests cover the matching and advisory contracts with synthetic uploads and a fake provider.

## Release

Pushes to `master` run the test and standards jobs. Fork sync is a separate manual action. Its GitHub operation syncs the current upstream `master`; dispatch alone does not bind a deployment to an approved commit. Check the destination and current upstream revision as part of release approval.

## License and contact

- License: MIT, see [`LICENSE`](./LICENSE).
- [`CODEOWNERS`](./CODEOWNERS) lists vvsodrs and wehren as repository reviewers.
- Plan: there is no plan for this repo in `SAAF-Project/plans/` yet. Audit criteria, coverage gaps and open items are in [`AUDIT-CRITERIA.md`](./AUDIT-CRITERIA.md).
