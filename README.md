# tencent-meeting-chat-sender

往腾讯会议会中聊天区发文字的本地发送组件，供 Agent 程序化调用。

腾讯会议官方接口能实时听（逐字稿推送），但不能往会中聊天区发消息。本项目补上「说回去」这一块：在开着腾讯会议客户端的那台 Windows 电脑上，用 GUI 自动化定位聊天区、粘贴文本并发送，对外提供本地 HTTP API。监听（转写）和大脑（总结/提问/知识库 RAG）由外部组件负责，本项目只做发送。

## 定位与边界

先说清形态，避免误用：

- **同机同账号**：必须运行在开着腾讯会议 Windows 客户端的那台电脑上，消息以该客户端登录账号的身份发出。
- **一机一会**：GUI 自动化抢鼠标、键盘焦点和剪贴板，不能并发；多场会议并行需要多台机器（或多虚拟桌面）。
- **窗口不能最小化/被遮挡**：发送时会把会议窗口拉到前台；聊天图标需要可见（面板已打开时不需要）。
- **建议专用 Bot 账号**：用一台专用机器 + 专用账号入会，昵称明确标识 AI 身份（如「AI 助手」），参会者知情同意录音转写，并保留人工确认发送的环节。
- **非官方路线**：桌面自动化模拟真人操作，账号风控与腾讯会议服务条款风险自担；客户端改版可能使图标模板/UIA 控件名失效，需要重新标定。

## 架构

```
监听端（外部）                Agent（外部）              本项目
┌────────────────┐   转写流   ┌──────────────┐  HTTP   ┌─────────────────────────┐
│ MeetingSummary │ ─────────► │ 总结/提问/RAG │ ──────► │ tencent-meeting-        │
│ 或官方 asr-push │            │ 触发策略      │ POST    │ chat-sender             │
└────────────────┘            └──────────────┘ /v1/send│  串行队列+限流+分段+重试 │
                                                        │        │                │
                                                        │  WindowsGuiSender       │
                                                        │  窗口激活→面板检测→     │
                                                        │  剪贴板粘贴→回车→校验  │
                                                        └────────┬────────────────┘
                                                                 ▼
                                                        腾讯会议聊天区
```

发送链路细节：

1. 查找并激活腾讯会议窗口（标题关键词可配置）；
2. **面板状态检测**：先用 UIA 找聊天输入框——已存在说明面板已打开，直接发送，绝不点聊天图标（点了会把面板关掉）；不存在才用 OpenCV 模板匹配找图标点击（或标定坐标兜底），点击后复查输入框；
3. 保存原剪贴板 → 写入文本 → Ctrl+V → 回车 → 恢复原剪贴板；
4. **发送校验**：轮询输入框是否清空。清空记 `verified_input_cleared`；读不到或超时记 `sent_unverified`，不虚报已确认落地（本项目不读聊天记录做回执）。

## 安装与启动

核心与 HTTP 服务只用 Python 标准库（>=3.10）；Windows GUI 依赖是可选 extras。

```bash
# 仅核心（Linux/macOS 可跑 dry-run 与测试）
pip install -e .

# Windows 真机发送
pip install -e ".[windows]"

# 启动服务（默认只绑 127.0.0.1:27392）
tencent-meeting-chat-sender serve --config config.json

# 本地直发一条
tencent-meeting-chat-sender send "大家好，我是 AI 助手"
tencent-meeting-chat-sender send "测试" --dry-run   # 只模拟

# 查看状态
tencent-meeting-chat-sender status

# 标定聊天图标坐标
tencent-meeting-chat-sender calibrate --config config.json
```

配置见 `config.example.json`，复制为 `config.json` 后修改。主要项：

| 配置 | 默认 | 说明 |
|---|---|---|
| `bind_host` / `bind_port` | `127.0.0.1` / `27392` | 默认只绑本机；改绑局域网务必设 token |
| `token` | 空 | 非空时 `/v1/*` 需 `Authorization: Bearer <token>` |
| `send_enabled` | `true` | kill switch，`false` 时拒绝一切发送 |
| `backend` | `auto` | `auto`/`windows`/`fake`/`dry-run`；非 Windows 时 auto 降级 dry-run |
| `min_send_interval_seconds` | `2.0` | 最小发送间隔限流 |
| `max_segment_chars` | `500` | 长文本分段上限（保留换行语义） |
| `retry_limit` | `2` | 每段失败重试次数 |
| `window_title_keywords` | 腾讯会议等 | 窗口标题匹配关键词 |
| `chat_input_name` 等 | `In_the_meeting_chat_input` | UIA 输入框控件标识（名称/ID/类名任一命中） |
| `chat_icon_template_path` | 空 | 聊天图标模板 PNG 路径（推荐，适应窗口移动） |
| `calibrated_icon_position` | `null` | 标定坐标 `[x, y]`，模板匹配不可用时兜底 |

## API

```bash
# 发送（202 入队；带相同 request_id 重放返回 200 duplicate，不重复发送）
curl -X POST http://127.0.0.1:27392/v1/send \
  -H 'Content-Type: application/json' \
  -d '{"text": "阶段总结：……", "request_id": "agent-20261231-001"}'
# {"message_id": "…", "status": "queued", "duplicate": false, …}

# 查询状态：queued / sending / sent / failed，含错误原因与校验结果
curl http://127.0.0.1:27392/v1/messages/<message_id>

# 健康与状态（窗口是否找到、面板 open/closed/unknown，查不到如实 unknown）
curl http://127.0.0.1:27392/health
curl http://127.0.0.1:27392/v1/status
```

## 与监听端 / Agent 对接示例（伪代码）

```python
# Agent 侧：订阅监听端转写流 → 判断是否发言 → 调本项目发送
async for event in subscribe_transcript_stream():   # 如 MeetingSummary 的 WS
    decision = agent.decide(event)                  # 总结/提问/RAG/触发策略
    if decision.should_speak:
        text = decision.text
        if not human_confirmed(text):               # 建议保留人工确认
            continue
        resp = http_post("http://127.0.0.1:27392/v1/send", json={
            "text": text,
            "request_id": decision.id,              # 幂等，防重试重复发
        })
        # 可选：轮询 /v1/messages/{id} 确认 sent 与校验结果
```

注意：聊天文字不产生声音，监听端录不到 Bot 自己发的内容，不会自触发；Agent 侧把发过的内容记入上下文防重复即可。

## 标定步骤

面板未打开时需要定位聊天图标，二选一：

1. **模板图片（推荐）**：进入会议后截一张聊天图标的小图（只含图标、边缘留白尽量少），存为 PNG，路径填入 `chat_icon_template_path`。模板匹配带多尺度缩放，能适应窗口移动；主题/DPI/客户端改版后可能需要重截。
2. **标定坐标**：运行 `calibrate`，倒计时内把鼠标停在聊天图标中心，坐标写入配置。窗口位置固定时可用，窗口移动即失效。

## 已知限制与风险

- 真机发送依赖目标机器的客户端版本、主题、DPI 与窗口布局，上线前须在目标机器验证发送成功率；本仓库 CI 只跑 Fake/DryRun 后端测试。
- 发送校验只确认输入框清空，不读聊天记录确认消息落地；`sent_unverified` 需要上层决定是否人工核对，不要自动重发以免重复。
- 发送会抢前台焦点与剪贴板（剪贴板会恢复，但存在竞态），专用机器上使用最稳妥。
- 服务默认无鉴权且只绑本机；改绑非 loopback 前必须设置 `token` 并评估暴露面。
- 非官方自动化路线：合规与账号风险自担，建议专用 Bot 账号、标识 AI 身份、参会者知情。

## 开发

```bash
pip install -e ".[dev]"
python -m pytest -q
```

设计取舍见 [docs/design.md](docs/design.md)。MIT 许可证。
