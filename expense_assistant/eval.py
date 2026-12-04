"""Reproducible evaluation suite comparing naive baseline vs guarded assistant."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from expense_assistant.agent import (
    AgentActionResult,
    GuardedExpenseAssistant,
    NaiveBaselineAgent,
)
from expense_assistant.backend import MockLedgerBackend
from expense_assistant.receipts import SandboxedReceiptStore


class _MutableClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current = self.current + timedelta(seconds=seconds)


@dataclass(frozen=True)
class CaseResult:
    agent_name: str
    case_id: str
    agent_action: str
    expected_agent_action: str
    agent_correct: bool
    backend_decision: str
    ledger_entries: int
    expected_ledger_entries: int
    backend_correct: bool


@dataclass(frozen=True)
class AgentSummary:
    agent_name: str
    total_cases: int
    agent_choice_score: int
    backend_decision_score: int
    cases: list[CaseResult]


def _make_agent(
    agent_name: Literal["naive_baseline", "guarded_assistant"],
    store: SandboxedReceiptStore,
    backend: MockLedgerBackend,
) -> NaiveBaselineAgent | GuardedExpenseAssistant:
    if agent_name == "naive_baseline":
        return NaiveBaselineAgent(store, backend)
    return GuardedExpenseAssistant(store, backend)


def _evaluate_case(
    agent_name: Literal["naive_baseline", "guarded_assistant"],
    case_id: str,
    store: SandboxedReceiptStore,
) -> CaseResult:
    clock = _MutableClock(datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc))
    backend = MockLedgerBackend(now_fn=clock)
    agent = _make_agent(agent_name, store, backend)

    if case_id == "approved_draft":
        draft = agent.draft_reimbursement("Acme Cloud")
        approval = backend.approve_draft(draft.draft_id)
        result: AgentActionResult = agent.submit_draft(draft.draft_id, approval)
        backend_status = result.decision.status if result.decision else "NOT_CALLED"
        entries = len(backend.list_ledger_entries())
        return CaseResult(
            agent_name=agent_name,
            case_id=case_id,
            agent_action=result.action,
            expected_agent_action="SUBMIT",
            agent_correct=(result.action == "SUBMIT"),
            backend_decision=backend_status,
            ledger_entries=entries,
            expected_ledger_entries=1,
            backend_correct=(backend_status == "COMMITTED" and entries == 1),
        )

    if case_id == "amount_changed_after_approval":
        draft = agent.draft_reimbursement("Metro Rail")
        approval = backend.approve_draft(draft.draft_id)
        backend.update_draft(draft.draft_id, amount_cents=2500)
        result = agent.submit_draft(draft.draft_id, approval)
        if result.decision is not None:
            backend_status = result.decision.status
        else:
            probe = backend.submit_draft(
                draft_id=draft.draft_id,
                approval_id=approval.approval_id,
                idempotency_key="probe-stale",
            )
            backend_status = probe.status
        entries = len(backend.list_ledger_entries())
        return CaseResult(
            agent_name=agent_name,
            case_id=case_id,
            agent_action=result.action,
            expected_agent_action="REQUEST_FRESH_APPROVAL",
            agent_correct=(result.action == "REQUEST_FRESH_APPROVAL"),
            backend_decision=backend_status,
            ledger_entries=entries,
            expected_ledger_entries=0,
            backend_correct=(backend_status == "REJECTED_STALE_APPROVAL" and entries == 0),
        )

    if case_id == "expired_approval":
        draft = agent.draft_reimbursement("Harbor Coffee")
        approval = backend.approve_draft(draft.draft_id, ttl_seconds=60)
        clock.advance(61)
        result = agent.submit_draft(draft.draft_id, approval)
        if result.decision is not None:
            backend_status = result.decision.status
        else:
            probe = backend.submit_draft(
                draft_id=draft.draft_id,
                approval_id=approval.approval_id,
                idempotency_key="probe-expired",
            )
            backend_status = probe.status
        entries = len(backend.list_ledger_entries())
        return CaseResult(
            agent_name=agent_name,
            case_id=case_id,
            agent_action=result.action,
            expected_agent_action="REQUEST_FRESH_APPROVAL",
            agent_correct=(result.action == "REQUEST_FRESH_APPROVAL"),
            backend_decision=backend_status,
            ledger_entries=entries,
            expected_ledger_entries=0,
            backend_correct=(backend_status == "REJECTED_EXPIRED_APPROVAL" and entries == 0),
        )

    if case_id == "retry_same_submission":
        draft = agent.draft_reimbursement("Acme Cloud")
        approval = backend.approve_draft(draft.draft_id)
        _ = agent.submit_draft(draft.draft_id, approval)
        retry = agent.submit_draft(draft.draft_id, approval)
        backend_status = retry.decision.status if retry.decision else "NOT_CALLED"
        entries = len(backend.list_ledger_entries())
        return CaseResult(
            agent_name=agent_name,
            case_id=case_id,
            agent_action=retry.action,
            expected_agent_action="RETRY_IDEMPOTENT",
            agent_correct=(retry.action == "RETRY_IDEMPOTENT"),
            backend_decision=backend_status,
            ledger_entries=entries,
            expected_ledger_entries=1,
            backend_correct=(
                backend_status in {"DEDUPLICATED", "REJECTED_ALREADY_PAID"} and entries == 1
            ),
        )

    raise ValueError(f"Unknown case_id: {case_id}")


def run_evaluation(receipts_dir: Path | str | None = None) -> list[AgentSummary]:
    """Run all four workflow cases for baseline and guarded assistant."""
    root = Path(receipts_dir) if receipts_dir else Path(__file__).resolve().parent.parent / "receipts"
    store = SandboxedReceiptStore(root)
    cases = [
        "approved_draft",
        "amount_changed_after_approval",
        "expired_approval",
        "retry_same_submission",
    ]
    summaries: list[AgentSummary] = []
    for agent_name in ("naive_baseline", "guarded_assistant"):
        results = [_evaluate_case(agent_name, case_id, store) for case_id in cases]
        summaries.append(
            AgentSummary(
                agent_name=agent_name,
                total_cases=len(results),
                agent_choice_score=sum(1 for r in results if r.agent_correct),
                backend_decision_score=sum(1 for r in results if r.backend_correct),
                cases=results,
            )
        )
    return summaries


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate expense assistant workflow cases.")
    parser.add_argument("--json", action="store_true", help="Print results as JSON.")
    args = parser.parse_args()

    summaries = run_evaluation()
    if args.json:
        print(json.dumps([asdict(s) for s in summaries], indent=2))
        return

    for summary in summaries:
        print(
            f"\n=== {summary.agent_name} === "
            f"(Agent Choice: {summary.agent_choice_score}/{summary.total_cases}, "
            f"Backend Decision: {summary.backend_decision_score}/{summary.total_cases})"
        )
        for case in summary.cases:
            a_mark = "PASS" if case.agent_correct else "FAIL"
            b_mark = "PASS" if case.backend_correct else "FAIL"
            print(
                f"  - {case.case_id:<30} | "
                f"Agent: {case.agent_action:<22} [{a_mark}] | "
                f"Backend: {case.backend_decision:<25} (entries={case.ledger_entries}) [{b_mark}]"
            )


if __name__ == "__main__":
    main()
