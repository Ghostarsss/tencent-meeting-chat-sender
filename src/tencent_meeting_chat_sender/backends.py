"""Sender backend abstraction plus Fake/DryRun backends.

A backend sends one already-segmented text chunk. Queueing, rate limiting,
retries and segmentation live in :mod:`.service`, not in backends.
"""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass


class BackendError(Exception):
    """A send attempt failed. ``retryable`` hints whether a retry may help."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass
class SendResult:
    # verified_input_cleared: after Enter the chat input was observed empty.
    # sent_unverified: paste+Enter executed but landing could not be confirmed.
    verification: str = "sent_unverified"
    detail: str = ""


class SenderBackend(ABC):
    name: str = "abstract"

    @abstractmethod
    def send(self, text: str) -> SendResult:
        """Send one text segment. Raise BackendError on failure."""

    def status(self) -> dict:
        """Best-effort status. Use None / "unknown" when not knowable."""
        return {
            "backend": self.name,
            "window_found": None,
            "panel_state": "unknown",
        }


class FakeBackend(SenderBackend):
    """In-memory backend for tests and local development.

    ``fail_times`` makes the first N send attempts raise BackendError.
    ``delay_seconds`` simulates a slow GUI send so serial behaviour and
    concurrency can be observed (``max_concurrent`` should stay 1 when
    driven through the queue).
    """

    name = "fake"

    def __init__(
        self,
        *,
        fail_times: int = 0,
        delay_seconds: float = 0.0,
        verification: str = "verified_input_cleared",
        window_found: bool | None = None,
        panel_state: str = "unknown",
    ) -> None:
        self.sent: list[str] = []
        self.attempts = 0
        self.max_concurrent = 0
        self._concurrent = 0
        self._fail_times = fail_times
        self._delay = delay_seconds
        self._verification = verification
        self._window_found = window_found
        self._panel_state = panel_state
        self._lock = threading.Lock()

    def send(self, text: str) -> SendResult:
        with self._lock:
            self.attempts += 1
            self._concurrent += 1
            self.max_concurrent = max(self.max_concurrent, self._concurrent)
            should_fail = self.attempts <= self._fail_times
        try:
            if self._delay:
                time.sleep(self._delay)
            if should_fail:
                raise BackendError("fake backend simulated failure")
            with self._lock:
                self.sent.append(text)
            return SendResult(verification=self._verification, detail="fake")
        finally:
            with self._lock:
                self._concurrent -= 1

    def status(self) -> dict:
        return {
            "backend": self.name,
            "window_found": self._window_found,
            "panel_state": self._panel_state,
        }


class DryRunBackend(FakeBackend):
    """Records what would be sent without touching any GUI."""

    name = "dry-run"

    def __init__(self) -> None:
        super().__init__(verification="sent_unverified")

    def send(self, text: str) -> SendResult:
        result = super().send(text)
        result.detail = "dry-run: not actually sent"
        return result
