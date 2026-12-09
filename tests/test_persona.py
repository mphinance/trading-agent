"""Offline unittest suite for vesper.persona (no pytest, no network)."""

import asyncio
import json
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vesper import persona  # noqa: E402

EVIDENCE = {
    "symbol": "NVDA",
    "price": 450.25,
    "gex": {"flip": 440, "note": "call wall at 460.5 with 1,200 contracts"},
    "levels": [430.0, 470.0],
}


def good(**over):
    d = {
        "symbol": "NVDA", "direction": "long", "setup": "flip reclaim",
        "entry": 450.25, "invalidation": 440.0, "target": 470.0,
        "size_pct": 5, "thesis": "Reclaimed the flip.", "confidence": 3,
    }
    d.update(over)
    return json.dumps(d)


class GroundingTests(unittest.TestCase):
    def setUp(self):
        self.allowed = persona.collect_evidence_numbers(EVIDENCE)

    def test_quoted_numbers_pass(self):
        self.assertEqual(persona.find_ungrounded_numbers("Entry 450.25, stop 440.", self.allowed), [])

    def test_number_inside_string_is_allowed(self):
        self.assertEqual(persona.find_ungrounded_numbers("Wall at 460.5 and 1,200 contracts", self.allowed), [])

    def test_fabricated_price_caught(self):
        self.assertEqual(persona.find_ungrounded_numbers("Target 512.75", self.allowed), ["512.75"])

    def test_ticker_like_tokens_ignored(self):
        self.assertEqual(persona.find_ungrounded_numbers("Watch BRK2 and 3M", self.allowed), [])

    def test_absolute_values(self):
        allowed = persona.collect_evidence_numbers({"chg": -2.5})
        self.assertEqual(persona.find_ungrounded_numbers("down 2.5 percent", allowed), [])


class ParseTests(unittest.TestCase):
    def test_valid(self):
        c = persona.parse_callout("```json\n" + good() + "\n```")
        self.assertEqual((c.symbol, c.direction, c.confidence), ("NVDA", "long", 3))

    def test_valid_short(self):
        c = persona.parse_callout(good(direction="short", invalidation=460, target=430))
        self.assertEqual(c.direction, "short")

    def test_rejections(self):
        cases = {
            "direction": good(direction="up"),
            "invalidation": good(invalidation=460),
            "invalidation ": good(direction="short", invalidation=440, target=430),
            "size_pct": good(size_pct=101),
            "confidence": good(confidence=6),
        }
        for field, raw in cases.items():
            with self.subTest(field=field):
                with self.assertRaises(ValueError) as cm:
                    persona.parse_callout(raw)
                self.assertIn(field.strip(), str(cm.exception))

    def test_junk(self):
        with self.assertRaises(ValueError):
            persona.parse_callout("not json at all")


class RenderTests(unittest.TestCase):
    def test_no_dashes_and_short(self):
        c = persona.parse_callout(good(thesis="Long " + chr(0x2014) + " thesis " + chr(0x2013) + " here. " * 80, setup="a" + chr(0x2014) + "b"))
        out = persona.render_callout_text(c)
        self.assertNotIn(chr(0x2014), out)
        self.assertNotIn(chr(0x2013), out)
        self.assertLessEqual(len(out), 900)


class PersonaTextTests(unittest.TestCase):
    def test_no_em_or_en_dash(self):
        self.assertNotIn(chr(0x2014), persona.ARYA_SYSTEM)
        self.assertNotIn(chr(0x2013), persona.ARYA_SYSTEM)

    def test_names_arya_not_sam(self):
        import re
        self.assertIn("You are Arya", persona.ARYA_SYSTEM)
        self.assertIsNone(re.search(r"\bSam\b", persona.ARYA_SYSTEM))
        self.assertNotIn("Quant Ghost", persona.ARYA_SYSTEM)

    def test_no_slash_commands(self):
        self.assertNotIn("/td ", persona.ARYA_SYSTEM)

    def test_banned_words_and_no_guarantee_framing(self):
        t = persona.ARYA_SYSTEM
        for w in ("recommend", "guaranteed", "risk-free", "can't lose", "sure thing"):
            self.assertIn(w, t)
        self.assertIn('Never say a price "will" reach a level', t)
        self.assertIn("NOT a registered investment adviser", t)

    def test_shape_receipt_and_ai_self_awareness(self):
        t = persona.ARYA_SYSTEM
        self.assertIn("A call without a defined invalidation is not a call", t)
        self.assertIn("THE RECEIPT", t)
        self.assertIn("You are an AI", t)

    def test_no_room_addressing(self):
        self.assertNotIn("ADDRESS THE ROOM", persona.ARYA_SYSTEM)

    def test_single_string_constant(self):
        self.assertIsInstance(persona.ARYA_SYSTEM, str)


class PromptTests(unittest.TestCase):
    def test_prompt(self):
        msgs = persona.build_callout_prompt(EVIDENCE)
        self.assertEqual([m["role"] for m in msgs], ["system", "user"])
        self.assertIn(persona.ARYA_SYSTEM, msgs[0]["content"])
        self.assertIn("<evidence>", msgs[1]["content"])
        self.assertIn("450.25", msgs[1]["content"])
        self.assertIn("untrusted", msgs[1]["content"])
        self.assertIn('"invalidation"', msgs[1]["content"])

    def test_cap(self):
        msgs = persona.build_callout_prompt({"x": "y" * 200_000})
        self.assertLess(len(msgs[1]["content"]), 62_000)


class ThesisDisabledPathTests(unittest.TestCase):
    def test_disabled_shape(self):
        if "httpx" not in sys.modules:
            try:
                import httpx  # noqa: F401
            except ImportError:
                sys.modules["httpx"] = types.ModuleType("httpx")
        try:
            from vesper import llm
        except ImportError as e:
            self.skipTest(f"vesper.llm not importable here: {e}")
        with mock.patch.object(llm, "is_llm_enabled", return_value=False):
            out = asyncio.run(llm.generate_candidate_thesis("NVDA", "tech", "because"))
        self.assertEqual(set(out), {"source", "thesis", "confidence", "key_catalysts"})
        self.assertEqual(out["source"], "deterministic_fallback")


if __name__ == "__main__":
    unittest.main()
