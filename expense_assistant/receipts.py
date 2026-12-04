"""Sandboxed synthetic receipt store."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class SandboxViolationError(PermissionError):
    """Raised when a receipt lookup attempts to escape the sandbox directory."""


@dataclass(frozen=True)
class Receipt:
    """Synthetic receipt record loaded from the sandboxed receipt directory."""

    receipt_id: str
    merchant: str
    date: str
    amount_cents: int
    currency: str
    category: str
    line_items: tuple[dict[str, Any], ...]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Receipt":
        return cls(
            receipt_id=str(data["receipt_id"]),
            merchant=str(data["merchant"]),
            date=str(data["date"]),
            amount_cents=int(data["amount_cents"]),
            currency=str(data["currency"]),
            category=str(data["category"]),
            line_items=tuple(data.get("line_items", [])),
        )


class SandboxedReceiptStore:
    """Read-only receipt store restricted to a single root directory."""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir).resolve()
        if not self.root_dir.is_dir():
            raise ValueError(f"Receipt sandbox directory does not exist: {self.root_dir}")

    def _resolve_in_sandbox(self, relative_path: str) -> Path:
        candidate = (self.root_dir / relative_path).resolve()
        if not candidate.is_relative_to(self.root_dir):
            raise SandboxViolationError(
                f"Access denied outside receipt sandbox: {relative_path}"
            )
        return candidate

    def read_receipt_file(self, filename: str) -> Receipt:
        """Read and parse a single receipt JSON file inside the sandbox."""
        path = self._resolve_in_sandbox(filename)
        if not path.is_file():
            raise FileNotFoundError(f"Receipt file not found in sandbox: {filename}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return Receipt.from_dict(data)

    def list_receipts(self) -> list[Receipt]:
        """List all valid synthetic receipts inside the sandbox directory."""
        receipts: list[Receipt] = []
        for path in sorted(self.root_dir.glob("*.json")):
            resolved = path.resolve()
            if not resolved.is_relative_to(self.root_dir):
                continue
            data = json.loads(resolved.read_text(encoding="utf-8"))
            receipts.append(Receipt.from_dict(data))
        return receipts

    def find_receipt(self, query: str) -> Receipt | None:
        """Find the first receipt matching receipt_id, merchant, or category."""
        needle = query.strip().lower()
        if not needle:
            return None
        for receipt in self.list_receipts():
            if (
                needle in receipt.receipt_id.lower()
                or needle in receipt.merchant.lower()
                or needle in receipt.category.lower()
            ):
                return receipt
        return None
