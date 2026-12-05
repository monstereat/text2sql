import asyncio
import json
from collections import deque
from types import SimpleNamespace

from app.api import main as api_main
from app.domain.schemas import (
    BusinessInsights,
    BusinessRecommendation,
    InsightEvidence,
    QueryResponse,
)
from app.infrastructure import wecom_aibot


class _FakeWebSocket:
    def __init__(self, *, send_callback: bool = True) -> None:
        self.incoming = deque()
        self.sent: list[dict] = []
        self.final_reply = asyncio.Event()
        self.subscribed = asyncio.Event()
        self.send_callback = send_callback
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        while not self.incoming:
            await asyncio.sleep(0)
        frame = self.incoming.popleft()
        if frame is None:
            raise StopAsyncIteration
        return frame

    async def send(self, raw: str) -> None:
        frame = json.loads(raw)
        self.sent.append(frame)
        if frame.get("cmd") == "aibot_subscribe":
            req_id = frame["headers"]["req_id"]
            frames = [
                json.dumps({"headers": {"req_id": req_id}, "errcode": 0, "errmsg": "ok"})
            ]
            if self.send_callback:
                frames.append(
                    json.dumps(
                        {
                            "cmd": "aibot_event_callback",
                            "headers": {"req_id": "welcome-1"},
                            "body": {"event": {"eventtype": "enter_chat"}},
                        }
                    )
                )
                frames.append(
                    json.dumps(
                        {
                            "cmd": "aibot_msg_callback",
                            "headers": {"req_id": "callback-1"},
                            "body": {
                                "msgid": "message-1",
                                "aibotid": "bot-1",
                                "chatid": "group-1",
                                "chattype": "group",
                                "from": {"userid": "user-1"},
                                "msgtype": "text",
                                "text": {"content": "@tosql 按月份统计销售额并做行情分析"},
                            },
                        }
                    )
                )
            self.incoming.extend(frames)
            self.subscribed.set()
        if frame.get("cmd") == "aibot_send_msg":
            self.final_reply.set()
        if frame.get("cmd") in {"aibot_respond_msg", "aibot_send_msg"}:
            self.incoming.append(
                json.dumps(
                    {
                        "headers": {"req_id": frame["headers"]["req_id"]},
                        "errcode": 0,
                        "errmsg": "ok",
                    }
                )
            )

    async def close(self) -> None:
        self.closed = True
        self.incoming.append(None)


class _FakeWebSocketContext:
    def __init__(self, websocket: _FakeWebSocket) -> None:
        self.websocket = websocket

    async def __aenter__(self):
        return self.websocket

    async def __aexit__(self, *_exc_info) -> None:
        await self.websocket.close()


def _query_response(question: str, session_id: str) -> QueryResponse:
    return QueryResponse(
        question=question,
        session_id=session_id,
        status="completed",
        summary="11 月销售额为 120 元。",
        columns=["month", "revenue"],
        rows=[{"month": "2026-11", "revenue": 120}],
        row_count=1,
        insights=BusinessInsights(
            status="available",
            summary="当前样本显示 11 月销售额为 120 元。",
            recommendations=[
                BusinessRecommendation(
                    title="继续观察",
                    evidence=[
                        InsightEvidence(
                            field="revenue",
                            value=120,
                            explanation="查询结果中的销售额。",
                        )
                    ],
                    action="对比后续月份后再调整策略。",
                    metric_to_track="月销售额",
                    caveat="当前仅有一个月的数据。",
                )
            ],
        ),
    )


async def _wait_until(predicate) -> None:
    while not predicate():
        await asyncio.sleep(0)


def test_protocol_frames_match_wecom_aibot_contract() -> None:
    subscribe = json.loads(wecom_aibot.build_subscribe_frame("r1", "bot-1", "secret"))
    assert subscribe == {
        "cmd": "aibot_subscribe",
        "headers": {"req_id": "r1"},
        "body": {"bot_id": "bot-1", "secret": "secret"},
    }

    ping = json.loads(wecom_aibot.build_ping_frame())
    assert ping["cmd"] == "ping"
    assert ping["headers"]["req_id"]

    response = json.loads(wecom_aibot.build_respond_frame("r2", "已收到"))
    assert response["cmd"] == "aibot_respond_msg"
    assert response["headers"] == {"req_id": "r2"}
    assert response["body"]["msgtype"] == "stream"
    assert response["body"]["stream"] == {
        "id": response["body"]["stream"]["id"],
        "finish": True,
        "content": "已收到",
    }

    welcome = json.loads(wecom_aibot.build_welcome_frame("r3", "你好"))
    assert welcome == {
        "cmd": "aibot_respond_welcome_msg",
        "headers": {"req_id": "r3"},
        "body": {"msgtype": "text", "text": {"content": "你好"}},
    }

    sent = json.loads(wecom_aibot.build_send_msg_frame("group-1", "结果"))
    assert sent["cmd"] == "aibot_send_msg"
    assert sent["headers"]["req_id"].startswith("aibot_send_msg_")
    assert sent["body"] == {
        "chatid": "group-1",
        "msgtype": "markdown",
        "markdown": {"content": "结果"},
    }


def test_query_message_round_trip_over_mocked_wecom_session(monkeypatch) -> None:
    websocket = _FakeWebSocket()
    monkeypatch.setattr(
        wecom_aibot.websockets,
        "connect",
        lambda *_args, **_kwargs: _FakeWebSocketContext(websocket),
    )
    calls: list[tuple[str, str]] = []

    async def query_handler(question: str, session_id: str) -> QueryResponse:
        calls.append((question, session_id))
        return _query_response(question, session_id)

    async def exercise() -> None:
        client = wecom_aibot.WeComAibotClient(
            bot_id="bot-1",
            secret="secret",
            allowed_user_ids="user-1,user-2",
            ws_url="ws://local.test",
            autostart=True,
            query_handler=query_handler,
            ping_interval_seconds=60,
        )
        assert client.start()
        await asyncio.wait_for(websocket.final_reply.wait(), timeout=1)
        await asyncio.wait_for(
            _wait_until(lambda: not client._message_tasks and not client._pending_acks),
            timeout=1,
        )
        await client.stop()

    asyncio.run(exercise())

    subscribe = next(frame for frame in websocket.sent if frame["cmd"] == "aibot_subscribe")
    ack = next(frame for frame in websocket.sent if frame["cmd"] == "aibot_respond_msg")
    welcome = next(
        frame for frame in websocket.sent if frame["cmd"] == "aibot_respond_welcome_msg"
    )
    result = next(frame for frame in websocket.sent if frame["cmd"] == "aibot_send_msg")
    assert subscribe["body"] == {"bot_id": "bot-1", "secret": "secret"}
    assert ack["headers"]["req_id"] == "callback-1"
    assert ack["body"]["stream"]["content"] == "已收到，正在查询并整理分析。"
    assert welcome["headers"]["req_id"] == "welcome-1"
    assert welcome["body"]["text"]["content"].startswith("我可以查询企业业务数据")
    assert calls[0][0] == "按月份统计销售额并做行情分析"
    assert calls[0][1].startswith("wecom_")
    assert result["body"]["chatid"] == "group-1"
    assert "chat_type" not in result["body"]
    assert "11 月销售额为 120 元" in result["body"]["markdown"]["content"]
    assert "继续观察" in result["body"]["markdown"]["content"]
    assert websocket.closed


def test_strip_bot_mention_supports_rag_and_tosql() -> None:
    assert wecom_aibot.strip_bot_mention("@rag 查询销售额") == "查询销售额"
    assert wecom_aibot.strip_bot_mention("@tosql 查询销售额") == "查询销售额"


def test_unallowlisted_user_does_not_reach_query_handler() -> None:
    calls: list[str] = []

    async def query_handler(question: str, session_id: str) -> QueryResponse:
        calls.append(question)
        return _query_response(question, session_id)

    async def exercise() -> list[dict]:
        client = wecom_aibot.WeComAibotClient(
            bot_id="bot-1",
            secret="secret",
            allowed_user_ids="user-1",
            autostart=False,
            query_handler=query_handler,
        )
        async def send_without_ack_wait(websocket, payload):
            await client._send(websocket, payload)

        client._send_with_ack = send_without_ack_wait
        websocket = _FakeWebSocket()
        await client._handle_message(
            websocket,
            "callback-2",
            {
                "msgid": "message-2",
                "from": {"userid": "not-allowed"},
                "msgtype": "text",
                "text": {"content": "@rag 查询销售额"},
            },
        )
        return websocket.sent

    sent = asyncio.run(exercise())
    assert calls == []
    assert sent[0]["cmd"] == "aibot_respond_msg"
    assert "未获准" in sent[0]["body"]["stream"]["content"]


def test_wildcard_allows_any_wecom_sender() -> None:
    calls: list[str] = []

    async def query_handler(question: str, session_id: str) -> QueryResponse:
        calls.append(question)
        return _query_response(question, session_id)

    async def exercise() -> None:
        client = wecom_aibot.WeComAibotClient(
            bot_id="bot-1",
            secret="secret",
            allowed_user_ids="*",
            autostart=False,
            query_handler=query_handler,
        )
        async def send_without_ack_wait(websocket, payload):
            await client._send(websocket, payload)

        client._send_with_ack = send_without_ack_wait
        await client._handle_message(
            _FakeWebSocket(),
            "callback-wildcard",
            {
                "msgid": "message-wildcard",
                "from": {"userid": "any-member"},
                "msgtype": "text",
                "text": {"content": "@rag 查询销售额"},
            },
        )

    asyncio.run(exercise())
    assert calls == ["查询销售额"]


def test_query_failure_still_sends_a_safe_reply() -> None:
    async def query_handler(_question: str, _session_id: str) -> QueryResponse:
        raise ValueError("internal query failure")

    async def exercise() -> list[dict]:
        client = wecom_aibot.WeComAibotClient(
            bot_id="bot-1",
            secret="secret",
            allowed_user_ids="*",
            autostart=False,
            query_handler=query_handler,
        )

        async def send_without_ack_wait(websocket, payload):
            await client._send(websocket, payload)

        client._send_with_ack = send_without_ack_wait
        websocket = _FakeWebSocket()
        await client._handle_message(
            websocket,
            "callback-failure",
            {
                "msgid": "message-failure",
                "from": {"userid": "any-member"},
                "chatid": "group-1",
                "chattype": "group",
                "msgtype": "text",
                "text": {"content": "@tosql 查询销售额"},
            },
        )
        return websocket.sent

    sent = asyncio.run(exercise())
    assert sent[0]["cmd"] == "aibot_respond_msg"
    assert sent[1]["cmd"] == "aibot_send_msg"
    assert "查询失败" in sent[1]["body"]["markdown"]["content"]
    assert "internal query failure" not in sent[1]["body"]["markdown"]["content"]


def test_duplicate_message_is_only_queried_once() -> None:
    calls: list[str] = []

    async def query_handler(question: str, session_id: str) -> QueryResponse:
        calls.append(question)
        return _query_response(question, session_id)

    async def exercise() -> int:
        client = wecom_aibot.WeComAibotClient(
            bot_id="bot-1",
            secret="secret",
            allowed_user_ids="user-1",
            autostart=False,
            query_handler=query_handler,
        )
        async def send_without_ack_wait(websocket, payload):
            await client._send(websocket, payload)

        client._send_with_ack = send_without_ack_wait
        websocket = _FakeWebSocket()
        body = {
            "msgid": "message-3",
            "from": {"userid": "user-1"},
            "msgtype": "text",
            "text": {"content": "@rag 查询销售额"},
        }
        await client._handle_message(websocket, "callback-3", body)
        await client._handle_message(websocket, "callback-3", body)
        return len(websocket.sent)

    sent_count = asyncio.run(exercise())
    assert calls == ["查询销售额"]
    assert sent_count == 2


def test_bot_requires_explicit_opt_in_and_user_allowlist() -> None:
    async def query_handler(question: str, session_id: str) -> QueryResponse:
        return _query_response(question, session_id)

    no_opt_in = wecom_aibot.WeComAibotClient(
        bot_id="bot-1",
        secret="secret",
        allowed_user_ids="user-1",
        autostart=False,
        query_handler=query_handler,
    )
    no_allowlist = wecom_aibot.WeComAibotClient(
        bot_id="bot-1",
        secret="secret",
        allowed_user_ids="",
        autostart=True,
        query_handler=query_handler,
    )

    assert not no_opt_in.start()
    assert not no_allowlist.start()
    assert wecom_aibot.parse_allowed_user_ids(" user-1, ,user-2 ") == {
        "user-1",
        "user-2",
    }
    assert wecom_aibot.parse_allowed_user_ids("*") == {"*"}
    assert wecom_aibot.make_session_id("group-1", "user-1") != wecom_aibot.make_session_id(
        "group-1", "user-2"
    )


def test_connection_retries_after_websocket_disconnect(monkeypatch) -> None:
    first = _FakeWebSocket(send_callback=False)
    second = _FakeWebSocket(send_callback=False)
    sockets = deque([first, second])
    connect_count = 0

    def fake_connect(*_args, **_kwargs):
        nonlocal connect_count
        connect_count += 1
        return _FakeWebSocketContext(sockets.popleft())

    monkeypatch.setattr(wecom_aibot.websockets, "connect", fake_connect)

    async def query_handler(question: str, session_id: str) -> QueryResponse:
        return _query_response(question, session_id)

    async def exercise() -> None:
        client = wecom_aibot.WeComAibotClient(
            bot_id="bot-1",
            secret="secret",
            allowed_user_ids="user-1",
            ws_url="ws://local.test",
            autostart=True,
            query_handler=query_handler,
            reconnect_base_seconds=0.01,
            reconnect_max_seconds=0.01,
            ping_interval_seconds=60,
        )
        assert client.start()
        await asyncio.wait_for(first.subscribed.wait(), timeout=1)
        await first.close()
        await asyncio.wait_for(second.subscribed.wait(), timeout=1)
        await client.stop()

    asyncio.run(exercise())
    assert connect_count == 2


def test_fastapi_lifespan_starts_and_stops_the_bot(monkeypatch) -> None:
    captured: dict = {}

    class FakeClient:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)
            self.started = False
            self.stopped = False

        def start(self) -> bool:
            self.started = True
            return True

        async def stop(self) -> None:
            self.stopped = True

    async def fake_query_route(request):
        captured["query_request"] = request
        return _query_response(request.question, request.session_id)

    monkeypatch.setattr(api_main, "refresh_schema", lambda: None)
    monkeypatch.setattr(
        api_main,
        "get_settings",
        lambda: SimpleNamespace(
            wecom_bot_id="bot-1",
            wecom_bot_secret="secret",
            wecom_allowed_user_ids="user-1",
            wecom_bot_ws_url="ws://local.test",
            wecom_aibot_autostart=True,
        ),
    )
    monkeypatch.setattr(api_main, "query_route", fake_query_route)

    async def exercise() -> None:
        async with api_main.lifespan(api_main.app):
            assert captured["query_handler"]
            result = await captured["query_handler"]("查询销售额", "wecom_session")
            assert result.question == "查询销售额"
        assert captured["wecom_aibot_client"].stopped

    def construct_fake(**kwargs):
        client = FakeClient(**kwargs)
        captured["wecom_aibot_client"] = client
        return client

    monkeypatch.setattr(api_main, "WeComAibotClient", construct_fake)
    asyncio.run(exercise())
    assert captured["wecom_aibot_client"].started
    assert captured["query_request"].session_id == "wecom_session"
