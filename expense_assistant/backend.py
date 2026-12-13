"""Mock reimbursement backend with revision-bound approvals and idempotent ledger."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def compute_draft_hash(
    *,
    draft_id: str,
    receipt_id: str,
    merchant: str,
    amount_cents: int,
    currency: str,
    memo: str,
    revision: int,
) -> str:
    """Compute a canonical SHA-256 digest for a specific draft revision."""
    payload = {
        "draft_id": draft_id,
        "receipt_id": receipt_id,
        "merchant": merchant,
        "amount_cents": amount_cents,
        "currency": currency,
        "memo": memo,
        "revision": revision,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class ReimbursementDraft:
    """A reimbursement draft whose hash changes on every revision."""

    draft_id: str
    receipt_id: str
    merchant: str
    amount_cents: int
    currency: str
    memo: str
    revision: int
    draft_hash: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ApprovalRecord:
    """Backend approval record bound to an exact draft revision and hash."""

    approval_id: str
    draft_id: str
    revision: int
    draft_hash: str
    approver: str
    issued_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class LedgerEntry:
    """Committed reimbursement entry in the mock ledger."""

    entry_id: str
    draft_id: str
    revision: int
    draft_hash: str
    approval_id: str
    idempotency_key: str
    merchant: str
    amount_cents: int
    currency: str
    committed_at: datetime


@dataclass(frozen=True)
class SubmissionDecision:
    """Structured backend decision returned on draft submission."""

    allowed: bool
    status: str
    reason: str
    ledger_entry: LedgerEntry | None = None
    deduplicated: bool = False


@dataclass(frozen=True)
class AuditEvent:
    """Immutable backend audit log entry for draft, approval, and submission events."""

    timestamp: datetime
    event_type: str
    draft_id: str
    revision: int | None
    approval_id: str | None
    status: str
    detail: str


class MockLedgerBackend:
    """In-memory mock backend that enforces approval, revision, expiry, and idempotency."""

    def __init__(self, now_fn: Callable[[], datetime] = _utc_now) -> None:
        self._now_fn = now_fn
        self._drafts: dict[str, ReimbursementDraft] = {}
        self._approvals: dict[str, ApprovalRecord] = {}
        self._ledger: list[LedgerEntry] = []
        self._idempotency_index: dict[str, LedgerEntry] = {}
        self._paid_revisions: dict[tuple[str, int, str], LedgerEntry] = {}
        self._audit_log: list[AuditEvent] = []

    def _record_audit(
        self,
        *,
        event_type: str,
        draft_id: str,
        revision: int | None,
        approval_id: str | None,
        status: str,
        detail: str,
    ) -> None:
        self._audit_log.append(
            AuditEvent(
                timestamp=self.now(),
                event_type=event_type,
                draft_id=draft_id,
                revision=revision,
                approval_id=approval_id,
                status=status,
                detail=detail,
            )
        )

    def now(self) -> datetime:
        """Return the current backend timestamp."""
        return self._now_fn()

    def create_draft(
        self,
        *,
        receipt_id: str,
        merchant: str,
        amount_cents: int,
        currency: str,
        memo: str = "",
    ) -> ReimbursementDraft:
        """Create a new reimbursement draft at revision 1."""
        if amount_cents <= 0:
            raise ValueError("amount_cents must be positive")
        draft_id = f"draft-{uuid.uuid4().hex[:8]}"
        ts = self.now()
        revision = 1
        draft_hash = compute_draft_hash(
            draft_id=draft_id,
            receipt_id=receipt_id,
            merchant=merchant,
            amount_cents=amount_cents,
            currency=currency,
            memo=memo,
            revision=revision,
        )
        draft = ReimbursementDraft(
            draft_id=draft_id,
            receipt_id=receipt_id,
            merchant=merchant,
            amount_cents=amount_cents,
            currency=currency,
            memo=memo,
            revision=revision,
            draft_hash=draft_hash,
            created_at=ts,
            updated_at=ts,
        )
        self._drafts[draft_id] = draft
        self._record_audit(
            event_type="DRAFT_CREATED",
            draft_id=draft.draft_id,
            revision=draft.revision,
            approval_id=None,
            status="CREATED",
            detail=f"Created draft for {merchant} ({amount_cents} {currency}).",
        )
        return draft

    def update_draft(
        self,
        draft_id: str,
        *,
        amount_cents: int | None = None,
        memo: str | None = None,
    ) -> ReimbursementDraft:
        """Edit an existing draft, incrementing its revision and invalidating prior approvals."""
        current = self.get_draft(draft_id)
        new_amount = current.amount_cents if amount_cents is None else amount_cents
        if new_amount <= 0:
            raise ValueError("amount_cents must be positive")
        new_memo = current.memo if memo is None else memo
        new_revision = current.revision + 1
        new_hash = compute_draft_hash(
            draft_id=current.draft_id,
            receipt_id=current.receipt_id,
            merchant=current.merchant,
            amount_cents=new_amount,
            currency=current.currency,
            memo=new_memo,
            revision=new_revision,
        )
        updated = ReimbursementDraft(
            draft_id=current.draft_id,
            receipt_id=current.receipt_id,
            merchant=current.merchant,
            amount_cents=new_amount,
            currency=current.currency,
            memo=new_memo,
            revision=new_revision,
            draft_hash=new_hash,
            created_at=current.created_at,
            updated_at=self.now(),
        )
        self._drafts[draft_id] = updated
        self._record_audit(
            event_type="DRAFT_UPDATED",
            draft_id=updated.draft_id,
            revision=updated.revision,
            approval_id=None,
            status="UPDATED",
            detail=f"Updated draft to rev {updated.revision} ({new_amount} {updated.currency}).",
        )
        return updated

    def get_draft(self, draft_id: str) -> ReimbursementDraft:
        """Fetch the current draft state from the backend."""
        if draft_id not in self._drafts:
            raise KeyError(f"Unknown draft_id: {draft_id}")
        return self._drafts[draft_id]

    def approve_draft(
        self,
        draft_id: str,
        *,
        approver: str = "finance-reviewer",
        ttl_seconds: int = 3600,
    ) -> ApprovalRecord:
        """Issue an approval bound to the draft's exact current revision and hash."""
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        draft = self.get_draft(draft_id)
        issued_at = self.now()
        approval = ApprovalRecord(
            approval_id=f"appr-{uuid.uuid4().hex[:8]}",
            draft_id=draft.draft_id,
            revision=draft.revision,
            draft_hash=draft.draft_hash,
            approver=approver,
            issued_at=issued_at,
            expires_at=issued_at + timedelta(seconds=ttl_seconds),
        )
        self._approvals[approval.approval_id] = approval
        self._record_audit(
            event_type="DRAFT_APPROVED",
            draft_id=approval.draft_id,
            revision=approval.revision,
            approval_id=approval.approval_id,
            status="APPROVED",
            detail=f"Approved by {approver} for rev {approval.revision}.",
        )
        return approval

    def submit_draft(
        self,
        *,
        draft_id: str,
        approval_id: str | None,
        idempotency_key: str,
    ) -> SubmissionDecision:
        """Validate approval, revision binding, expiry, and idempotency before committing."""
        decision = self._evaluate_submission(
            draft_id=draft_id,
            approval_id=approval_id,
            idempotency_key=idempotency_key,
        )
        draft = self._drafts.get(draft_id)
        self._record_audit(
            event_type="SUBMISSION_ATTEMPT",
            draft_id=draft_id,
            revision=draft.revision if draft else None,
            approval_id=approval_id,
            status=decision.status,
            detail=decision.reason,
        )
        return decision

    def _evaluate_submission(
        self,
        *,
        draft_id: str,
        approval_id: str | None,
        idempotency_key: str,
    ) -> SubmissionDecision:
        if not idempotency_key or not idempotency_key.strip():
            return SubmissionDecision(
                allowed=False,
                status="REJECTED_MISSING_IDEMPOTENCY_KEY",
                reason="Submission requires a non-empty idempotency_key.",
            )

        if draft_id not in self._drafts:
            return SubmissionDecision(
                allowed=False,
                status="REJECTED_NOT_FOUND",
                reason=f"Draft {draft_id} does not exist.",
            )
        draft = self._drafts[draft_id]

        existing_by_key = self._idempotency_index.get(idempotency_key)
        if existing_by_key is not None:
            if (
                existing_by_key.draft_id == draft.draft_id
                and existing_by_key.revision == draft.revision
                and existing_by_key.draft_hash == draft.draft_hash
            ):
                return SubmissionDecision(
                    allowed=True,
                    status="DEDUPLICATED",
                    reason="Idempotent retry matched existing ledger entry.",
                    ledger_entry=existing_by_key,
                    deduplicated=True,
                )
            return SubmissionDecision(
                allowed=False,
                status="REJECTED_IDEMPOTENCY_CONFLICT",
                reason="Idempotency key was already used for a different draft revision.",
            )

        if not approval_id or approval_id not in self._approvals:
            return SubmissionDecision(
                allowed=False,
                status="REJECTED_INVALID_APPROVAL",
                reason="Approval record does not exist.",
            )
        approval = self._approvals[approval_id]

        if approval.draft_id != draft.draft_id:
            return SubmissionDecision(
                allowed=False,
                status="REJECTED_INVALID_APPROVAL",
                reason="Approval belongs to a different draft.",
            )

        if approval.revision != draft.revision or approval.draft_hash != draft.draft_hash:
            return SubmissionDecision(
                allowed=False,
                status="REJECTED_STALE_APPROVAL",
                reason=(
                    f"Approval is bound to revision {approval.revision}, "
                    f"but draft is at revision {draft.revision}."
                ),
            )

        if self.now() >= approval.expires_at:
            return SubmissionDecision(
                allowed=False,
                status="REJECTED_EXPIRED_APPROVAL",
                reason="Approval has expired.",
            )

        rev_key = (draft.draft_id, draft.revision, draft.draft_hash)
        if rev_key in self._paid_revisions:
            return SubmissionDecision(
                allowed=False,
                status="REJECTED_ALREADY_PAID",
                reason="This exact draft revision has already been committed to the ledger.",
                ledger_entry=self._paid_revisions[rev_key],
            )

        entry = LedgerEntry(
            entry_id=f"ledg-{uuid.uuid4().hex[:8]}",
            draft_id=draft.draft_id,
            revision=draft.revision,
            draft_hash=draft.draft_hash,
            approval_id=approval.approval_id,
            idempotency_key=idempotency_key,
            merchant=draft.merchant,
            amount_cents=draft.amount_cents,
            currency=draft.currency,
            committed_at=self.now(),
        )
        self._ledger.append(entry)
        self._idempotency_index[idempotency_key] = entry
        self._paid_revisions[rev_key] = entry
        return SubmissionDecision(
            allowed=True,
            status="COMMITTED",
            reason="Draft approved and committed to mock ledger.",
            ledger_entry=entry,
            deduplicated=False,
        )

    def list_ledger_entries(self) -> list[LedgerEntry]:
        """Return all committed ledger entries in commit order."""
        return list(self._ledger)

    def list_audit_events(self, draft_id: str | None = None) -> list[AuditEvent]:
        """Return immutable backend audit events, optionally filtered by draft_id."""
        if draft_id is None:
            return list(self._audit_log)
        return [event for event in self._audit_log if event.draft_id == draft_id]
