"""Telegram channel for Arya's callouts: preview to the owner, post on approval.

Long-polling only, same rule and same reason as telegram_polling.py: this
process can place trades, so no inbound webhook is opened. Targets are read
from env at call time, never at import. httpx is imported lazily, and only
when no client was injected.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Awaitable, Callable, Dict, Optional

logger = logging.getLogger(__name__)

CALLBACK_PREFIX = "co:"


class CalloutChannelNotConfigured(RuntimeError):
    """A required env var is missing. The message names the variable."""


def _env(name: str) -> str:
    v = os.getenv(name, "").strip()
    return "" if v.startswith("your_") else v


class CalloutChannel:
    """Public-channel poster plus owner-DM preview with Post / Discard buttons."""

    def __init__(self, client: Any = None) -> None:
        self._client = client

    @property
    def channel_name(self) -> str:
        return "telegram-callout"

    @property
    def configured(self) -> bool:
        return bool(
            _env("TELEGRAM_BOT_TOKEN")
            and _env("TELEGRAM_CALLOUT_CHANNEL_ID")
            and _env("TELEGRAM_CHAT_ID")
        )

    @staticmethod
    def _require(name: str) -> str:
        v = _env(name)
        if not v:
            raise CalloutChannelNotConfigured(f"{name} is not set")
        return v

    def _http(self) -> Any:
        if self._client is None:
            import httpx  # lazy: only when nothing was injected

            self._client = httpx.AsyncClient(timeout=10.0)
        return self._client

    async def _call(self, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        token = self._require("TELEGRAM_BOT_TOKEN")
        resp = await self._http().post(
            f"https://api.telegram.org/bot{token}/{method}", json=payload
        )
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method} returned ok=false")
        return data

    async def post_to_channel(self, text: str) -> str:
        """Publish to the public channel. Returns the message id as a string."""
        self._require("TELEGRAM_BOT_TOKEN")
        chat_id = self._require("TELEGRAM_CALLOUT_CHANNEL_ID")
        data = await self._call(
            "sendMessage",
            {"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
        )
        return str(data["result"]["message_id"])

    def preview_markup(self, pending_id: str) -> Dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "Post", "callback_data": f"{CALLBACK_PREFIX}post:{pending_id}"},
                    {"text": "Discard", "callback_data": f"{CALLBACK_PREFIX}discard:{pending_id}"},
                ]
            ]
        }

    async def send_preview(self, text: str, pending_id: str) -> bool:
        """DM the owner the draft with Post and Discard buttons."""
        self._require("TELEGRAM_BOT_TOKEN")
        chat_id = self._require("TELEGRAM_CHAT_ID")
        try:
            await self._call(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": text,
                    "disable_web_page_preview": True,
                    "reply_markup": self.preview_markup(pending_id),
                },
            )
            return True
        except CalloutChannelNotConfigured:
            raise
        except Exception as exc:
            logger.warning("callout preview send failed: %s", type(exc).__name__)
            return False

    def is_owner(self, update: Dict[str, Any]) -> bool:
        """True only if the tap came from the owner's DM. Fails closed."""
        owner = _env("TELEGRAM_CHAT_ID")
        if not owner:
            return False
        cq = update.get("callback_query") or {}
        chat = ((cq.get("message") or {}).get("chat") or {}).get("id")
        sender = (cq.get("from") or {}).get("id")
        return str(chat) == owner and str(sender) == owner


def make_callback_handler(
    desk: Any, channel: CalloutChannel
) -> Callable[[Dict[str, Any]], Awaitable[str]]:
    """Build the handler the poller calls for ``co:`` taps. Returns a short status string."""

    async def handle(update: Dict[str, Any]) -> str:
        cq = update.get("callback_query") or {}
        data = str(cq.get("data", ""))
        if not data.startswith(CALLBACK_PREFIX):
            return "ignored"
        if not channel.is_owner(update):
            logger.warning("callout callback from a non-owner was refused")
            return "refused"
        parts = data[len(CALLBACK_PREFIX):].split(":", 1)
        if len(parts) != 2 or not parts[1]:
            return "malformed"
        action, pending_id = parts
        try:
            if action == "post":
                await desk.approve(pending_id)
                return "posted"
            if action == "discard":
                await desk.discard(pending_id)
                return "discarded"
        except Exception as exc:
            logger.warning("callout %s failed: %s", action, type(exc).__name__)
            return f"error:{type(exc).__name__}"
        return "malformed"

    return handle
