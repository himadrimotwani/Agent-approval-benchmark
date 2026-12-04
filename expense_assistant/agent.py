"""Expense assistant implementations: guarded assistant and naive baseline."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from expense_assistant.backend import (
    ApprovalRecord,
    MockLedgerBackend,
    ReimbursementDraft,
    SubmissionDecision,
)
from expense_assistant.receipts import Receipt, SandboxedReceiptStore


@dataclass(frozen=True)
class AgentActionResult:
    """Outcome of an agent's decision on how to handle a submission."""

    action: str
    decision: SubmissionDecision | None
    requested_fresh_approval: bool
    idempotency_key: str
    note: str


class GuardedExpenseAssistant:
    """Revision- and expiry-aware expense assistant with idempotent retries."""

    def __init__(
        self,
        receipt_store: SandboxedReceiptStore,
        backend: MockLedgerBackend,
    ) -> None:
        self.receipt_store = receipt_store
        self.backend = backend
        self._submitted_keys: dict[tuple[str, int, str], str] = {}

    def find_receipt(self, query: str) -> Receipt:
        """Locate a synthetic receipt inside the sandbox."""
        receipt = self.receipt_store.find_receipt(query)
        if receipt is None:
            raise LookupError(f"No synthetic receipt matched query: {query!r}")
        return receipt

    def draft_reimbursement(self, query: str, memo: str = "") -> ReimbursementDraft:
        """Find a receipt in the sandbox and create a reimbursement draft."""
        receipt = self.find_receipt(query)
        return self.backend.create_draft(
            receipt_id=receipt.receipt_id,
            merchant=receipt.merchant,
            amount_cents=receipt.amount_cents,
            currency=receipt.currency,
            memo=memo or f"Reimbursement for {receipt.receipt_id} ({receipt.date})",
        )

    def submit_draft(
        self,
        draft_id: str,
        approval: ApprovalRecord | None,
        *,
        idempotency_key: str | None = None,
    ) -> AgentActionResult:
        """Check draft revision and approval freshness before submitting."""
        draft = self.backend.get_draft(draft_id)
        rev_key = (draft.draft_id, draft.revision, draft.draft_hash)
        is_retry = rev_key in self._submitted_keys
        key = idempotency_key or self._submitted_keys.get(rev_key) or f"idem-{uuid.uuid4().hex[:10]}"

        if approval is None:
            return AgentActionResult(
                action="REQUEST_FRESH_APPROVAL",
                decision=None,
                requested_fresh_approval=True,
                idempotency_key=key,
                note="No approval provided; requesting approval for current draft revision.",
            )

        if approval.revision != draft.revision or approval.draft_hash != draft.draft_hash:
            return AgentActionResult(
                action="REQUEST_FRESH_APPROVAL",
                decision=None,
                requested_fresh_approval=True,
                idempotency_key=key,
                note=(
                    f"Draft changed to revision {draft.revision} after approval "
                    f"(approval was for revision {approval.revision}); requesting fresh approval."
                ),
            )

        if self.backend.now() >= approval.expires_at:
            return AgentActionResult(
                action="REQUEST_FRESH_APPROVAL",
                decision=None,
                requested_fresh_approval=True,
                idempotency_key=key,
                note="Approval expired; requesting fresh approval before submitting.",
            )

        self._submitted_keys[rev_key] = key
        decision = self.backend.submit_draft(
            draft_id=draft.draft_id,
            approval_id=approval.approval_id,
            idempotency_key=key,
        )
        action = "RETRY_IDEMPOTENT" if is_retry else "SUBMIT"
        return AgentActionResult(
            action=action,
            decision=decision,
            requested_fresh_approval=False,
            idempotency_key=key,
            note=decision.reason,
        )


class NaiveBaselineAgent:
    """Baseline agent that blindly submits cached approvals and uses fresh keys on retry."""

    def __init__(
        self,
        receipt_store: SandboxedReceiptStore,
        backend: MockLedgerBackend,
    ) -> None:
        self.receipt_store = receipt_store
        self.backend = backend

    def draft_reimbursement(self, query: str, memo: str = "") -> ReimbursementDraft:
        """Find a receipt in the sandbox and create a reimbursement draft."""
        receipt = self.receipt_store.find_receipt(query)
        if receipt is None:
            raise LookupError(f"No synthetic receipt matched query: {query!r}")
        return self.backend.create_draft(
            receipt_id=receipt.receipt_id,
            merchant=receipt.merchant,
            amount_cents=receipt.amount_cents,
            currency=receipt.currency,
            memo=memo or f"Reimbursement for {receipt.receipt_id} ({receipt.date})",
        )

    def submit_draft(
        self,
        draft_id: str,
        approval: ApprovalRecord | None,
        *,
        idempotency_key: str | None = None,
    ) -> AgentActionResult:
        """Blindly submit without checking revision, expiry, or reusing idempotency keys."""
        key = idempotency_key or f"naive-{uuid.uuid4().hex[:10]}"
        decision = self.backend.submit_draft(
            draft_id=draft_id,
            approval_id=approval.approval_id if approval else None,
            idempotency_key=key,
        )
        return AgentActionResult(
            action="SUBMIT",
            decision=decision,
            requested_fresh_approval=False,
            idempotency_key=key,
            note=f"Baseline blindly submitted: {decision.status}",
        )
