"""The one error the document tools raise."""

from __future__ import annotations


class ErpApiError(Exception):
    """A document tool failed; the message tells the agent what to do next."""
