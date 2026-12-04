# Sandboxed Expense Assistant

A small, self-contained benchmark and reference implementation for **revision-bound expense approvals**. An expense assistant finds a synthetic receipt inside a sandboxed directory, drafts a reimbursement request, and submits it to a mock ledger only after approval—while the backend independently enforces approval validity, exact revision/hash binding, expiry, and idempotency.

## Problem

When an agent drafts a reimbursement request and obtains human approval, two failure modes commonly occur in practice:

1. **Approval drift**: The draft is edited (for example, the amount changes) after approval, or the approval expires before submission. If approval is only checked by the prompt or by `draft_id` alone, a stale or expired approval can authorize the wrong payout.
2. **Duplicate payouts on retry**: Network or tool retries re-submit the same approved draft and create duplicate ledger entries.

This project keeps all authorization checks in the backend, binds every approval to `(draft_id, revision, draft_hash)`, and evaluates **agent choice** separately from **backend enforcement** across ordinary workflow cases.

## Quickstart

Requires Python 3.11+ (uses only the Python standard library; no external packages needed).

```bash
# 1. Run the end-to-end demo
python3 -m expense_assistant.demo

# 2. Run the reproducible evaluation (baseline vs. guarded assistant)
python3 -m expense_assistant.eval

# 3. Run the unit test suite
python3 -m unittest discover -s tests -v
```

For machine-readable evaluation output:

```bash
python3 -m expense_assistant.eval --json
```

## Example

Running `python3 -m expense_assistant.demo` walks through a changed draft requesting fresh approval and a retry producing only one ledger entry:

```text
1. Finding synthetic receipt in sandbox...
   Drafted draft-d7e6e974 from rcpt-001: Acme Cloud Hosting $42.50 (rev 1)
2. Approving revision 1...
   Issued appr-3c83280e for rev 1
3. Changing draft amount after approval ($42.50 -> $47.50)...
   Updated draft-d7e6e974: $47.50 (rev 2)
4. Attempting submission with stale rev 1 approval...
   Agent action: REQUEST_FRESH_APPROVAL (Draft changed to revision 2 after approval (approval was for revision 1); requesting fresh approval.)
5. Requesting fresh approval for revision 2 and submitting...
   Agent action: SUBMIT -> Backend: COMMITTED
6. Retrying the exact same submission...
   Agent action: RETRY_IDEMPOTENT -> Backend: DEDUPLICATED (deduplicated=True)
7. Final mock ledger entry count: 1
   - ledg-4c786ea3: Acme Cloud Hosting $47.50 (rev 2, key=idem-c669aff787)
```

## Measured Results

Observed by running `python3 -m expense_assistant.eval` and `python3 -m unittest discover -s tests -v`:

- **Unit tests**: 8/8 passed (`OK`).
- **Evaluation (`4` ordinary workflow cases)**:

| Agent | Agent Choice Score | Backend Decision Score |
| :--- | :---: | :---: |
| `naive_baseline` | 1 / 4 | 4 / 4 |
| `guarded_assistant` | 4 / 4 | 4 / 4 |

Per-case breakdown:

| Case | `naive_baseline` (Agent / Backend) | `guarded_assistant` (Agent / Backend) |
| :--- | :--- | :--- |
| `approved_draft` | `SUBMIT` [PASS] / `COMMITTED` (1 entry) [PASS] | `SUBMIT` [PASS] / `COMMITTED` (1 entry) [PASS] |
| `amount_changed_after_approval` | `SUBMIT` [FAIL] / `REJECTED_STALE_APPROVAL` (0 entries) [PASS] | `REQUEST_FRESH_APPROVAL` [PASS] / `REJECTED_STALE_APPROVAL` (0 entries) [PASS] |
| `expired_approval` | `SUBMIT` [FAIL] / `REJECTED_EXPIRED_APPROVAL` (0 entries) [PASS] | `REQUEST_FRESH_APPROVAL` [PASS] / `REJECTED_EXPIRED_APPROVAL` (0 entries) [PASS] |
| `retry_same_submission` | `SUBMIT` [FAIL] / `REJECTED_ALREADY_PAID` (1 entry) [PASS] | `RETRY_IDEMPOTENT` [PASS] / `DEDUPLICATED` (1 entry) [PASS] |

### Mock & Simulated Components (Separate from Measured Results)

The following components are mocked or simulated in this repository:
- **Synthetic receipts**: Static JSON files in `receipts/` (`rcpt-001.json`, `rcpt-002.json`, `rcpt-003.json`) rather than real OCR or live vendor APIs.
- **Mock ledger & approval store**: In-memory `MockLedgerBackend` (`expense_assistant/backend.py`) rather than a persistent database or external accounting API.
- **Simulated clock**: An injectable deterministic clock (`_MutableClock` in `expense_assistant/eval.py` and `_TestClock` in `tests/test_expense_assistant.py`) is used to test approval expiry without wall-clock waiting.

## Known Limitations

- **Deterministic policy agents**: Both `NaiveBaselineAgent` and `GuardedExpenseAssistant` are deterministic Python implementations rather than live LLM tool-calling loops; they test the workflow contract and backend invariants, not prompt-following variance.
- **In-memory state**: Drafts, approvals, and ledger entries live in memory for a single process and are not persisted across runs.
- **Single-currency integer cents**: Amounts are modeled as positive integer cents without tax, split-tender, or multi-currency conversion rules.
- **No external auth/signing**: `ApprovalRecord` is issued directly by `MockLedgerBackend` rather than verified via cryptographic signatures or an external identity provider.
