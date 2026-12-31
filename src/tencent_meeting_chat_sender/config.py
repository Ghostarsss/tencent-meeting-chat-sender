"""Configuration loading and validation (standard library only)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

DEFAULT_WINDOW_KEYWORDS = ["腾讯会议", "Tencent Meeting", "VooV"]


@dataclass
class Config:
    # HTTP service
    bind_host: str = "127.0.0.1"
    bind_port: int = 27392
    token: str = ""  # empty = no auth (only sensible on loopback)

    # Sending behaviour
    send_enabled: bool = True  # kill switch
    backend: str = "auto"  # auto | windows | fake | dry-run
    min_send_interval_seconds: float = 2.0
    max_segment_chars: int = 500
    retry_limit: int = 2  # retries after the first attempt, per segment

    # Windows GUI automation
    window_title_keywords: list[str] = field(
        default_factory=lambda: list(DEFAULT_WINDOW_KEYWORDS)
    )
    chat_input_name: str = "In_the_meeting_chat_input"
    chat_input_automation_id: str = ""
    chat_input_class_name: str = ""
    chat_icon_template_path: str = ""
    calibrated_icon_position: list[int] | None = None  # [x, y] screen coords
    panel_open_timeout_seconds: float = 3.0
    verify_timeout_seconds: float = 2.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Config":
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"未知配置项: {sorted(unknown)}")
        cfg = cls(**data)
        cfg.validate()
        return cfg

    @classmethod
    def load(cls, path: str | Path | None) -> "Config":
        if path is None:
            cfg = cls()
            cfg.validate()
            return cfg
        raw = Path(path).read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("配置文件必须是 JSON 对象")
        return cls.from_dict(data)

    def validate(self) -> None:
        if not (1 <= self.bind_port <= 65535):
            raise ValueError("bind_port 必须在 1-65535 之间")
        if self.backend not in ("auto", "windows", "fake", "dry-run"):
            raise ValueError("backend 必须是 auto/windows/fake/dry-run 之一")
        if self.min_send_interval_seconds < 0:
            raise ValueError("min_send_interval_seconds 不能为负数")
        if self.max_segment_chars < 1:
            raise ValueError("max_segment_chars 必须 >= 1")
        if self.retry_limit < 0:
            raise ValueError("retry_limit 不能为负数")
        if self.calibrated_icon_position is not None:
            pos = self.calibrated_icon_position
            if (
                not isinstance(pos, (list, tuple))
                or len(pos) != 2
                or not all(isinstance(v, int) for v in pos)
            ):
                raise ValueError("calibrated_icon_position 必须是 [x, y] 整数坐标")

    def to_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}
