"""Command line interface: serve / send / status / calibrate."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .backends import DryRunBackend, FakeBackend, SenderBackend
from .config import Config
from .server import make_server
from .service import SendDisabledError, SendService
from .windows_gui import WindowsGuiSender


def build_backend(config: Config, *, dry_run: bool = False) -> SenderBackend:
    if dry_run or config.backend == "dry-run":
        return DryRunBackend()
    if config.backend == "fake":
        return FakeBackend()
    if config.backend == "windows":
        return WindowsGuiSender(config)
    # auto
    if sys.platform == "win32":
        return WindowsGuiSender(config)
    print(
        "提示: 当前不是 Windows，backend=auto 自动降级为 dry-run（不会真正发送）",
        file=sys.stderr,
    )
    return DryRunBackend()


def _load_config(args) -> Config:
    return Config.load(getattr(args, "config", None))


def cmd_serve(args) -> int:
    config = _load_config(args)
    backend = build_backend(config)
    service = SendService(config, backend)
    service.start()
    server = make_server(config, service)
    print(
        f"tencent-meeting-chat-sender 监听 http://{config.bind_host}:{config.bind_port}"
        f"（backend={backend.name}，send_enabled={config.send_enabled}）"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("已停止")
    finally:
        server.server_close()
        service.stop()
    return 0


def cmd_send(args) -> int:
    config = _load_config(args)
    backend = build_backend(config, dry_run=args.dry_run)
    service = SendService(config, backend)
    service.start()
    try:
        record, _duplicate = service.submit(args.text, request_id=args.request_id)
    except SendDisabledError as exc:
        print(str(exc), file=sys.stderr)
        service.stop()
        return 2
    record = service.wait_for(record.message_id, timeout=120)
    service.stop()
    print(json.dumps(record.to_dict(), ensure_ascii=False, indent=2))
    return 0 if record.status == "sent" else 1


def cmd_status(args) -> int:
    config = _load_config(args)
    backend = build_backend(config, dry_run=args.dry_run)
    service = SendService(config, backend)
    print(json.dumps(service.status(), ensure_ascii=False, indent=2))
    return 0


def cmd_calibrate(args) -> int:
    print(
        "标定聊天图标坐标:\n"
        "1. 先打开腾讯会议并进入会议，确保聊天图标可见；\n"
        f"2. {args.delay} 秒内把鼠标移动到聊天图标中心并停住；\n"
        "3. 坐标会写入配置文件 calibrated_icon_position。\n"
        "更稳妥的做法是截一张聊天图标的小图存为 PNG，"
        "把路径填到配置 chat_icon_template_path（模板匹配可适应窗口移动）。"
    )
    if sys.platform != "win32":
        print("calibrate 只能在 Windows 上运行", file=sys.stderr)
        return 2
    for remaining in range(args.delay, 0, -1):
        print(f"{remaining}...")
        time.sleep(1)
    import ctypes

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    point = POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(point))  # type: ignore[attr-defined]
    position = [int(point.x), int(point.y)]
    print(f"记录坐标: {position}")

    config_path = Path(args.config) if args.config else Path("config.json")
    data = {}
    if config_path.exists():
        data = json.loads(config_path.read_text(encoding="utf-8"))
    data["calibrated_icon_position"] = position
    config_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"已写入 {config_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tencent-meeting-chat-sender",
        description="往腾讯会议会中聊天区发文字的本地发送组件",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="启动本地 HTTP 发送服务")
    p_serve.add_argument("--config", help="JSON 配置文件路径")
    p_serve.set_defaults(func=cmd_serve)

    p_send = sub.add_parser("send", help="本地直发一条消息")
    p_send.add_argument("text", help="要发送的文本")
    p_send.add_argument("--config", help="JSON 配置文件路径")
    p_send.add_argument("--dry-run", action="store_true", help="只模拟，不真正发送")
    p_send.add_argument("--request-id", help="幂等去重 ID")
    p_send.set_defaults(func=cmd_send)

    p_status = sub.add_parser("status", help="查看后端与窗口状态")
    p_status.add_argument("--config", help="JSON 配置文件路径")
    p_status.add_argument("--dry-run", action="store_true", help="使用 dry-run 后端")
    p_status.set_defaults(func=cmd_status)

    p_cal = sub.add_parser("calibrate", help="标定聊天图标坐标")
    p_cal.add_argument("--config", help="JSON 配置文件路径（默认 config.json）")
    p_cal.add_argument("--delay", type=int, default=5, help="倒计时秒数")
    p_cal.set_defaults(func=cmd_calibrate)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
