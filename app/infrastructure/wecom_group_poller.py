"""Read bounded group-message windows through the official WeCom CLI."""

from __future__ import annotations

import asyncio
import json
import os
import shlex
from typing import Any

MAX_MESSAGE_PAGES = 20
CLI_TIMEOUT_SECONDS = 20


class WeComCliPollingError(RuntimeError):
    """A safe, content-free description of a CLI polling failure."""

    def __init__(self, code: str) -> None:
        super().__init__("WeCom CLI group-message polling failed.")
        self.code = code


class WeComCliGroupMessageReader:
    """Fetch recent messages for explicitly configured groups."""

    def __init__(self, *, command: str, config_dir: str) -> None:
        self.command = shlex.split(command)
        self.config_dir = config_dir.strip()

    async def list_messages(
        self,
        *,
        chat_id: str,
        begin_time: str,
        end_time: str,
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = []
        cursor = ""

        for _ in range(MAX_MESSAGE_PAGES):
            payload = {
                "chat_id": chat_id,
                "begin_time": begin_time,
                "end_time": end_time,
            }
            if cursor:
                payload["cursor"] = cursor

            response = await self._call_cli(payload)
            page = response.get("messages")
            if not isinstance(page, list):
                raise WeComCliPollingError("invalid_response")
            messages.extend(item for item in page if isinstance(item, dict))

            if not response.get("has_more"):
                return messages
            next_cursor = response.get("next_cursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                raise WeComCliPollingError("missing_cursor")
            cursor = next_cursor

        raise WeComCliPollingError("page_limit")

    async def _call_cli(self, payload: dict[str, str]) -> dict[str, Any]:
        if not self.command:
            raise WeComCliPollingError("missing_command")

        env = os.environ.copy()
        env["WECOM_CLI_CONFIG_DIR"] = self.config_dir
        process = await asyncio.create_subprocess_exec(
            *self.command,
            "chat",
            "messages",
            "list",
            "--json",
            json.dumps(payload, ensure_ascii=False),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            stdout, _stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=CLI_TIMEOUT_SECONDS,
            )
        except TimeoutError as error:
            if process.returncode is None:
                process.kill()
                await process.communicate()
            raise WeComCliPollingError("timeout") from error
        except BaseException:
            if process.returncode is None:
                process.kill()
                await process.communicate()
            raise

        try:
            response = json.loads(stdout)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise WeComCliPollingError("invalid_json") from error
        if not isinstance(response, dict):
            raise WeComCliPollingError("invalid_response")

        cli_error = response.get("error")
        if isinstance(cli_error, dict):
            raise WeComCliPollingError("cli_error")
        if response.get("errcode") not in (None, 0, "0"):
            raise WeComCliPollingError("api_error")
        if process.returncode != 0:
            raise WeComCliPollingError(f"exit_{process.returncode}")
        return response
