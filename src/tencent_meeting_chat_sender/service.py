"""Serial send queue: segmentation, rate limiting, retries, idempotency."""

from __future__ import annotations

import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .backends import BackendError, SenderBackend
from .config import Config


class SendDisabledError(Exception):
    """Raised when the kill switch (send_enabled=false) rejects a send."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def split_text(text: str, max_chars: int) -> list[str]:
    """Split ``text`` into segments of at most ``max_chars`` characters.

    Line structure is preserved where possible: whole lines are packed
    together with their newline separators, and only lines longer than the
    limit are hard-chunked.
    """
    if max_chars < 1:
        raise ValueError("max_chars 必须 >= 1")
    if len(text) <= max_chars:
        return [text]

    segments: list[str] = []
    current = ""
    for line in text.split("\n"):
        # Hard-chunk overlong lines first.
        pieces = [line[i : i + max_chars] for i in range(0, len(line), max_chars)] or [""]
        for piece in pieces:
            candidate = piece if current == "" else current + "\n" + piece
            if len(candidate) <= max_chars:
                current = candidate
            else:
                if current:
                    segments.append(current)
                current = piece
    if current:
        segments.append(current)
    return segments or [""]


@dataclass
class MessageRecord:
    message_id: str
    text: str
    request_id: str | None = None
    status: str = "queued"  # queued | sending | sent | failed
    error: str | None = None
    verification: str | None = None
    segments_total: int = 0
    segments_sent: int = 0
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)

    def to_dict(self) -> dict:
        return {
            "message_id": self.message_id,
            "request_id": self.request_id,
            "status": self.status,
            "error": self.error,
            "verification": self.verification,
            "segments_total": self.segments_total,
            "segments_sent": self.segments_sent,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class SendService:
    """Single-worker serial queue in front of a SenderBackend.

    GUI automation must never run concurrently, so exactly one worker
    thread drains the queue. ``time_fn``/``sleep_fn`` are injectable for
    deterministic rate-limit tests.
    """

    def __init__(
        self,
        config: Config,
        backend: SenderBackend,
        *,
        time_fn=time.monotonic,
        sleep_fn=time.sleep,
    ) -> None:
        self.config = config
        self.backend = backend
        self._time_fn = time_fn
        self._sleep_fn = sleep_fn
        self._queue: queue.Queue[MessageRecord | None] = queue.Queue()
        self._records: dict[str, MessageRecord] = {}
        self._by_request_id: dict[str, str] = {}
        self._lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._last_send_at: float | None = None
        self._done_events: dict[str, threading.Event] = {}

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if self._worker is None:
            self._worker = threading.Thread(
                target=self._run, name="chat-sender-worker", daemon=True
            )
            self._worker.start()

    def stop(self) -> None:
        if self._worker is not None:
            self._queue.put(None)
            self._worker.join(timeout=5)
            self._worker = None

    def __enter__(self) -> "SendService":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    # -- submission --------------------------------------------------------
    def submit(self, text: str, request_id: str | None = None) -> tuple[MessageRecord, bool]:
        """Queue a message. Returns (record, is_duplicate)."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("text 不能为空")
        if not self.config.send_enabled:
            raise SendDisabledError("send_enabled=false，发送已被 kill switch 拒绝")
        with self._lock:
            if request_id is not None and request_id in self._by_request_id:
                return self._records[self._by_request_id[request_id]], True
            record = MessageRecord(
                message_id=uuid.uuid4().hex,
                text=text,
                request_id=request_id,
            )
            record.segments_total = len(split_text(text, self.config.max_segment_chars))
            self._records[record.message_id] = record
            self._done_events[record.message_id] = threading.Event()
            if request_id is not None:
                self._by_request_id[request_id] = record.message_id
        self._queue.put(record)
        return record, False

    def get(self, message_id: str) -> MessageRecord | None:
        with self._lock:
            return self._records.get(message_id)

    def wait_for(self, message_id: str, timeout: float | None = None) -> MessageRecord:
        event = self._done_events[message_id]
        event.wait(timeout=timeout)
        record = self.get(message_id)
        assert record is not None
        return record

    def status(self) -> dict:
        backend_status = self.backend.status()
        with self._lock:
            counts: dict[str, int] = {}
            for record in self._records.values():
                counts[record.status] = counts.get(record.status, 0) + 1
        return {
            **backend_status,
            "send_enabled": self.config.send_enabled,
            "queue_depth": self._queue.qsize(),
            "messages": counts,
        }

    # -- worker ------------------------------------------------------------
    def _run(self) -> None:
        while True:
            record = self._queue.get()
            if record is None:
                return
            try:
                self._process(record)
            finally:
                self._done_events[record.message_id].set()
                self._queue.task_done()

    def _process(self, record: MessageRecord) -> None:
        record.status = "sending"
        record.updated_at = _now_iso()
        segments = split_text(record.text, self.config.max_segment_chars)
        verifications: list[str] = []
        try:
            for segment in segments:
                result = self._send_with_retries(segment)
                verifications.append(result.verification)
                record.segments_sent += 1
        except BackendError as exc:
            record.status = "failed"
            record.error = str(exc)
        else:
            record.status = "sent"
            record.verification = (
                "verified_input_cleared"
                if verifications
                and all(v == "verified_input_cleared" for v in verifications)
                else "sent_unverified"
            )
        record.updated_at = _now_iso()

    def _send_with_retries(self, segment: str):
        last_error: BackendError | None = None
        for _attempt in range(self.config.retry_limit + 1):
            self._respect_rate_limit()
            try:
                result = self.backend.send(segment)
            except BackendError as exc:
                last_error = exc
                self._last_send_at = self._time_fn()
                if not exc.retryable:
                    raise
                continue
            self._last_send_at = self._time_fn()
            return result
        assert last_error is not None
        raise last_error

    def _respect_rate_limit(self) -> None:
        interval = self.config.min_send_interval_seconds
        if interval <= 0 or self._last_send_at is None:
            return
        wait = interval - (self._time_fn() - self._last_send_at)
        if wait > 0:
            self._sleep_fn(wait)
