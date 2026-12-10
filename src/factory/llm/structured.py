"""Structured (JSON) output: instructions, tolerant extraction, validation, repair prompt."""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ValidationError

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"```(?:json|JSON)?\s*\n?(.*?)```", re.DOTALL)


def json_schema_of(model_cls: type[BaseModel]) -> dict:
    return model_cls.model_json_schema()


def schema_instruction(model_cls: type[BaseModel]) -> str:
    schema = json.dumps(json_schema_of(model_cls), separators=(",", ":"))
    return (
        "Respond with ONLY one JSON object that validates against this JSON Schema. "
        "No prose, no markdown fences.\nSCHEMA: " + schema
    )


def extract_json(text: str) -> Any:
    """Find the JSON object in a model reply (handles fences, think-tags, leading prose)."""
    s = _THINK.sub("", text or "").strip()
    try:
        return json.loads(s)
    except ValueError:
        pass
    for block in _FENCE.findall(s):
        try:
            return json.loads(block.strip())
        except ValueError:
            continue
    start = s.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(s[start:i + 1])
                    except ValueError:
                        break
        start = s.find("{", start + 1)
    raise ValueError("no JSON object found in the reply")


def parse_structured(text: str, model_cls: type[BaseModel]) -> tuple[BaseModel | None, str | None]:
    try:
        data = extract_json(text)
    except ValueError as e:
        return None, str(e)
    try:
        return model_cls.model_validate(data), None
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or '<root>'}: {err['msg']}" for err in e.errors()[:8]
        )
        return None, f"JSON does not match the schema: {problems}"


def repair_prompt(error: str) -> str:
    return (
        f"Your previous reply could not be used: {error}. "
        "Reply again with ONLY the corrected JSON object that matches the schema."
    )
