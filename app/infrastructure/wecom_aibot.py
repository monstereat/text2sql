"""Enterprise WeCom AI bot WebSocket adapter."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shlex
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import websockets

from app.domain.schemas import QueryResponse
from app.infrastructure.wecom_group_poller import WeComCliGroupMessageReader

# Uvicorn configures this logger explicitly; connection and callback status must
# be visible in the local server console without logging message contents.
logger = logging.getLogger("uvicorn.error")

DEFAULT_WS_URL = "wss://openws.work.weixin.qq.com"
PING_INTERVAL_SECONDS = 30
REPLAY_TTL_SECONDS = 600
REPLAY_MAX_ENTRIES = 10_000
MAX_REPLY_CHARS = 1_800
MAX_DISPLAY_ROWS = 5
DISCONNECT_COOLDOWN_SECONDS = 10
ACK_TIMEOUT_SECONDS = 10
GROUP_POLL_OVERLAP_SECONDS = 10
CROSS_CHANNEL_DEDUPE_SECONDS = 15
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

QueryHandler = Callable[[str, str], Awaitable[QueryResponse]]


class WeComQueryError(Exception):
    """Expected query failure that can be reported safely in the WeCom chat."""


class WeComRequestRejected(ConnectionError):
    """A WeCom acknowledgement returned a nonzero error code."""

    def __init__(self, errcode: Any) -> None:
        super().__init__("WeCom AIBot request was rejected.")
        self.errcode = errcode


def parse_allowed_user_ids(value: str) -> frozenset[str]:
    """Parse a comma-separated UserID allowlist; ``*`` allows every sender."""

    return frozenset(user_id.strip() for user_id in value.split(",") if user_id.strip())


def parse_poll_chat_ids(value: str) -> tuple[str, ...]:
    """Parse an explicit, comma-separated group-chat allowlist."""

    return tuple(dict.fromkeys(chat_id.strip() for chat_id in value.split(",") if chat_id.strip()))


def is_tosql_mention(text: str) -> bool:
    """Match only the literal @tosql prefix used by the polling fallback."""

    return re.match(r"^\s*@tosql(?:\s|[:：]|$)", text, flags=re.IGNORECASE) is not None


def strip_bot_mention(text: str) -> str:
    """Remove the supported bot name prefix from a group message."""

    return re.sub(
        r"^\s*@(rag|tosql)\s*[:：]?\s*",
        "",
        text,
        count=1,
        flags=re.IGNORECASE,
    ).strip()


def make_session_id(chat_id: str | None, user_id: str) -> str:
    """Keep each user's conversation separate, including within a shared group."""

    scope = f"{chat_id or user_id}\0{user_id}".encode()
    return f"wecom_{hashlib.sha256(scope).hexdigest()[:48]}"


def build_subscribe_frame(req_id: str, bot_id: str, secret: str) -> str:
    return json.dumps(
        {
            "cmd": "aibot_subscribe",
            "headers": {"req_id": req_id},
            "body": {"bot_id": bot_id, "secret": secret},
        },
        ensure_ascii=False,
    )


def build_ping_frame() -> str:
    return json.dumps(
        {"cmd": "ping", "headers": {"req_id": uuid4().hex}},
        ensure_ascii=False,
    )


def build_respond_frame(
    req_id: str,
    content: str,
    *,
    stream_id: str | None = None,
    finish: bool = True,
) -> str:
    """Build a callback-bound stream frame; updates reuse the same stream ID."""

    return json.dumps(
        {
            "cmd": "aibot_respond_msg",
            "headers": {"req_id": req_id},
            "body": {
                "msgtype": "stream",
                "stream": {
                    "id": stream_id or uuid4().hex,
                    "finish": finish,
                    "content": content,
                },
            },
        },
        ensure_ascii=False,
    )


def build_welcome_frame(req_id: str, content: str) -> str:
    return json.dumps(
        {
            "cmd": "aibot_respond_welcome_msg",
            "headers": {"req_id": req_id},
            "body": {"msgtype": "text", "text": {"content": content}},
        },
        ensure_ascii=False,
    )


def build_send_msg_frame(chat_id: str, content: str) -> str:
    return json.dumps(
        {
            "cmd": "aibot_send_msg",
            "headers": {
                "req_id": f"aibot_send_msg_{int(time.time() * 1000)}_{uuid4().hex[:8]}"
            },
            "body": {
                "chatid": chat_id,
                "msgtype": "markdown",
                "markdown": {"content": content},
            },
        },
        ensure_ascii=False,
    )


def format_query_response(response: QueryResponse) -> str:
    """Render a bounded WeCom reply without exposing generated SQL."""

    if response.status == "clarification_required":
        return response.clarification_question or "请补充必要的查询条件。"

    lines = ["查询完成" if response.status == "completed" else "查询部分完成"]
    result_sets = [item for item in response.result_sets if item.status == "completed"]
    if result_sets:
        rows_left = MAX_DISPLAY_ROWS
        displayed_rows = 0
        for index, result in enumerate(result_sets, start=1):
            if result.summary:
                title = result.question if len(result_sets) == 1 else f"{index}. {result.question}"
                lines.extend([f"**{title}**", result.summary])
            for row in result.rows[:rows_left]:
                values = "；".join(
                    f"{column}：{_display_value(row.get(column))}"
                    for column in result.columns
                    if column in row
                )
                if values:
                    lines.append(f"- {values}")
                    rows_left -= 1
                    displayed_rows += 1
        total_rows = sum(len(item.rows) for item in result_sets)
        if total_rows > displayed_rows:
            lines.append(f"仅展示前 {MAX_DISPLAY_ROWS} 行。")
        if any(item.truncated for item in result_sets):
            lines.append("查询结果达到系统行数上限。")
    elif response.summary:
        lines.append(response.summary)
        for row in response.rows[:MAX_DISPLAY_ROWS]:
            values = "；".join(
                f"{column}：{_display_value(row.get(column))}"
                for column in response.columns
                if column in row
            )
            if values:
                lines.append(f"- {values}")
        if response.truncated:
            lines.append("结果已按系统上限截断。")

    insights = response.insights
    if insights:
        lines.extend(["", "**分析**", insights.summary])
        for recommendation in insights.recommendations[:3]:
            lines.append(f"- {recommendation.title}：{recommendation.action}")
            evidence = recommendation.evidence[:2]
            if evidence:
                cited = "；".join(
                    f"{item.field}={_display_value(item.value)}" for item in evidence
                )
                lines.append(f"  依据：{cited}")
            if recommendation.caveat:
                lines.append(f"  注意：{recommendation.caveat}")
        if insights.data_gaps:
            lines.append(f"数据缺口：{'；'.join(insights.data_gaps[:3])}")

    rendered = "\n".join(line for line in lines if line is not None).strip()
    if len(rendered) > MAX_REPLY_CHARS:
        rendered = f"{rendered[: MAX_REPLY_CHARS - 1]}…"
    return rendered or "查询已完成，但当前没有可展示的结果。"


def _display_value(value: Any) -> str:
    if isinstance(value, (dict, list, tuple)):
        rendered = json.dumps(value, ensure_ascii=False, default=str)
    else:
        rendered = str(value)
    return " ".join(rendered.split())[:160]


class WeComAibotClient:
    """Own one AI bot connection and dispatch authorized text messages."""

    def __init__(
        self,
        *,
        bot_id: str,
        secret: str,
        allowed_user_ids: str,
        ws_url: str = DEFAULT_WS_URL,
        autostart: bool = False,
        query_handler: QueryHandler,
        ping_interval_seconds: int = PING_INTERVAL_SECONDS,
        reconnect_base_seconds: float = 1.0,
        reconnect_max_seconds: float = 60.0,
        disconnect_cooldown_seconds: float = DISCONNECT_COOLDOWN_SECONDS,
        group_poll_enabled: bool = False,
        group_poll_chat_ids: str = "",
        group_poll_interval_seconds: int = 10,
        cli_command: str = "wecom-cli",
        cli_config_dir: str = "",
    ) -> None:
        self.bot_id = bot_id.strip()
        self.secret = secret
        self.allowed_user_ids = parse_allowed_user_ids(allowed_user_ids)
        self.ws_url = ws_url.strip() or DEFAULT_WS_URL
        self.autostart = autostart
        self.query_handler = query_handler
        self.ping_interval_seconds = ping_interval_seconds
        self.reconnect_base_seconds = reconnect_base_seconds
        self.reconnect_max_seconds = reconnect_max_seconds
        self.disconnect_cooldown_seconds = disconnect_cooldown_seconds
        self.group_poll_enabled = group_poll_enabled
        self.group_poll_chat_ids = parse_poll_chat_ids(group_poll_chat_ids)
        self.group_poll_interval_seconds = group_poll_interval_seconds
        self.cli_config_dir = cli_config_dir.strip()
        self._group_message_reader: WeComCliGroupMessageReader | None = None
        if self.group_poll_enabled:
            if not self.group_poll_chat_ids or not self.cli_config_dir:
                logger.warning(
                    "WeCom group polling is disabled: CLI config or group allowlist is missing."
                )
            else:
                try:
                    if shlex.split(cli_command):
                        self._group_message_reader = WeComCliGroupMessageReader(
                            command=cli_command,
                            config_dir=self.cli_config_dir,
                        )
                    else:
                        logger.warning(
                            "WeCom group polling is disabled: CLI command is empty."
                        )
                except ValueError:
                    logger.warning("WeCom group polling is disabled: CLI command is invalid.")
        self._stop_event = asyncio.Event()
        self._runner: asyncio.Task[None] | None = None
        self._websocket: Any | None = None
        self._send_lock = asyncio.Lock()
        self._pending_acks: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._query_semaphore = asyncio.Semaphore(4)
        self._message_tasks: set[asyncio.Task[None]] = set()
        self._seen_messages: OrderedDict[str, float] = OrderedDict()
        self._recent_cross_channel_messages: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._poll_cursors: dict[str, datetime] = {}
        self._retry_cooldown_seconds = 0.0
        self._subscribed_this_attempt = False

    def start(self) -> bool:
        """Start background reconnect handling only when fully configured."""

        if not self.autostart:
            logger.info("WeCom AIBot remains disabled: autostart is false.")
            return False
        if not self.bot_id or not self.secret:
            logger.warning("WeCom AIBot remains disabled: credentials are incomplete.")
            return False
        if not self.allowed_user_ids:
            logger.warning("WeCom AIBot remains disabled: UserID allowlist is empty.")
            return False
        if self._group_message_reader is not None:
            logger.info(
                "WeCom group polling enabled (configured_groups=%s, interval_seconds=%s).",
                len(self.group_poll_chat_ids),
                self.group_poll_interval_seconds,
            )
        if self._runner and not self._runner.done():
            return True
        self._stop_event.clear()
        self._runner = asyncio.create_task(self._run(), name="wecom-aibot")
        logger.info("WeCom AIBot connection task started.")
        return True

    async def stop(self) -> None:
        """Close the connection and cancel outstanding bot work on app shutdown."""

        self._stop_event.set()
        if self._websocket is not None:
            try:
                await self._websocket.close()
            except Exception:
                logger.debug("WeCom AIBot socket close failed.", exc_info=True)
        if self._runner:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
            self._runner = None

    async def _run(self) -> None:
        attempt = 0
        try:
            while not self._stop_event.is_set():
                try:
                    await self._connect_once()
                    attempt = 0
                except asyncio.CancelledError:
                    raise
                except (
                    websockets.exceptions.WebSocketException,
                    ConnectionError,
                    OSError,
                    TimeoutError,
                    ValueError,
                ) as error:
                    if self._subscribed_this_attempt:
                        attempt = 0
                    attempt += 1
                    self._subscribed_this_attempt = False
                    logger.warning(
                        "WeCom AIBot connection ended (error_type=%s).",
                        type(error).__name__,
                    )
                if self._stop_event.is_set():
                    break
                delay = min(
                    self.reconnect_max_seconds,
                    self.reconnect_base_seconds * 2 ** min(max(attempt - 1, 0), 6),
                )
                delay = max(delay, self._retry_cooldown_seconds)
                self._retry_cooldown_seconds = 0.0
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                except TimeoutError:
                    pass
        finally:
            self._websocket = None
            await self._cancel_message_tasks()

    async def _connect_once(self) -> None:
        subscribe_req_id = uuid4().hex
        ping_task: asyncio.Task[None] | None = None
        group_poll_task: asyncio.Task[None] | None = None
        self._subscribed_this_attempt = False
        try:
            async with websockets.connect(self.ws_url, ping_interval=None) as websocket:
                self._websocket = websocket
                await self._send(
                    websocket,
                    build_subscribe_frame(subscribe_req_id, self.bot_id, self.secret),
                )
                subscribed = False
                async for raw in websocket:
                    frame = self._decode_frame(raw)
                    if frame is None:
                        continue
                    if not subscribed:
                        if self._is_subscribe_response(frame, subscribe_req_id):
                            if frame.get("errcode") != 0:
                                raise ConnectionError("WeCom AIBot subscription rejected.")
                            subscribed = True
                            self._subscribed_this_attempt = True
                            logger.info("WeCom AIBot subscription accepted.")
                            ping_task = asyncio.create_task(self._ping_loop(websocket))
                            if self._group_message_reader is not None:
                                group_poll_task = asyncio.create_task(
                                    self._poll_group_messages(websocket),
                                    name="wecom-aibot-group-poll",
                                )
                        continue

                    headers = frame.get("headers")
                    ack_req_id = headers.get("req_id") if isinstance(headers, dict) else None
                    pending_ack = self._pending_acks.pop(str(ack_req_id), None) if ack_req_id else None
                    if pending_ack is not None:
                        if not pending_ack.done():
                            pending_ack.set_result(frame)
                        continue

                    command = frame.get("cmd")
                    if command == "aibot_msg_callback":
                        body = frame.get("body")
                        bot_id_matches = (
                            isinstance(body, dict) and body.get("aibotid") == self.bot_id
                        )
                        logger.info(
                            "WeCom AIBot message callback received "
                            "(bot_id_matches=%s, msgtype=%s, chat_type=%s).",
                            bot_id_matches,
                            body.get("msgtype") if isinstance(body, dict) else None,
                            body.get("chattype") if isinstance(body, dict) else None,
                        )
                        headers = frame.get("headers")
                        req_id = str(
                            headers.get("req_id")
                            if isinstance(headers, dict) and headers.get("req_id")
                            else uuid4().hex
                        )
                        body = frame.get("body")
                        task = asyncio.create_task(
                            self._handle_message(websocket, req_id, body),
                            name="wecom-aibot-message",
                        )
                        self._message_tasks.add(task)
                        task.add_done_callback(self._message_done)
                    elif command == "aibot_event_callback":
                        body = frame.get("body")
                        if not isinstance(body, dict):
                            continue
                        event = body.get("event")
                        event_type = event.get("eventtype") if isinstance(event, dict) else None
                        headers = frame.get("headers")
                        req_id = str(
                            headers.get("req_id")
                            if isinstance(headers, dict) and headers.get("req_id")
                            else uuid4().hex
                        )
                        if event_type == "enter_chat":
                            await self._send(
                                websocket,
                                build_welcome_frame(
                                    req_id,
                                    "我可以查询企业业务数据，并基于查询结果做经营/市场分析。请发送：@tosql + 你的问题。",
                                ),
                            )
                        elif event_type == "disconnected_event":
                            self._retry_cooldown_seconds = self.disconnect_cooldown_seconds
                            raise ConnectionError("WeCom AIBot was disconnected by the server.")
                raise ConnectionError("WeCom AIBot WebSocket closed.")
        finally:
            self._websocket = None
            for req_id, pending_ack in list(self._pending_acks.items()):
                self._pending_acks.pop(req_id, None)
                if not pending_ack.done():
                    pending_ack.set_exception(ConnectionError("WeCom AIBot connection closed."))
            if ping_task:
                ping_task.cancel()
                await asyncio.gather(ping_task, return_exceptions=True)
            if group_poll_task:
                group_poll_task.cancel()
                await asyncio.gather(group_poll_task, return_exceptions=True)

    async def _poll_group_messages(self, websocket: Any) -> None:
        reader = self._group_message_reader
        if reader is None:
            return

        interval = max(3, self.group_poll_interval_seconds)
        now = datetime.now(SHANGHAI_TZ)
        for chat_id in self.group_poll_chat_ids:
            self._poll_cursors.setdefault(chat_id, now - timedelta(seconds=interval))

        while not self._stop_event.is_set():
            end = datetime.now(SHANGHAI_TZ)
            for chat_id in self.group_poll_chat_ids:
                cursor = self._poll_cursors[chat_id]
                begin = max(
                    cursor - timedelta(seconds=GROUP_POLL_OVERLAP_SECONDS),
                    end - timedelta(days=6, hours=23),
                )
                try:
                    messages = await reader.list_messages(
                        chat_id=chat_id,
                        begin_time=begin.strftime("%Y-%m-%d %H:%M:%S"),
                        end_time=end.strftime("%Y-%m-%d %H:%M:%S"),
                    )
                except asyncio.CancelledError:
                    raise
                except (OSError, RuntimeError, TimeoutError, ValueError) as error:
                    logger.warning(
                        "WeCom group polling failed (error_type=%s, code=%s).",
                        type(error).__name__,
                        getattr(error, "code", None),
                    )
                    continue

                for message in messages:
                    try:
                        await self._handle_polled_message(websocket, chat_id, message)
                    except asyncio.CancelledError:
                        raise
                    except Exception as error:  # noqa: BLE001
                        logger.warning(
                            "WeCom polled message handling failed (error_type=%s).",
                            type(error).__name__,
                        )
                self._poll_cursors[chat_id] = end

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except TimeoutError:
                pass

    async def _handle_polled_message(
        self,
        websocket: Any,
        chat_id: str,
        message: dict[str, Any],
    ) -> None:
        sender = str(message.get("userid") or "")
        if not sender:
            return
        if "*" not in self.allowed_user_ids and sender not in self.allowed_user_ids:
            return
        if message.get("msg_type") != "text":
            return
        text_payload = message.get("text")
        if not isinstance(text_payload, dict):
            return
        text = str(text_payload.get("content") or "")
        if not is_tosql_mention(text):
            return

        send_time = str(message.get("send_time") or "")
        message_digest = hashlib.sha256(
            f"{chat_id}\0{sender}\0{send_time}\0{text}".encode()
        ).hexdigest()
        dedupe_key = f"poll:{message_digest}"
        if self._is_duplicate(dedupe_key):
            return

        content_digest = self._content_fingerprint(chat_id, sender, text)
        if self._is_cross_channel_duplicate(content_digest, "poll"):
            return

        try:
            question = strip_bot_mention(text)
            if not question:
                await self._send_chat_notice(
                    websocket,
                    chat_id,
                    "请补充问题，例如：@tosql 按月份统计销售额并做行情分析。",
                )
                return
            if len(question) > 2_000:
                await self._send_chat_notice(
                    websocket,
                    chat_id,
                    "问题请控制在 2000 个字符以内。",
                )
                return

            await self._query_and_reply(
                websocket,
                chat_id,
                sender,
                question,
                callback_req_id=None,
            )
        except BaseException:
            self._seen_messages.pop(dedupe_key, None)
            recent = self._recent_cross_channel_messages.get(content_digest)
            if recent and recent[1] == "poll":
                self._recent_cross_channel_messages.pop(content_digest, None)
            raise

    async def _ping_loop(self, websocket: Any) -> None:
        while not self._stop_event.is_set():
            await asyncio.sleep(self.ping_interval_seconds)
            await self._send(websocket, build_ping_frame())

    async def _handle_message(self, websocket: Any, req_id: str, body: Any) -> None:
        if not isinstance(body, dict):
            await self._send_respond(websocket, req_id, "无法识别这条消息，请发送文本问题。")
            return
        msg_id = str(body.get("msgid") or "")
        sender_payload = body.get("from")
        sender = str(
            (sender_payload.get("userid") or "")
            if isinstance(sender_payload, dict)
            else ""
        )
        if not msg_id or not sender:
            await self._send_respond(websocket, req_id, "消息缺少用户或消息标识，未执行查询。")
            return
        if self._is_duplicate(msg_id):
            return
        if "*" not in self.allowed_user_ids and sender not in self.allowed_user_ids:
            await self._send_respond(websocket, req_id, "当前企业微信账号未获准使用此机器人。")
            return
        if body.get("msgtype") != "text":
            await self._send_respond(websocket, req_id, "目前只支持文本问题。")
            return

        text_payload = body.get("text")
        if not isinstance(text_payload, dict):
            await self._send_respond(websocket, req_id, "无法识别文本内容，请重新发送问题。")
            return
        text = text_payload.get("content")
        question = strip_bot_mention(str(text or ""))
        if not question:
            await self._send_respond(
                websocket,
                req_id,
                "请补充问题，例如：@tosql 按月份统计销售额并做行情分析。",
            )
            return
        if len(question) > 2_000:
            await self._send_respond(websocket, req_id, "问题请控制在 2000 个字符以内。")
            return

        chat_id = str(body.get("chatid") or sender)
        content = str(text or "")
        if body.get("chattype") == "group" and is_tosql_mention(content):
            fingerprint = self._content_fingerprint(chat_id, sender, content)
            if self._is_cross_channel_duplicate(fingerprint, "websocket"):
                await self._send_respond(
                    websocket,
                    req_id,
                    "已收到，正在查询并整理分析。",
                )
                return

        await self._query_and_reply(websocket, chat_id, sender, question, callback_req_id=req_id)

    async def _query_and_reply(
        self,
        websocket: Any,
        chat_id: str,
        sender: str,
        question: str,
        *,
        callback_req_id: str | None,
    ) -> None:
        acknowledgement = "已收到，正在查询并整理分析。"
        stream_id = uuid4().hex if callback_req_id else None
        if callback_req_id:
            await self._send_respond(
                websocket,
                callback_req_id,
                acknowledgement,
                stream_id=stream_id,
                finish=False,
            )
        else:
            await self._send_with_ack(
                websocket,
                build_send_msg_frame(chat_id, acknowledgement),
            )
        logger.info("WeCom AIBot accepted a message for query processing.")
        session_id = make_session_id(chat_id, sender)
        async with self._query_semaphore:
            try:
                response = await self.query_handler(question, session_id)
                reply = format_query_response(response)
            except asyncio.CancelledError:
                raise
            # Keep query exceptions inside the bot boundary so the callback still receives a safe reply.
            except Exception as error:  # noqa: BLE001
                last_frame = error.__traceback__
                while last_frame and last_frame.tb_next:
                    last_frame = last_frame.tb_next
                logger.warning(
                    "WeCom AIBot query failed (error_type=%s, location=%s:%s).",
                    type(error).__name__,
                    (
                        last_frame.tb_frame.f_code.co_filename.rsplit("/", 1)[-1]
                        if last_frame
                        else "unknown"
                    ),
                    last_frame.tb_lineno if last_frame else 0,
                )
                reply = "查询失败，请检查问题是否清楚，或联系管理员查看服务状态。"
        try:
            if callback_req_id:
                await self._send_respond(
                    websocket,
                    callback_req_id,
                    reply,
                    stream_id=stream_id,
                    finish=True,
                )
            else:
                await self._send_with_ack(
                    websocket,
                    build_send_msg_frame(chat_id, reply),
                )
            logger.info("WeCom AIBot final reply acknowledged by WeCom.")
        except (
            websockets.exceptions.WebSocketException,
            ConnectionError,
            OSError,
            RuntimeError,
            TimeoutError,
        ) as error:
            logger.warning(
                "WeCom AIBot reply failed (error_type=%s, errcode=%s).",
                type(error).__name__,
                getattr(error, "errcode", None),
            )

    async def _send_chat_notice(self, websocket: Any, chat_id: str, content: str) -> None:
        await self._send_with_ack(websocket, build_send_msg_frame(chat_id, content))

    def _is_cross_channel_duplicate(self, fingerprint: str, channel: str) -> bool:
        now = time.monotonic()
        while self._recent_cross_channel_messages:
            first_key, (first_seen, _first_channel) = next(
                iter(self._recent_cross_channel_messages.items())
            )
            if now - first_seen <= CROSS_CHANNEL_DEDUPE_SECONDS:
                break
            self._recent_cross_channel_messages.pop(first_key)

        previous = self._recent_cross_channel_messages.pop(fingerprint, None)
        if previous and previous[1] != channel:
            return True
        self._recent_cross_channel_messages[fingerprint] = (now, channel)
        while len(self._recent_cross_channel_messages) > REPLAY_MAX_ENTRIES:
            self._recent_cross_channel_messages.popitem(last=False)
        return False

    @staticmethod
    def _content_fingerprint(chat_id: str, sender: str, content: str) -> str:
        return hashlib.sha256(f"{chat_id}\0{sender}\0{content}".encode()).hexdigest()

    def _is_duplicate(self, msg_id: str) -> bool:
        now = time.monotonic()
        while self._seen_messages:
            first_id, first_seen = next(iter(self._seen_messages.items()))
            if now - first_seen <= REPLAY_TTL_SECONDS:
                break
            self._seen_messages.pop(first_id)
        if msg_id in self._seen_messages:
            return True
        self._seen_messages[msg_id] = now
        while len(self._seen_messages) > REPLAY_MAX_ENTRIES:
            self._seen_messages.popitem(last=False)
        return False

    async def _send_respond(
        self,
        websocket: Any,
        req_id: str,
        content: str,
        *,
        stream_id: str | None = None,
        finish: bool = True,
    ) -> None:
        await self._send_with_ack(
            websocket,
            build_respond_frame(
                req_id,
                content,
                stream_id=stream_id,
                finish=finish,
            ),
        )

    async def _send_with_ack(self, websocket: Any, payload: str) -> None:
        frame = json.loads(payload)
        headers = frame.get("headers")
        req_id = headers.get("req_id") if isinstance(headers, dict) else None
        if not req_id:
            raise ValueError("WeCom AIBot request is missing req_id.")
        req_id = str(req_id)
        if req_id in self._pending_acks:
            raise RuntimeError("WeCom AIBot request id is already pending.")

        future = asyncio.get_running_loop().create_future()
        self._pending_acks[req_id] = future
        try:
            await self._send(websocket, payload)
            response = await asyncio.wait_for(future, timeout=ACK_TIMEOUT_SECONDS)
            if response.get("errcode") != 0:
                raise WeComRequestRejected(response.get("errcode"))
        finally:
            if self._pending_acks.get(req_id) is future:
                self._pending_acks.pop(req_id, None)
            if not future.done():
                future.cancel()

    async def _send(self, websocket: Any, payload: str) -> None:
        async with self._send_lock:
            await websocket.send(payload)

    async def _cancel_message_tasks(self) -> None:
        tasks = list(self._message_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._message_tasks.clear()

    def _message_done(self, task: asyncio.Task[None]) -> None:
        self._message_tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error:
            logger.warning(
                "WeCom AIBot message handling failed (error_type=%s, errcode=%s).",
                type(error).__name__,
                getattr(error, "errcode", None),
            )

    @staticmethod
    def _decode_frame(raw: Any) -> dict[str, Any] | None:
        try:
            frame = json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            logger.warning("WeCom AIBot ignored a malformed JSON frame.")
            return None
        if not isinstance(frame, dict):
            logger.warning("WeCom AIBot ignored a non-object frame.")
            return None
        return frame

    @staticmethod
    def _is_subscribe_response(frame: dict[str, Any], req_id: str) -> bool:
        headers = frame.get("headers")
        response_req_id = headers.get("req_id") if isinstance(headers, dict) else None
        return response_req_id == req_id or (
            isinstance(frame.get("errcode"), int) and not frame.get("cmd")
        )
