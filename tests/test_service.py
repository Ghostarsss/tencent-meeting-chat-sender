import time

import pytest

from tencent_meeting_chat_sender.backends import FakeBackend
from tencent_meeting_chat_sender.config import Config
from tencent_meeting_chat_sender.service import (
    SendDisabledError,
    SendService,
    split_text,
)


def make_service(backend=None, **config_kwargs):
    config_kwargs.setdefault("min_send_interval_seconds", 0)
    config = Config(**config_kwargs)
    backend = backend or FakeBackend()
    service = SendService(config, backend)
    service.start()
    return service, backend


def test_serial_queue_never_concurrent():
    backend = FakeBackend(delay_seconds=0.05)
    service, _ = make_service(backend)
    try:
        records = [service.submit(f"msg {i}")[0] for i in range(5)]
        for record in records:
            done = service.wait_for(record.message_id, timeout=10)
            assert done.status == "sent"
        assert backend.sent == [f"msg {i}" for i in range(5)]
        assert backend.max_concurrent == 1
    finally:
        service.stop()


def test_request_id_idempotent():
    service, backend = make_service()
    try:
        first, dup1 = service.submit("hello", request_id="req-1")
        second, dup2 = service.submit("hello again", request_id="req-1")
        assert not dup1 and dup2
        assert first.message_id == second.message_id
        service.wait_for(first.message_id, timeout=10)
        assert backend.sent == ["hello"]
    finally:
        service.stop()


def test_rate_limit_waits_between_sends():
    sleeps = []
    clock = {"now": 1000.0}

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    config = Config(min_send_interval_seconds=2.0)
    backend = FakeBackend()
    service = SendService(
        config, backend, time_fn=lambda: clock["now"], sleep_fn=fake_sleep
    )
    service.start()
    try:
        r1, _ = service.submit("one")
        service.wait_for(r1.message_id, timeout=10)
        r2, _ = service.submit("two")
        service.wait_for(r2.message_id, timeout=10)
        # Second send must wait ~the full interval (fake clock never
        # advances on its own between sends).
        assert sleeps and sleeps[-1] == pytest.approx(2.0, abs=0.01)
    finally:
        service.stop()


def test_rate_limit_real_time_smoke():
    service, _ = make_service(min_send_interval_seconds=0.3)
    try:
        start = time.monotonic()
        r1, _ = service.submit("one")
        r2, _ = service.submit("two")
        service.wait_for(r2.message_id, timeout=10)
        # Allow timer-granularity slack (Windows CI measured 0.297s for a
        # 0.3s interval); the fake-clock test above pins the exact value.
        assert time.monotonic() - start >= 0.25
        assert service.get(r1.message_id).status == "sent"
    finally:
        service.stop()


def test_split_text_preserves_lines_and_limit():
    text = "第一行\n第二行比较长一点\n第三行"
    segments = split_text(text, 8)
    assert all(len(s) <= 8 for s in segments)
    assert "\n".join(segments).replace("\n", "") == text.replace("\n", "")


def test_split_text_hard_chunks_long_line():
    segments = split_text("x" * 25, 10)
    assert [len(s) for s in segments] == [10, 10, 5]


def test_long_message_sent_in_segments():
    service, backend = make_service(max_segment_chars=5)
    try:
        record, _ = service.submit("0123456789ABC")
        done = service.wait_for(record.message_id, timeout=10)
        assert done.status == "sent"
        assert done.segments_total == 3
        assert done.segments_sent == 3
        assert backend.sent == ["01234", "56789", "ABC"]
        assert done.verification == "verified_input_cleared"
    finally:
        service.stop()


def test_retry_then_success_and_failure():
    backend = FakeBackend(fail_times=2)
    service, _ = make_service(backend, retry_limit=2)
    try:
        record, _ = service.submit("retry me")
        done = service.wait_for(record.message_id, timeout=10)
        assert done.status == "sent"
        assert backend.attempts == 3
    finally:
        service.stop()

    backend = FakeBackend(fail_times=99)
    service, _ = make_service(backend, retry_limit=1)
    try:
        record, _ = service.submit("always fails")
        done = service.wait_for(record.message_id, timeout=10)
        assert done.status == "failed"
        assert done.error
        assert backend.attempts == 2
    finally:
        service.stop()


def test_kill_switch_rejects():
    service, backend = make_service(send_enabled=False)
    try:
        with pytest.raises(SendDisabledError):
            service.submit("nope")
        assert backend.sent == []
    finally:
        service.stop()


def test_empty_text_rejected():
    service, _ = make_service()
    try:
        with pytest.raises(ValueError):
            service.submit("   ")
    finally:
        service.stop()
