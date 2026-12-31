"""Panel-state logic tests using a fake GUI driver (runs on any OS)."""

import pytest

from tencent_meeting_chat_sender.backends import BackendError
from tencent_meeting_chat_sender.config import Config
from tencent_meeting_chat_sender.windows_gui import WindowsGuiSender


class FakeDriver:
    """Simulates the desktop: window, chat panel, clipboard, keyboard."""

    def __init__(self, *, window=True, panel_open=False, input_text_after_send="",
                 click_opens_panel=True):
        self.window = window
        self.panel_open = panel_open
        self.input_text_after_send = input_text_after_send
        self.click_opens_panel = click_opens_panel
        self.icon_clicks = 0
        self.activated = 0
        self.clipboard = "original clipboard"
        self.pasted = []
        self._input_text = ""

    def find_window(self, title_keywords):
        return 12345 if self.window else None

    def activate_window(self, handle):
        self.activated += 1

    def find_chat_input(self, handle):
        return object() if self.panel_open else None

    def read_input_text(self, control):
        return self._input_text

    def click_chat_icon(self, handle):
        self.icon_clicks += 1
        if self.click_opens_panel:
            # Clicking toggles: open -> closed, closed -> open.
            self.panel_open = not self.panel_open
            return True
        return False

    def get_clipboard_text(self):
        return self.clipboard

    def set_clipboard_text(self, text):
        self.clipboard = text

    def paste_and_enter(self):
        self.pasted.append(self.clipboard)
        self._input_text = self.input_text_after_send


def make_sender(driver):
    config = Config(panel_open_timeout_seconds=0.5, verify_timeout_seconds=0.3)
    return WindowsGuiSender(config, driver=driver, sleep_fn=lambda s: None)


def test_panel_already_open_does_not_click_icon():
    driver = FakeDriver(panel_open=True)
    sender = make_sender(driver)
    result = sender.send("你好")
    assert driver.icon_clicks == 0  # would have toggled the panel closed
    assert driver.pasted == ["你好"]
    assert result.verification == "verified_input_cleared"
    assert driver.clipboard == "original clipboard"  # restored


def test_panel_closed_clicks_icon_then_sends():
    driver = FakeDriver(panel_open=False)
    sender = make_sender(driver)
    result = sender.send("大家好")
    assert driver.icon_clicks == 1
    assert driver.pasted == ["大家好"]
    assert result.verification == "verified_input_cleared"


def test_unverified_when_input_not_cleared():
    driver = FakeDriver(panel_open=True, input_text_after_send="你好")
    sender = make_sender(driver)
    result = sender.send("你好")
    assert result.verification == "sent_unverified"


def test_window_not_found_raises():
    driver = FakeDriver(window=False)
    sender = make_sender(driver)
    with pytest.raises(BackendError):
        sender.send("你好")


def test_icon_not_locatable_raises_non_retryable():
    driver = FakeDriver(panel_open=False, click_opens_panel=False)
    sender = make_sender(driver)
    with pytest.raises(BackendError) as excinfo:
        sender.send("你好")
    assert excinfo.value.retryable is False


def test_status_reports_panel_state():
    sender = make_sender(FakeDriver(panel_open=True))
    status = sender.status()
    assert status["window_found"] is True
    assert status["panel_state"] == "open"

    sender = make_sender(FakeDriver(window=False))
    status = sender.status()
    assert status["window_found"] is False
    assert status["panel_state"] == "unknown"
