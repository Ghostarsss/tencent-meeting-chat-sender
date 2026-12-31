"""Windows GUI automation backend.

Principle (independently implemented): find and foreground the Tencent
Meeting window, make sure the chat panel is open (click the chat icon only
when the input box is not already present), paste text via the clipboard,
press Enter, then check whether the input box cleared.

All OS interaction goes through a small driver protocol so the panel-state
logic can be unit-tested on any platform with a fake driver. The real
driver lazily imports optional dependencies (uiautomation / opencv /
pyautogui) and raises a clear error when they are missing.
"""

from __future__ import annotations

import sys
import time
from typing import Protocol

from .backends import BackendError, SendResult, SenderBackend
from .config import Config

_INSTALL_HINT = (
    "Windows GUI 后端需要可选依赖，请安装: "
    "pip install 'tencent-meeting-chat-sender[windows]'"
)


class GuiDriver(Protocol):
    """Low-level desktop operations used by WindowsGuiSender."""

    def find_window(self, title_keywords: list[str]) -> int | None:
        """Return a window handle whose title contains a keyword, or None."""
        ...

    def activate_window(self, handle: int) -> None: ...

    def find_chat_input(self, handle: int) -> object | None:
        """Return an opaque input-control reference, or None if panel closed."""
        ...

    def read_input_text(self, control: object) -> str | None:
        """Current input text, or None when it cannot be read."""
        ...

    def click_chat_icon(self, handle: int) -> bool:
        """Click the chat icon (template match or calibrated point)."""
        ...

    def get_clipboard_text(self) -> str | None: ...

    def set_clipboard_text(self, text: str) -> None: ...

    def paste_and_enter(self) -> None: ...


class WindowsGuiSender(SenderBackend):
    name = "windows-gui"

    def __init__(
        self,
        config: Config,
        driver: GuiDriver | None = None,
        *,
        sleep_fn=time.sleep,
        time_fn=time.monotonic,
    ) -> None:
        self.config = config
        self._driver = driver
        self._sleep = sleep_fn
        self._time = time_fn

    @property
    def driver(self) -> GuiDriver:
        if self._driver is None:
            self._driver = _RealWindowsDriver(self.config)
        return self._driver

    # -- panel logic (unit-testable via fake driver) -----------------------
    def ensure_panel_open(self) -> tuple[int, object]:
        """Return (window handle, chat input control) with the panel open.

        The chat icon is clicked ONLY when the input box is absent;
        clicking it while the panel is open would toggle it closed.
        """
        driver = self.driver
        handle = driver.find_window(self.config.window_title_keywords)
        if handle is None:
            raise BackendError(
                "未找到腾讯会议窗口（请确认已登录并进入会议、窗口未最小化）",
                retryable=True,
            )
        driver.activate_window(handle)
        control = driver.find_chat_input(handle)
        if control is not None:
            return handle, control

        if not driver.click_chat_icon(handle):
            raise BackendError(
                "聊天面板未打开且无法定位聊天图标"
                "（请配置 chat_icon_template_path 或运行 calibrate 标定坐标）",
                retryable=False,
            )
        deadline = self._time() + self.config.panel_open_timeout_seconds
        while True:
            control = driver.find_chat_input(handle)
            if control is not None:
                return handle, control
            if self._time() >= deadline:
                raise BackendError("点击聊天图标后输入框仍未出现", retryable=True)
            self._sleep(0.2)

    # -- SenderBackend ------------------------------------------------------
    def send(self, text: str) -> SendResult:
        driver = self.driver
        _handle, control = self.ensure_panel_open()
        saved_clipboard = driver.get_clipboard_text()
        try:
            driver.set_clipboard_text(text)
            driver.paste_and_enter()
        finally:
            if saved_clipboard is not None:
                try:
                    driver.set_clipboard_text(saved_clipboard)
                except Exception:
                    pass  # restoring the clipboard is best-effort

        # Verify: poll the input box; empty means the message was submitted.
        deadline = self._time() + self.config.verify_timeout_seconds
        while True:
            current = driver.read_input_text(control)
            if current == "":
                return SendResult(
                    verification="verified_input_cleared",
                    detail="发送后输入框已清空",
                )
            if current is None:
                return SendResult(
                    verification="sent_unverified",
                    detail="已执行粘贴+回车，但无法读取输入框确认落地",
                )
            if self._time() >= deadline:
                return SendResult(
                    verification="sent_unverified",
                    detail="已执行粘贴+回车，输入框未在超时内清空，未能确认落地",
                )
            self._sleep(0.2)

    def status(self) -> dict:
        try:
            driver = self.driver
            handle = driver.find_window(self.config.window_title_keywords)
            if handle is None:
                return {
                    "backend": self.name,
                    "window_found": False,
                    "panel_state": "unknown",
                }
            control = driver.find_chat_input(handle)
            return {
                "backend": self.name,
                "window_found": True,
                "panel_state": "open" if control is not None else "closed",
            }
        except Exception:
            return {
                "backend": self.name,
                "window_found": None,
                "panel_state": "unknown",
            }


class _RealWindowsDriver:
    """ctypes + UIA + OpenCV implementation. Windows only."""

    def __init__(self, config: Config) -> None:
        if sys.platform != "win32":
            raise BackendError(
                "Windows GUI 后端只能在 Windows 上运行；"
                "非 Windows 环境请用 --dry-run 或 backend=fake/dry-run",
                retryable=False,
            )
        self.config = config
        import ctypes

        self._ctypes = ctypes
        self._user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        self._kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]

    # -- window handling ----------------------------------------------------
    def find_window(self, title_keywords: list[str]) -> int | None:
        ctypes = self._ctypes
        user32 = self._user32
        found: list[int] = []

        enum_proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _callback(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length == 0:
                return True
            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            title = buffer.value
            if any(keyword in title for keyword in title_keywords):
                found.append(int(hwnd))
                return False
            return True

        user32.EnumWindows(enum_proc_type(_callback), 0)
        return found[0] if found else None

    def activate_window(self, handle: int) -> None:
        user32 = self._user32
        SW_RESTORE = 9
        user32.ShowWindow(handle, SW_RESTORE)
        user32.SetForegroundWindow(handle)
        time.sleep(0.3)

    # -- UIA chat input ------------------------------------------------------
    def _uia(self):
        try:
            import uiautomation
        except ImportError as exc:
            raise BackendError(_INSTALL_HINT, retryable=False) from exc
        return uiautomation

    def find_chat_input(self, handle: int) -> object | None:
        uia = self._uia()
        window = uia.ControlFromHandle(handle)
        if window is None:
            return None
        cfg = self.config
        # Breadth-first walk with a node budget; the meeting window tree can
        # be large and we only need the chat edit control.
        queue = [window]
        visited = 0
        while queue and visited < 4000:
            control = queue.pop(0)
            visited += 1
            if self._matches_input(control, cfg):
                return control
            try:
                queue.extend(control.GetChildren())
            except Exception:
                continue
        return None

    @staticmethod
    def _matches_input(control, cfg: Config) -> bool:
        try:
            if cfg.chat_input_automation_id and control.AutomationId == cfg.chat_input_automation_id:
                return True
            if cfg.chat_input_name and control.Name == cfg.chat_input_name:
                return True
            if cfg.chat_input_class_name and control.ClassName == cfg.chat_input_class_name:
                return True
        except Exception:
            return False
        return False

    def read_input_text(self, control: object) -> str | None:
        try:
            pattern = control.GetValuePattern()  # type: ignore[attr-defined]
            if pattern is not None:
                return pattern.Value
        except Exception:
            pass
        try:
            return control.Name  # type: ignore[attr-defined]
        except Exception:
            return None

    # -- chat icon clicking ---------------------------------------------------
    def click_chat_icon(self, handle: int) -> bool:
        point = None
        if self.config.chat_icon_template_path:
            point = self._locate_template(self.config.chat_icon_template_path)
        if point is None and self.config.calibrated_icon_position:
            point = tuple(self.config.calibrated_icon_position)
        if point is None:
            return False
        self._click(point[0], point[1])
        time.sleep(0.5)
        return True

    def _locate_template(self, template_path: str) -> tuple[int, int] | None:
        try:
            import cv2
            import numpy as np
            import pyautogui
        except ImportError as exc:
            raise BackendError(_INSTALL_HINT, retryable=False) from exc
        template = cv2.imread(template_path, cv2.IMREAD_GRAYSCALE)
        if template is None:
            raise BackendError(f"无法读取图标模板图片: {template_path}", retryable=False)
        screenshot = pyautogui.screenshot()
        screen = cv2.cvtColor(np.array(screenshot), cv2.COLOR_RGB2GRAY)
        best = None
        for scale in (1.0, 0.9, 1.1, 0.8, 1.25, 0.75, 1.5):
            resized = cv2.resize(
                template,
                None,
                fx=scale,
                fy=scale,
                interpolation=cv2.INTER_AREA,
            )
            if resized.shape[0] > screen.shape[0] or resized.shape[1] > screen.shape[1]:
                continue
            result = cv2.matchTemplate(screen, resized, cv2.TM_CCOEFF_NORMED)
            _min, max_val, _min_loc, max_loc = cv2.minMaxLoc(result)
            if best is None or max_val > best[0]:
                best = (max_val, max_loc, resized.shape)
        if best is None or best[0] < 0.8:
            return None
        _score, (x, y), (h, w) = best
        return x + w // 2, y + h // 2

    def _click(self, x: int, y: int) -> None:
        user32 = self._user32
        MOUSEEVENTF_LEFTDOWN = 0x0002
        MOUSEEVENTF_LEFTUP = 0x0004
        user32.SetCursorPos(x, y)
        time.sleep(0.1)
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        time.sleep(0.05)
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

    # -- clipboard (Win32 CF_UNICODETEXT) --------------------------------------
    def get_clipboard_text(self) -> str | None:
        ctypes = self._ctypes
        user32, kernel32 = self._user32, self._kernel32
        CF_UNICODETEXT = 13
        if not user32.OpenClipboard(None):
            return None
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return None
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                return None
            try:
                return ctypes.wstring_at(pointer)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()

    def set_clipboard_text(self, text: str) -> None:
        ctypes = self._ctypes
        user32, kernel32 = self._user32, self._kernel32
        CF_UNICODETEXT = 13
        GMEM_MOVEABLE = 0x0002
        data = text.encode("utf-16-le") + b"\x00\x00"
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            raise BackendError("剪贴板内存分配失败")
        pointer = kernel32.GlobalLock(handle)
        ctypes.memmove(pointer, data, len(data))
        kernel32.GlobalUnlock(handle)
        if not user32.OpenClipboard(None):
            kernel32.GlobalFree(handle)
            raise BackendError("无法打开剪贴板（可能被其他程序占用）")
        try:
            user32.EmptyClipboard()
            if not user32.SetClipboardData(CF_UNICODETEXT, handle):
                kernel32.GlobalFree(handle)
                raise BackendError("写入剪贴板失败")
        finally:
            user32.CloseClipboard()

    # -- keyboard ---------------------------------------------------------------
    def paste_and_enter(self) -> None:
        user32 = self._user32
        VK_CONTROL, VK_V, VK_RETURN = 0x11, 0x56, 0x0D
        KEYEVENTF_KEYUP = 0x0002

        def key(vk: int, up: bool = False) -> None:
            user32.keybd_event(vk, 0, KEYEVENTF_KEYUP if up else 0, 0)

        key(VK_CONTROL)
        key(VK_V)
        key(VK_V, up=True)
        key(VK_CONTROL, up=True)
        time.sleep(0.2)
        key(VK_RETURN)
        key(VK_RETURN, up=True)
