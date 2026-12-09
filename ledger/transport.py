"""Where callout text goes. No Telegram here, by design."""

from __future__ import annotations

import itertools
import time
from pathlib import Path
from typing import Protocol, Union


class Transport(Protocol):
    def post(self, text: str) -> str:
        """Publish ``text`` and return a message id string."""
        ...


class NullTransport:
    """Prints to stdout and returns a synthetic id."""

    def __init__(self) -> None:
        self._counter = itertools.count(1)

    def post(self, text: str) -> str:
        print(text)
        return f"null-{next(self._counter)}"


class FileTransport:
    """Appends each post to a file."""

    def __init__(self, path: Union[str, Path]) -> None:
        self.path = Path(path)
        self._counter = itertools.count(1)

    def post(self, text: str) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(text.rstrip("\n") + "\n\n")
        return f"file-{int(time.time())}-{next(self._counter)}"
