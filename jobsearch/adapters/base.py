"""Adapter protocol for known Applicant Tracking Systems (tier 1)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from ..models import Job
from ..util import PoliteClient


class Adapter(ABC):
    name: str = "base"
    last_total: int | None = None  # jobs the board reported on the last fetch_all, when known

    @abstractmethod
    def match(self, url: str) -> dict[str, Any] | None:
        """Return adapter params (e.g. {"token": "acme"}) if `url` belongs to this ATS."""

    @abstractmethod
    def fetch_all(self, params: dict[str, Any], client: PoliteClient, search_text: str = "") -> list[Job]:
        """Fetch every open job from the board."""

    def fetch_details(self, jobs: list[Job], params: dict[str, Any], client: PoliteClient) -> None:
        """Optionally fill in `description` for jobs whose listing omitted it (in place)."""
        return None

    def key(self, params: dict[str, Any]) -> str:
        """Stable identity for a board, used to de-duplicate detections."""
        return f"{self.name}:{sorted(params.items())}"
