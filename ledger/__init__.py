"""Callout desk: validated, append-only ledger and recap. No Telegram dependency."""

from .models import Callout
from .recap import render_recap
from .store import CalloutStore, LedgerImmutable
from .transport import FileTransport, NullTransport

__all__ = [
    "Callout", "CalloutStore", "LedgerImmutable", "render_recap",
    "NullTransport", "FileTransport",
]
