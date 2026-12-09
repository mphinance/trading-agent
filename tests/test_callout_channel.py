"""Tests for vesper.bot.callout_channel (stdlib unittest, fully offline)."""

import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vesper.bot.callout_channel import (  # noqa: E402
    CalloutChannel,
    CalloutChannelNotConfigured,
    make_callback_handler,
)

ENV = {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CALLOUT_CHANNEL_ID": "-100",
       "TELEGRAM_CHAT_ID": "42"}
KEYS = tuple(ENV)


class FakeResp:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class FakeClient:
    def __init__(self):
        self.calls = []

    async def post(self, url, json=None):
        self.calls.append((url, json))
        return FakeResp({"ok": True, "result": {"message_id": 77}})


def clean_env(**extra):
    base = {k: v for k, v in os.environ.items() if k not in KEYS}
    base.update(extra)
    return mock.patch.dict(os.environ, base, clear=True)


class TestChannel(unittest.TestCase):
    def test_unconfigured_without_env(self):
        with clean_env():
            self.assertFalse(CalloutChannel().configured)
            self.assertEqual(CalloutChannel().channel_name, "telegram-callout")

    def test_configured_with_env(self):
        with clean_env(**ENV):
            self.assertTrue(CalloutChannel().configured)

    def test_post_raises_naming_variable(self):
        with clean_env(TELEGRAM_BOT_TOKEN="tok", TELEGRAM_CHAT_ID="42"):
            with self.assertRaises(CalloutChannelNotConfigured) as cm:
                asyncio.run(CalloutChannel(FakeClient()).post_to_channel("x"))
            self.assertIn("TELEGRAM_CALLOUT_CHANNEL_ID", str(cm.exception))
        with clean_env():
            with self.assertRaises(CalloutChannelNotConfigured) as cm:
                asyncio.run(CalloutChannel(FakeClient()).post_to_channel("x"))
            self.assertIn("TELEGRAM_BOT_TOKEN", str(cm.exception))

    def test_post_returns_id_and_disables_preview(self):
        client = FakeClient()
        with clean_env(**ENV):
            mid = asyncio.run(CalloutChannel(client).post_to_channel("hello"))
        self.assertEqual(mid, "77")
        url, body = client.calls[0]
        self.assertTrue(url.endswith("/sendMessage"))
        self.assertEqual((body["chat_id"], body["text"]), ("-100", "hello"))
        self.assertIs(body["disable_web_page_preview"], True)

    def test_preview_has_both_callbacks_for_the_id(self):
        client = FakeClient()
        with clean_env(**ENV):
            ok = asyncio.run(CalloutChannel(client).send_preview("draft", "abc123"))
        self.assertTrue(ok)
        _, body = client.calls[0]
        self.assertEqual(body["chat_id"], "42")
        data = [b["callback_data"] for row in body["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual(data, ["co:post:abc123", "co:discard:abc123"])


class FakeDesk:
    def __init__(self):
        self.log = []

    async def approve(self, pid):
        self.log.append(("approve", pid))

    async def discard(self, pid):
        self.log.append(("discard", pid))


def tap(data, chat=42, sender=42):
    return {"callback_query": {"id": "1", "data": data, "from": {"id": sender},
                               "message": {"chat": {"id": chat}}}}


class TestHandler(unittest.TestCase):
    def run_tap(self, update):
        desk = FakeDesk()
        with clean_env(**ENV):
            h = make_callback_handler(desk, CalloutChannel(FakeClient()))
            return asyncio.run(h(update)), desk.log

    def test_owner_post_and_discard(self):
        self.assertEqual(self.run_tap(tap("co:post:abc")), ("posted", [("approve", "abc")]))
        self.assertEqual(self.run_tap(tap("co:discard:abc")), ("discarded", [("discard", "abc")]))

    def test_non_owner_refused(self):
        self.assertEqual(self.run_tap(tap("co:post:abc", sender=7)), ("refused", []))
        self.assertEqual(self.run_tap(tap("co:post:abc", chat=-100)), ("refused", []))


if __name__ == "__main__":
    unittest.main()
