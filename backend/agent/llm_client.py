"""Unified native tool-calling LLM adapter for Gemini, OpenAI, and Groq."""

from __future__ import annotations

import base64
import json
import re
import time
import uuid
from typing import Any, Optional
from pydantic import BaseModel, Field

from backend.agent.metrics import TokenUsage
from backend.config import (
    GEMINI_API_KEY,
    GROQ_API_KEY,
    LLM_MODEL,
    LLM_PROVIDER,
    OPENAI_API_KEY,
)


class ToolCallRequest(BaseModel):
    """Normalized tool call emitted by any supported LLM provider."""

    call_id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    thought_signature: Optional[str] = None


class LLMResponse(BaseModel):
    """Normalized assistant turn output."""

    content: str = ""
    tool_calls: list[ToolCallRequest] = Field(default_factory=list)
    provider: str
    model: str
    usage: TokenUsage = Field(default_factory=TokenUsage)
    retries: int = 0
    duration_ms: float = 0.0


def detect_provider_and_model() -> tuple[str, str]:
    """Resolve active LLM provider and default fast tool-calling model."""
    provider = LLM_PROVIDER
    if provider == "auto":
        if GEMINI_API_KEY:
            provider = "gemini"
        elif OPENAI_API_KEY:
            provider = "openai"
        elif GROQ_API_KEY:
            provider = "groq"
        else:
            raise RuntimeError(
                "No LLM API key configured. Set GEMINI_API_KEY, OPENAI_API_KEY, or GROQ_API_KEY in .env."
            )

    if LLM_MODEL:
        return provider, LLM_MODEL

    defaults = {
        "gemini": "gemini-3.5-flash-lite",
        "openai": "gpt-4o-mini",
        "groq": "openai/gpt-oss-20b",
    }
    if provider not in defaults:
        raise ValueError(f"Unsupported LLM_PROVIDER: {provider}")
    return provider, defaults[provider]


def _openai_tool_schemas(tool_specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": spec["name"],
                "description": spec["description"],
                "parameters": spec["parameters"],
            },
        }
        for spec in tool_specs
    ]


class LLMClient:
    """Thin multi-provider client using native structured tool calling."""

    def __init__(self) -> None:
        self.provider, self.model = detect_provider_and_model()
        if self.provider == "gemini":
            from google import genai

            self._gemini = genai.Client(api_key=GEMINI_API_KEY)
            self._openai = None
        elif self.provider == "openai":
            from openai import OpenAI

            self._openai = OpenAI(api_key=OPENAI_API_KEY, timeout=30.0, max_retries=2)
            self._gemini = None
        elif self.provider == "groq":
            from openai import OpenAI

            self._openai = OpenAI(
                api_key=GROQ_API_KEY,
                base_url="https://api.groq.com/openai/v1",
                timeout=30.0,
                max_retries=2,
            )
            self._gemini = None
        else:
            raise ValueError(f"Unsupported provider: {self.provider}")

    def generate(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tool_specs: list[dict[str, Any]],
    ) -> LLMResponse:
        if self.provider in ("openai", "groq"):
            return self._generate_openai_compat(system_prompt, messages, tool_specs)
        return self._generate_gemini(system_prompt, messages, tool_specs)

    def _generate_openai_compat(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tool_specs: list[dict[str, Any]],
    ) -> LLMResponse:
        from openai import APIConnectionError, APITimeoutError, RateLimitError

        assert self._openai is not None
        payload_messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            *messages,
        ]
        t0 = time.perf_counter()
        response = None
        active_model = self.model
        groq_fallbacks = ["openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b"]
        exhausted_models: set[str] = set()
        retries_used = 0
        for attempt in range(8):
            try:
                response = self._openai.chat.completions.create(
                    model=active_model,
                    messages=payload_messages,
                    tools=_openai_tool_schemas(tool_specs),
                    tool_choice="auto",
                    temperature=0.0,
                )
                candidate = response.choices[0].message
                if not (candidate.content or "").strip() and not candidate.tool_calls and attempt < 7:
                    retries_used += 1
                    time.sleep(0.5)
                    continue
                break
            except (APIConnectionError, APITimeoutError):
                if attempt == 7:
                    raise
                retries_used += 1
                time.sleep(2.0 * (attempt + 1))
            except RateLimitError as exc:
                msg = str(exc)
                lower_msg = msg.lower()
                is_daily_limit = (
                    "requests per day" in lower_msg
                    or "rpd" in lower_msg
                    or "tokens per day" in lower_msg
                    or "tpd" in lower_msg
                )
                if is_daily_limit:
                    exhausted_models.add(active_model)
                    if self.provider == "groq" and not LLM_MODEL:
                        next_models = [m for m in groq_fallbacks if m not in exhausted_models]
                        if next_models:
                            active_model = next_models[0]
                            retries_used += 1
                            continue
                    raise
                if attempt == 7:
                    raise
                retries_used += 1
                match = re.search(r"try again in ([0-9.]+)s", msg, re.I)
                wait_s = float(match.group(1)) + 1.0 if match else (3.0 * (attempt + 1))
                time.sleep(min(wait_s, 18.0))

        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        assert response is not None
        msg = response.choices[0].message
        raw_usage = getattr(response, "usage", None)
        usage = TokenUsage(
            prompt_tokens=int(getattr(raw_usage, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(raw_usage, "completion_tokens", 0) or 0),
            total_tokens=int(getattr(raw_usage, "total_tokens", 0) or 0),
        )
        parsed_calls: list[ToolCallRequest] = []
        if msg.tool_calls:
            for tc in msg.tool_calls:
                raw_args = tc.function.arguments or "{}"
                try:
                    args = json.loads(raw_args)
                except json.JSONDecodeError:
                    args = {}
                parsed_calls.append(
                    ToolCallRequest(
                        call_id=tc.id or f"call_{uuid.uuid4().hex[:8]}",
                        name=tc.function.name,
                        arguments=args,
                    )
                )
        return LLMResponse(
            content=msg.content or "",
            tool_calls=parsed_calls,
            provider=self.provider,
            model=active_model,
            usage=usage,
            retries=retries_used,
            duration_ms=duration_ms,
        )

    def _generate_gemini(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tool_specs: list[dict[str, Any]],
    ) -> LLMResponse:
        from google.genai import types

        assert self._gemini is not None

        def _gemini_schema(params: dict[str, Any]) -> dict[str, Any]:
            cleaned = json.loads(json.dumps(params))
            for prop in cleaned.get("properties", {}).values():
                orig_type = prop.get("type")
                if isinstance(orig_type, list):
                    non_null = [t for t in orig_type if t != "null"]
                    prop["type"] = non_null[0] if non_null else "string"
                    if "null" in orig_type:
                        prop["nullable"] = True
            return cleaned

        declarations = [
            types.FunctionDeclaration(
                name=spec["name"],
                description=spec["description"],
                parameters_json_schema=_gemini_schema(spec["parameters"]),
            )
            for spec in tool_specs
        ]
        gemini_tools = [types.Tool(function_declarations=declarations)]

        contents: list[types.Content] = []
        for m in messages:
            role = m["role"]
            if role == "user":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=m.get("content") or "")],
                    )
                )
            elif role == "assistant":
                parts: list[types.Part] = []
                if m.get("content"):
                    parts.append(types.Part.from_text(text=m["content"]))
                for tc in m.get("tool_calls", []):
                    fn = tc["function"]
                    args = json.loads(fn["arguments"]) if isinstance(fn["arguments"], str) else fn["arguments"]
                    sig_b64 = tc.get("thought_signature") or fn.get("thought_signature")
                    part_kwargs: dict[str, Any] = {
                        "function_call": types.FunctionCall(name=fn["name"], args=args)
                    }
                    if sig_b64:
                        part_kwargs["thought_signature"] = base64.b64decode(sig_b64)
                    parts.append(types.Part(**part_kwargs))
                if parts:
                    contents.append(types.Content(role="model", parts=parts))
            elif role == "tool":
                payload = json.loads(m["content"]) if isinstance(m["content"], str) else m["content"]
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_function_response(
                                name=m.get("name", "tool"),
                                response={"result": payload},
                            )
                        ],
                    )
                )

        t0 = time.perf_counter()
        resp = None
        active_model = self.model
        gemini_fallbacks = [
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
            "gemini-2.5-flash-lite",
            "gemini-3-flash-preview",
            "gemini-3.5-flash",
        ]
        exhausted_models: set[str] = set()
        retries_used = 0
        for attempt in range(8):
            try:
                resp = self._gemini.models.generate_content(
                    model=active_model,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        tools=gemini_tools,
                        temperature=0.0,
                    ),
                )
                break
            except Exception as exc:
                msg = str(exc)
                lower_msg = msg.lower()
                is_daily_or_missing = (
                    "requestsperday" in lower_msg
                    or "per day" in lower_msg
                    or "not_found" in lower_msg
                    or "404" in lower_msg
                )
                if is_daily_or_missing and not LLM_MODEL:
                    exhausted_models.add(active_model)
                    next_models = [m for m in gemini_fallbacks if m not in exhausted_models]
                    if next_models:
                        active_model = next_models[0]
                        retries_used += 1
                        continue
                if ("429" in msg or "503" in msg or "RESOURCE_EXHAUSTED" in msg) and attempt < 7:
                    if is_daily_or_missing:
                        raise
                    retries_used += 1
                    match = re.search(r"retry in ([0-9.]+)s", msg, re.I)
                    wait_s = float(match.group(1)) + 1.0 if match else (5.0 * (attempt + 1))
                    time.sleep(min(wait_s, 25.0))
                    continue
                raise
        assert resp is not None
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        text_parts: list[str] = []
        parsed_calls: list[ToolCallRequest] = []
        if resp.candidates and resp.candidates[0].content and resp.candidates[0].content.parts:
            for part in resp.candidates[0].content.parts:
                if getattr(part, "text", None):
                    text_parts.append(part.text)
                fc = getattr(part, "function_call", None)
                if fc is not None:
                    raw_sig = getattr(part, "thought_signature", None)
                    sig_b64 = base64.b64encode(raw_sig).decode("ascii") if raw_sig else None
                    parsed_calls.append(
                        ToolCallRequest(
                            call_id=f"call_{uuid.uuid4().hex[:8]}",
                            name=fc.name,
                            arguments=dict(fc.args or {}),
                            thought_signature=sig_b64,
                        )
                    )

        um = getattr(resp, "usage_metadata", None)
        p_tok = int(getattr(um, "prompt_token_count", 0) or 0)
        c_tok = int(getattr(um, "candidates_token_count", 0) or 0)
        t_tok = int(getattr(um, "total_token_count", 0) or (p_tok + c_tok))

        return LLMResponse(
            content="\n".join(text_parts).strip(),
            tool_calls=parsed_calls,
            provider=self.provider,
            model=active_model,
            usage=TokenUsage(prompt_tokens=p_tok, completion_tokens=c_tok, total_tokens=t_tok),
            retries=retries_used,
            duration_ms=duration_ms,
        )
