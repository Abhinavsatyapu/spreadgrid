"""Human-in-the-loop approval gate for new exposure.

Exposure-reducing orders (exits, stops, kill-switch flattening) are never
gated: a stuck approval must not keep you in a losing trade.
"""
from __future__ import annotations

import select
import sys
from typing import Callable


class AutoApprove:
    def __call__(self, summary: str) -> bool:
        return True


class ConsoleApprove:
    """Prompt y/n on the terminal; times out to NO."""

    def __init__(self, timeout_s: float = 120.0):
        self.timeout = timeout_s

    def __call__(self, summary: str) -> bool:
        print(f"\n[APPROVAL] {summary}\nApprove? [y/N] (auto-NO in {self.timeout:.0f}s): ",
              end="", flush=True)
        try:
            r, _, _ = select.select([sys.stdin], [], [], self.timeout)
        except (OSError, ValueError):
            return False
        return bool(r) and sys.stdin.readline().strip().lower() in ("y", "yes")


class CallbackApprove:
    """Plug in Telegram / Slack / your OMS: fn(summary) -> bool (must time out to False)."""

    def __init__(self, fn: Callable[[str], bool]):
        self.fn = fn

    def __call__(self, summary: str) -> bool:
        try:
            return bool(self.fn(summary))
        except Exception:
            return False


def make_approval(kind: str):
    return ConsoleApprove() if kind == "console" else AutoApprove()
