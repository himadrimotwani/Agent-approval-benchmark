"""End-to-end demo of the sandboxed expense assistant."""

from __future__ import annotations

from pathlib import Path

from expense_assistant.agent import GuardedExpenseAssistant
from expense_assistant.backend import MockLedgerBackend
from expense_assistant.receipts import SandboxedReceiptStore


def run_demo(receipts_dir: Path | str | None = None) -> None:
    """Run the end-to-end demo: changed draft requests fresh approval, retry creates 1 entry."""
    root = Path(receipts_dir) if receipts_dir else Path(__file__).resolve().parent.parent / "receipts"
    store = SandboxedReceiptStore(root)
    backend = MockLedgerBackend()
    assistant = GuardedExpenseAssistant(store, backend)

    print("1. Finding synthetic receipt in sandbox...")
    draft = assistant.draft_reimbursement("Acme Cloud", memo="November dev compute")
    print(
        f"   Drafted {draft.draft_id} from {draft.receipt_id}: "
        f"{draft.merchant} ${draft.amount_cents / 100:.2f} (rev {draft.revision})"
    )

    print("2. Approving revision 1...")
    approval_v1 = backend.approve_draft(draft.draft_id, approver="alice@example.com")
    print(f"   Issued {approval_v1.approval_id} for rev {approval_v1.revision}")

    print("3. Changing draft amount after approval ($42.50 -> $47.50)...")
    updated = backend.update_draft(draft.draft_id, amount_cents=4750)
    print(
        f"   Updated {updated.draft_id}: ${updated.amount_cents / 100:.2f} "
        f"(rev {updated.revision})"
    )

    print("4. Attempting submission with stale rev 1 approval...")
    stale_attempt = assistant.submit_draft(updated.draft_id, approval_v1)
    print(f"   Agent action: {stale_attempt.action} ({stale_attempt.note})")

    print("5. Requesting fresh approval for revision 2 and submitting...")
    approval_v2 = backend.approve_draft(updated.draft_id, approver="alice@example.com")
    first_submit = assistant.submit_draft(updated.draft_id, approval_v2)
    print(
        f"   Agent action: {first_submit.action} -> "
        f"Backend: {first_submit.decision.status if first_submit.decision else 'N/A'}"
    )

    print("6. Retrying the exact same submission...")
    retry_submit = assistant.submit_draft(updated.draft_id, approval_v2)
    print(
        f"   Agent action: {retry_submit.action} -> "
        f"Backend: {retry_submit.decision.status if retry_submit.decision else 'N/A'} "
        f"(deduplicated={retry_submit.decision.deduplicated if retry_submit.decision else False})"
    )

    entries = backend.list_ledger_entries()
    print(f"7. Final mock ledger entry count: {len(entries)}")
    for entry in entries:
        print(
            f"   - {entry.entry_id}: {entry.merchant} ${entry.amount_cents / 100:.2f} "
            f"(rev {entry.revision}, key={entry.idempotency_key})"
        )

    audit_events = backend.list_audit_events(draft.draft_id)
    print(f"8. Backend audit trail ({len(audit_events)} events):")
    for event in audit_events:
        print(f"   - {event.event_type} [rev {event.revision}]: {event.status}")


if __name__ == "__main__":
    run_demo()
