"""Poll loop audit records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PendingPollOutcome:
    state_key: str
    github_pr: int
    status: str
    reason: str

    def to_audit_dict(self) -> dict[str, Any]:
        return {
            "state_key": self.state_key,
            "github_pr": self.github_pr,
            "status": self.status,
            "reason": self.reason,
        }
