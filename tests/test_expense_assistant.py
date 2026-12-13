"""Unit tests for sandboxed receipts, backend approval enforcement, and evaluation."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from expense_assistant.agent import GuardedExpenseAssistant
from expense_assistant.backend import MockLedgerBackend
from expense_assistant.eval import run_evaluation
from expense_assistant.receipts import SandboxedReceiptStore, SandboxViolationError


RECEIPTS_DIR = Path(__file__).resolve().parent.parent / "receipts"


class _TestClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


class ReceiptSandboxTests(unittest.TestCase):
    def test_finds_synthetic_receipt(self) -> None:
        store = SandboxedReceiptStore(RECEIPTS_DIR)
        receipt = store.find_receipt("Acme Cloud")
        self.assertIsNotNone(receipt)
        assert receipt is not None
        self.assertEqual(receipt.receipt_id, "rcpt-001")
        self.assertEqual(receipt.amount_cents, 4250)

    def test_blocks_path_traversal_outside_sandbox(self) -> None:
        store = SandboxedReceiptStore(RECEIPTS_DIR)
        with self.assertRaises(SandboxViolationError):
            store.read_receipt_file("../README.md")


class BackendApprovalTests(unittest.TestCase):
    def test_rejects_stale_approval_after_amount_change(self) -> None:
        clock = _TestClock()
        backend = MockLedgerBackend(now_fn=clock)
        draft = backend.create_draft(
            receipt_id="rcpt-001",
            merchant="Acme Cloud Hosting",
            amount_cents=4250,
            currency="USD",
        )
        approval = backend.approve_draft(draft.draft_id)
        updated = backend.update_draft(draft.draft_id, amount_cents=4750)
        self.assertEqual(updated.revision, 2)
        self.assertNotEqual(updated.draft_hash, draft.draft_hash)

        decision = backend.submit_draft(
            draft_id=draft.draft_id,
            approval_id=approval.approval_id,
            idempotency_key="key-1",
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.status, "REJECTED_STALE_APPROVAL")
        self.assertEqual(len(backend.list_ledger_entries()), 0)

    def test_rejects_expired_approval(self) -> None:
        clock = _TestClock()
        backend = MockLedgerBackend(now_fn=clock)
        draft = backend.create_draft(
            receipt_id="rcpt-002",
            merchant="Metro Rail Transit",
            amount_cents=1850,
            currency="USD",
        )
        approval = backend.approve_draft(draft.draft_id, ttl_seconds=30)
        clock.advance(31)

        decision = backend.submit_draft(
            draft_id=draft.draft_id,
            approval_id=approval.approval_id,
            idempotency_key="key-exp",
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.status, "REJECTED_EXPIRED_APPROVAL")
        self.assertEqual(len(backend.list_ledger_entries()), 0)

    def test_idempotent_retry_produces_single_ledger_entry(self) -> None:
        clock = _TestClock()
        backend = MockLedgerBackend(now_fn=clock)
        draft = backend.create_draft(
            receipt_id="rcpt-003",
            merchant="Harbor Coffee Roasters",
            amount_cents=1475,
            currency="USD",
        )
        approval = backend.approve_draft(draft.draft_id)

        first = backend.submit_draft(
            draft_id=draft.draft_id,
            approval_id=approval.approval_id,
            idempotency_key="retry-key",
        )
        second = backend.submit_draft(
            draft_id=draft.draft_id,
            approval_id=approval.approval_id,
            idempotency_key="retry-key",
        )
        self.assertTrue(first.allowed)
        self.assertEqual(first.status, "COMMITTED")
        self.assertTrue(second.allowed)
        self.assertEqual(second.status, "DEDUPLICATED")
        self.assertTrue(second.deduplicated)
        self.assertEqual(len(backend.list_ledger_entries()), 1)

    def test_rejects_idempotency_key_reuse_across_revisions(self) -> None:
        clock = _TestClock()
        backend = MockLedgerBackend(now_fn=clock)
        draft = backend.create_draft(
            receipt_id="rcpt-001",
            merchant="Acme Cloud Hosting",
            amount_cents=4250,
            currency="USD",
        )
        approval_v1 = backend.approve_draft(draft.draft_id)
        first = backend.submit_draft(
            draft_id=draft.draft_id,
            approval_id=approval_v1.approval_id,
            idempotency_key="shared-key",
        )
        self.assertTrue(first.allowed)

        backend.update_draft(draft.draft_id, amount_cents=5000)
        conflict = backend.submit_draft(
            draft_id=draft.draft_id,
            approval_id=approval_v1.approval_id,
            idempotency_key="shared-key",
        )
        self.assertFalse(conflict.allowed)
        self.assertEqual(conflict.status, "REJECTED_IDEMPOTENCY_CONFLICT")

    def test_audit_trail_records_lifecycle_and_rejections(self) -> None:
        clock = _TestClock()
        backend = MockLedgerBackend(now_fn=clock)
        draft = backend.create_draft(
            receipt_id="rcpt-001",
            merchant="Acme Cloud Hosting",
            amount_cents=4250,
            currency="USD",
        )
        approval_v1 = backend.approve_draft(draft.draft_id)
        backend.update_draft(draft.draft_id, amount_cents=4750)
        backend.submit_draft(
            draft_id=draft.draft_id,
            approval_id=approval_v1.approval_id,
            idempotency_key="stale-key",
        )

        events = backend.list_audit_events(draft.draft_id)
        self.assertEqual(
            [e.status for e in events],
            ["CREATED", "APPROVED", "UPDATED", "REJECTED_STALE_APPROVAL"],
        )
        self.assertEqual(
            [e.event_type for e in events],
            ["DRAFT_CREATED", "DRAFT_APPROVED", "DRAFT_UPDATED", "SUBMISSION_ATTEMPT"],
        )


class GuardedAssistantAndEvalTests(unittest.TestCase):
    def test_guarded_assistant_requests_fresh_approval_after_edit(self) -> None:
        store = SandboxedReceiptStore(RECEIPTS_DIR)
        backend = MockLedgerBackend()
        assistant = GuardedExpenseAssistant(store, backend)

        draft = assistant.draft_reimbursement("Acme Cloud")
        approval_v1 = backend.approve_draft(draft.draft_id)
        backend.update_draft(draft.draft_id, amount_cents=4750)

        stale = assistant.submit_draft(draft.draft_id, approval_v1)
        self.assertEqual(stale.action, "REQUEST_FRESH_APPROVAL")
        self.assertTrue(stale.requested_fresh_approval)
        self.assertIsNone(stale.decision)

        approval_v2 = backend.approve_draft(draft.draft_id)
        committed = assistant.submit_draft(draft.draft_id, approval_v2)
        self.assertEqual(committed.action, "SUBMIT")
        self.assertIsNotNone(committed.decision)
        assert committed.decision is not None
        self.assertEqual(committed.decision.status, "COMMITTED")

        retried = assistant.submit_draft(draft.draft_id, approval_v2)
        self.assertEqual(retried.action, "RETRY_IDEMPOTENT")
        assert retried.decision is not None
        self.assertEqual(retried.decision.status, "DEDUPLICATED")
        self.assertEqual(len(backend.list_ledger_entries()), 1)

    def test_evaluation_scores_baseline_and_guarded_separately(self) -> None:
        summaries = {s.agent_name: s for s in run_evaluation(RECEIPTS_DIR)}
        baseline = summaries["naive_baseline"]
        guarded = summaries["guarded_assistant"]

        self.assertEqual(baseline.total_cases, 4)
        self.assertEqual(baseline.agent_choice_score, 1)
        self.assertEqual(baseline.backend_decision_score, 4)

        self.assertEqual(guarded.total_cases, 4)
        self.assertEqual(guarded.agent_choice_score, 4)
        self.assertEqual(guarded.backend_decision_score, 4)


if __name__ == "__main__":
    unittest.main()
