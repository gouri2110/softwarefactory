"""Cheap token estimation, used only for budgeting/fitting. Real counts come from providers."""

from __future__ import annotations

import math

from factory.llm.types import Message

CHARS_PER_TOKEN = 3.5      # deliberately conservative (over-estimates) for code-heavy text
PER_MESSAGE_OVERHEAD = 4


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN) if text else 0


def estimate_messages(messages: list[Message]) -> int:
    return sum(estimate_tokens(m.content) + PER_MESSAGE_OVERHEAD for m in messages) + 2


def fits(context_length: int, input_tokens: int, max_output: int, margin: float = 0.10) -> bool:
    return (input_tokens + max_output) * (1 + margin) <= context_length
