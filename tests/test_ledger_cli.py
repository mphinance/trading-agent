"""End-to-end CLI test, calling main() directly."""

import contextlib
import io
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger.cli import main  # noqa: E402


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class TestCli(unittest.TestCase):
    def test_publish_close_recap(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "l.db")
            code, out, _ = run(["--db", db, "publish", "--symbol", "AAPL", "--direction", "long",
                                "--setup", "VWAP reclaim", "--entry", "100", "--invalidation", "96",
                                "--target", "110", "--size-pct", "5", "--thesis", "Strong close."])
            self.assertEqual(code, 0)
            self.assertIn("AAPL LONG", out)
            cid = re.search(r"id: ([0-9a-f]{32})", out).group(1)

            code, out, _ = run(["--db", db, "close", cid, "--outcome-r", "2.1", "--note", "target hit"])
            self.assertEqual(code, 0)

            code, out, _ = run(["--db", db, "recap", "--days", "7"])
            self.assertEqual(code, 0)
            self.assertIn("AAPL  long  VWAP reclaim  entry 100  inv 96  +2.1R", out)
            self.assertIn("Total R: +2.1", out)
            self.assertNotIn("108", out)

            code, _, err = run(["--db", db, "close", cid, "--outcome-r", "5"])
            self.assertEqual(code, 2)
            self.assertIn("already closed", err)

    def test_out_file_and_validation_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, out_path = str(Path(tmp) / "l.db"), Path(tmp) / "posts.txt"
            base = ["--symbol", "MSFT", "--direction", "long", "--setup", "s", "--entry", "100",
                    "--target", "110", "--size-pct", "5", "--thesis", "t"]
            code, _, err = run(["--db", db, "publish", *base, "--invalidation", "105"])
            self.assertEqual(code, 2)
            self.assertIn("invalidation", err)
            code, _, _ = run(["--db", db, "--out", str(out_path), "publish", *base, "--invalidation", "95"])
            self.assertEqual(code, 0)
            self.assertIn("MSFT LONG", out_path.read_text())


if __name__ == "__main__":
    unittest.main()
