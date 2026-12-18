"""The error for a round that can't start."""

from __future__ import annotations


class RoundRefusedError(RuntimeError):
    """A round was refused before any test ran: an unknown test or sabotage patch, the
    judges not signed in, or the monthly cap. The message is the one line the person sees;
    the CLI prints it and exits 2, so it isn't mistaken for a test that got worse (1)."""
