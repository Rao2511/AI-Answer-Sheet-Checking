"""
Unified Multi-Provider AI Caller (Anthropic Claude & Google Gemini).
Supports forced tool-use / structured schema outputs, prompt caching (Claude & Gemini),
model pinning, and transient-error exponential backoff.
"""
import base64
import json
import random
import time
from typing import Any, List, Optional, Tuple, Type

from google import genai
from google.genai import types
from pydantic import BaseModel

# Supported Claude Models
CLAUDE_MODELS = [
    "claude-sonnet-4-6",
    "claude-sonnet-4-5",
    "claude-haiku-4-5",
    "claude-opus-4-6",
    "claude-3-5-sonnet-latest",
    "claude-3-5-sonnet-20241022",
]

# Default Gemini Models
GEMINI_DEFAULT_MODELS = [
    "gemini-2.5-flash",
    "gemini-2.0-flash",
    "gemini-1.5-flash",
    "gemini-2.5-pro",
    "gemini-1.5-pro",
]


def is_claude_key(api_key: str, provider: Optional[str] = None) -> bool:
    """Detects whether the active engine/key belongs to Anthropic Claude."""
    if provider == "Anthropic Claude":
        return True
    if provider in ("Google Gemini", "Custom Model"):
        return False
    clean = (api_key or "").strip()
    return clean.startswith("sk-ant-")


def _safe_log(msg: str) -> None:
    """Safely log to stdout/stderr without raising OSError if terminal pty is broken."""
    try:
        import sys
        sys.stdout.write(f"{msg}\n")
        sys.stdout.flush()
    except Exception:
        try:
            import sys
            sys.stderr.write(f"{msg}\n")
            sys.stderr.flush()
        except Exception:
            pass


def _custom_model_cfg() -> dict:
    try:
        from core.training import get_training_config
        return get_training_config(include_secret=True)
    except Exception:
        return {}


def get_available_models(
    api_key: str,
    provider: Optional[str] = None,
    workspace_id: Optional[str] = None,
) -> List[str]:
    """Returns available models based on active provider / API key."""
    if provider == "Custom Model":
        cfg = _custom_model_cfg()
        m = (cfg.get("custom_endpoint_model") or "").strip()
        return [m] if m else ["custom-trained-model"]

    if is_claude_key(api_key, provider):
        try:
            client = _claude_client(api_key, workspace_id)
            remote = [m.id for m in client.models.list()]
            if remote:
                sonnets = [m for m in remote if "sonnet" in m]
                haikus = [m for m in remote if "haiku" in m]
                others = [m for m in remote if "sonnet" not in m and "haiku" not in m]
                return sonnets + haikus + others
        except Exception as e:
            _safe_log(f"[AI_CLIENT] Could not dynamically list Claude models: {e}")
        return CLAUDE_MODELS

    cfg = _custom_model_cfg()
    tuned = (cfg.get("custom_gemini_tuned_model") or "").strip()
    try:
        client = genai.Client(api_key=api_key)
        models = []
        for m in client.models.list():
            actions = getattr(m, "supported_actions", []) or []
            if "generateContent" in actions:
                clean_name = m.name.replace("models/", "")
                if "gemini" in clean_name and not clean_name.endswith("-embedding"):
                    models.append(clean_name)
        flash_models = [m for m in models if "flash" in m]
        other_models = [m for m in models if "flash" not in m]
        base = flash_models + other_models if models else list(GEMINI_DEFAULT_MODELS)
        if tuned and tuned not in base:
            base.insert(0, tuned)
        return base
    except Exception as e:
        _safe_log(f"[AI_CLIENT] Could not list Gemini models: {e}")
        base = list(GEMINI_DEFAULT_MODELS)
        if tuned and tuned not in base:
            base.insert(0, tuned)
        return base


class TruncatedOutputError(RuntimeError):
    """Raised when the model stopped because it hit the output-token limit."""


def _inline_json_refs(schema: dict) -> dict:
    """Inlines $ref/$defs so the schema is self-contained (safest for tool input_schema)."""
    defs = schema.get("$defs", {}) or schema.get("definitions", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                name = node["$ref"].split("/")[-1]
                target = dict(defs.get(name, {}))
                extra = {k: v for k, v in node.items() if k != "$ref"}
                target.update(extra)
                return resolve(target)
            return {k: resolve(v) for k, v in node.items() if k not in ("$defs", "definitions")}
        if isinstance(node, list):
            return [resolve(x) for x in node]
        return node

    return resolve(schema)


def _claude_client(api_key: str, workspace_id: Optional[str] = None):
    import os
    import anthropic

    resolved_ws = (workspace_id or "").strip() or os.getenv("ANTHROPIC_WORKSPACE_ID", "").strip()
    client_kwargs: dict = {"api_key": api_key.strip(), "max_retries": 0, "timeout": 600}
    if resolved_ws:
        client_kwargs["default_headers"] = {"anthropic-workspace-id": resolved_ws}
    return anthropic.Anthropic(**client_kwargs)


def _raise_if_fatal_claude_error(err_str: str, e: Exception) -> None:
    low = err_str.lower()
    if "anthropic-workspace-id" in low or ("workspace" in low and "header" in low):
        raise RuntimeError(
            f"Anthropic Workspace ID is required: {err_str}\n\n"
            "💡 Use a Workspace-scoped API key created in Anthropic Console (Workspaces > Select Workspace > API Keys)."
        )
    if any(k in low for k in ["credit balance", "balance is too low", "purchase credits", "plans & billing", "insufficient_quota"]):
        raise RuntimeError(
            f"Anthropic credit balance is too low.\nDetails: {err_str}\n\n"
            "💡 Add API credits at https://console.anthropic.com/settings/plans"
        )
    if any(k in low for k in ["authentication_error", "status_code: 401", "error code: 401", "invalid x-api-key"]):
        raise RuntimeError(f"Anthropic Claude API Key is invalid: {e}")
    if "permission_denied" in low or "status_code: 403" in low or "error code: 403" in low:
        raise RuntimeError(f"Anthropic Permission Denied: {err_str}")


def _is_transient(err_str: str) -> bool:
    low = err_str.lower()
    return any(t in low for t in [
        "429", "rate_limit", "529", "overloaded", "timeout", "timed out", "temporarily",
        "503", "unavailable", "high demand", "resource_exhausted", "rate limit", "connection",
    ])


def create_gemini_cache(
    api_key: str,
    model_name: str,
    system_prompt: str,
    ttl_seconds: int = 3600,
) -> Optional[str]:
    """
    Creates an explicit Gemini context cache for a rubric + question paper system prompt.
    Returns the cached_content resource name, or None if below minimum token threshold or unsupported.
    """
    if not system_prompt or not api_key:
        return None
    try:
        client = genai.Client(api_key=api_key.strip())
        cached = client.caches.create(
            model=model_name,
            config=types.CreateCachedContentConfig(
                system_instruction=system_prompt,
                ttl=f"{int(ttl_seconds)}s",
                display_name="answer-sheet-rubric-cache",
            ),
        )
        return getattr(cached, "name", None)
    except Exception as e:
        # Gemini requires >= 1024-4096 tokens depending on model; short rubrics fall back silently.
        _safe_log(f"[AI_CLIENT] Gemini context cache skipped (using inline system_instruction): {e}")
        return None


def delete_gemini_cache(api_key: str, cache_name: Optional[str]) -> None:
    """Best-effort cleanup of a Gemini context cache."""
    if not cache_name or not api_key:
        return
    try:
        client = genai.Client(api_key=api_key.strip())
        client.caches.delete(name=cache_name)
    except Exception:
        pass


_NO_FORCED_TOOL_MODELS = set()


def _extract_claude_structured_payload(message: Any, response_schema: Type[BaseModel]) -> str:
    """Extracts and validates structured JSON from a Claude response (tool_use first, then text)."""
    tool_inputs = [b.input for b in message.content if getattr(b, "type", "") == "tool_use"]
    if tool_inputs:
        payload = json.dumps(tool_inputs[0])
        response_schema.model_validate_json(payload)
        return payload

    text_parts = [b.text for b in message.content if getattr(b, "type", "") == "text" and getattr(b, "text", None)]
    raw_text = "\n".join(text_parts).strip()
    if "{" in raw_text and "}" in raw_text:
        candidate = raw_text[raw_text.find("{") : raw_text.rfind("}") + 1]
        response_schema.model_validate_json(candidate)
        return candidate

    raise RuntimeError("Claude validation error: response did not contain a tool_use call or valid JSON.")


def _call_claude_multimodal(
    api_key: str,
    prompt: str,
    images: List[bytes],
    response_schema: Type[BaseModel],
    preferred_model: str = "claude-sonnet-4-6",
    max_retries: int = 4,
    workspace_id: Optional[str] = None,
    system_prompt: Optional[str] = None,
    max_tokens: int = 16000,
    allow_model_fallback: bool = False,
) -> str:
    """
    Invokes Claude with images and returns JSON matching `response_schema`.
    Uses forced tool use (falling back to tool_choice='auto' for models that disallow forced tools)
    and prompt caching on `system_prompt`. Raises TruncatedOutputError on cut-off output.
    """
    client = _claude_client(api_key, workspace_id)

    schema_dict = _inline_json_refs(response_schema.model_json_schema())
    tool = {
        "name": "submit_result",
        "description": "Submit the structured result.",
        "input_schema": schema_dict,
    }

    content_blocks = []
    for img_bytes in images:
        b64_data = base64.b64encode(img_bytes).decode("utf-8")
        mime = "image/jpeg" if img_bytes[:2] == b"\xff\xd8" else "image/png"
        content_blocks.append({
            "type": "image",
            "source": {"type": "base64", "media_type": mime, "data": b64_data},
        })
    content_blocks.append({
        "type": "text",
        "text": (
            prompt
            + "\n\nIMPORTANT: Submit your complete response strictly by calling the `submit_result` tool."
        ),
    })

    models_to_try = [preferred_model]
    if allow_model_fallback:
        models_to_try += [m for m in CLAUDE_MODELS if m != preferred_model]

    model_errors = {}
    for model_name in models_to_try:
        tokens = max_tokens
        use_forced_tool = model_name not in _NO_FORCED_TOOL_MODELS
        attempt = 0
        tool_fallback_retries = 0
        while attempt < max_retries:
            attempt += 1
            try:
                create_kwargs = {
                    "model": model_name,
                    "max_tokens": tokens,
                    "messages": [{"role": "user", "content": content_blocks}],
                    "tools": [tool],
                    "tool_choice": (
                        {"type": "tool", "name": "submit_result"}
                        if use_forced_tool
                        else {"type": "auto"}
                    ),
                }
                if system_prompt:
                    create_kwargs["system"] = [{
                        "type": "text",
                        "text": system_prompt,
                        "cache_control": {"type": "ephemeral"},
                    }]
                if any(legacy in model_name for legacy in ["claude-3-", "claude-2"]):
                    create_kwargs["temperature"] = 0.0

                message = client.messages.create(**create_kwargs)

                if getattr(message, "stop_reason", "") == "max_tokens":
                    if tokens < 32000:
                        tokens = min(tokens * 2, 32000)
                        _safe_log(f"[AI_CLIENT] '{model_name}' hit max_tokens; retrying with {tokens}.")
                        continue
                    raise TruncatedOutputError(
                        f"Model '{model_name}' output was cut off at {tokens} tokens. "
                        "Try fewer pages per request."
                    )

                return _extract_claude_structured_payload(message, response_schema)

            except TruncatedOutputError:
                raise
            except Exception as e:
                err_str = str(e)
                low = err_str.lower()
                if use_forced_tool and "tool_choice" in low and (
                    "not supported" in low or "does not support" in low or "unsupported" in low
                ):
                    _NO_FORCED_TOOL_MODELS.add(model_name)
                    use_forced_tool = False
                    if tool_fallback_retries < 2:
                        tool_fallback_retries += 1
                        attempt -= 1  # Immediate retry with tool_choice='auto'
                        _safe_log(
                            f"[AI_CLIENT] '{model_name}' does not support forced tool_choice; retrying with tool_choice='auto'."
                        )
                        continue

                model_errors[model_name] = err_str
                _safe_log(f"[AI_CLIENT] Claude '{model_name}' attempt {attempt}/{max_retries}: {err_str[:300]}")
                _raise_if_fatal_claude_error(err_str, e)
                if attempt < max_retries and (
                    _is_transient(err_str) or "validation" in low or "json" in low
                ):
                    time.sleep(min(2 ** attempt, 30) + random.uniform(0.5, 1.5))
                    continue
                break

    error_summary = "\n".join([f"• [{m}]: {err[:400]}" for m, err in model_errors.items()])
    raise RuntimeError(
        f"Claude evaluation failed with model(s) {models_to_try}:\n{error_summary}\n\n"
        "💡 The model is pinned per exam for consistency. Use '🔌 Test Claude' to check which models your account can use."
    )


def _call_gemini_multimodal(
    api_key: str,
    prompt: str,
    images: List[bytes],
    response_schema: Type[BaseModel],
    preferred_model: str = "gemini-2.5-flash",
    max_retries_per_model: int = 4,
    temperature: float = 0.0,
    system_prompt: Optional[str] = None,
    max_tokens: int = 32000,
    allow_model_fallback: bool = False,
    gemini_cache_name: Optional[str] = None,
) -> str:
    """Invokes Gemini with images and response_schema. Pinned model; fails on truncation."""
    client = genai.Client(api_key=api_key)

    contents = [prompt]
    for img_bytes in images:
        mime = "image/jpeg" if img_bytes[:2] == b"\xff\xd8" else "image/png"
        contents.append(types.Part.from_bytes(data=img_bytes, mime_type=mime))

    models_to_try = [preferred_model]
    if allow_model_fallback:
        models_to_try += [m for m in get_available_models(api_key, provider="Google Gemini") if m != preferred_model]

    model_errors = {}
    for model_name in models_to_try:
        for attempt in range(1, max_retries_per_model + 1):
            try:
                cfg = dict(
                    response_mime_type="application/json",
                    response_schema=response_schema,
                    temperature=temperature,
                    max_output_tokens=max_tokens,
                )
                if gemini_cache_name:
                    cfg["cached_content"] = gemini_cache_name
                elif system_prompt:
                    cfg["system_instruction"] = system_prompt

                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(**cfg),
                )
                cand = response.candidates[0] if getattr(response, "candidates", None) else None
                finish = str(getattr(cand, "finish_reason", "") or "")
                if "MAX_TOKENS" in finish.upper():
                    raise TruncatedOutputError(
                        f"Gemini model '{model_name}' output was cut off (MAX_TOKENS). Try fewer pages per request."
                    )
                text = getattr(response, "text", None)
                if not text and cand is not None:
                    text = "".join(p.text for p in cand.content.parts if getattr(p, "text", None))
                if not text:
                    raise RuntimeError(f"Model {model_name} returned an empty response body (finish_reason={finish}).")
                clean_json = text.strip()
                if "{" in clean_json and "}" in clean_json:
                    clean_json = clean_json[clean_json.find("{") : clean_json.rfind("}") + 1]
                response_schema.model_validate_json(clean_json)
                return clean_json
            except TruncatedOutputError:
                raise
            except Exception as e:
                err_str = str(e)
                model_errors[model_name] = err_str
                if any(k in err_str.lower() for k in ["invalid api key", "unauthenticated", "api_key_invalid", "401"]):
                    raise RuntimeError(f"Gemini API Key is invalid: {e}")
                # If explicit cache expired/rejected, drop cache and retry once with inline system_instruction
                if gemini_cache_name and "cached" in err_str.lower():
                    gemini_cache_name = None
                    continue
                if attempt < max_retries_per_model and (_is_transient(err_str) or "validation" in err_str.lower()):
                    time.sleep(min(2 ** attempt, 30) + random.uniform(0.5, 1.5))
                    continue
                break

    error_summary = "; ".join([f"[{m}]: {err[:200]}" for m, err in model_errors.items()])
    raise RuntimeError(f"Gemini evaluation failed with model(s) {models_to_try}. Errors: {error_summary}")


def _call_custom_openai_endpoint(
    prompt: str,
    images: List[bytes],
    response_schema: Type[BaseModel],
    preferred_model: Optional[str] = None,
    system_prompt: Optional[str] = None,
    max_tokens: int = 8192,
) -> str:
    """
    Calls a custom trained OpenAI-compatible multimodal endpoint (e.g. vLLM, Qwen2.5-VL LoRA,
    RunPod, Modal, or Hugging Face Endpoint) configured in the Model Training tab.
    """
    import urllib.request

    cfg = _custom_model_cfg()
    base_url = (cfg.get("custom_endpoint_url") or "").strip().rstrip("/")
    if not base_url:
        raise RuntimeError(
            "Custom Model endpoint URL is not configured. Set it in the Model Training tab."
        )
    url = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    model = (preferred_model or cfg.get("custom_endpoint_model") or "").strip()
    if not model:
        raise RuntimeError("Custom Model name is not configured in the Model Training tab.")
    token = (cfg.get("custom_endpoint_api_key") or "").strip()

    schema_json = json.dumps(_inline_json_refs(response_schema.model_json_schema()), ensure_ascii=False)
    sys_msg = (
        (system_prompt or "")
        + f"\n\nRespond ONLY with valid JSON matching this JSON Schema:\n{schema_json}"
    ).strip()

    user_content: List[dict] = [{"type": "text", "text": prompt}]
    for img_bytes in images:
        b64 = base64.b64encode(img_bytes).decode("utf-8")
        mime = "image/jpeg" if img_bytes[:2] == b"\xff\xd8" else "image/png"
        user_content.append({
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{b64}"},
        })

    payload = {
        "model": model,
        "temperature": 0.0,
        "max_tokens": int(max_tokens or 8192),
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user_content},
        ],
    }
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        body = json.loads(resp.read().decode("utf-8"))

    choices = body.get("choices") or []
    if not choices:
        raise RuntimeError(f"Custom endpoint returned no choices: {body}")
    raw_text = (choices[0].get("message", {}).get("content") or "").strip()
    if "{" in raw_text and "}" in raw_text:
        raw_text = raw_text[raw_text.find("{") : raw_text.rfind("}") + 1]
    response_schema.model_validate_json(raw_text)
    return raw_text


def test_custom_endpoint(url: str, model_name: str, api_key: str = "") -> Tuple[bool, str]:
    """Sends a lightweight ping request to an OpenAI-compatible custom endpoint."""
    import urllib.request

    base = (url or "").strip().rstrip("/")
    if not base or not (model_name or "").strip():
        return False, "Endpoint URL and Model Name are required."
    target = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    payload = {
        "model": model_name.strip(),
        "max_tokens": 12,
        "temperature": 0.0,
        "messages": [{"role": "user", "content": "Respond with OK"}],
    }
    headers = {"Content-Type": "application/json"}
    if (api_key or "").strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    try:
        req = urllib.request.Request(
            target,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        msg = (data.get("choices") or [{}])[0].get("message", {}).get("content", "OK")
        return True, f"Connected to custom model '{model_name.strip()}' ({str(msg)[:40]})."
    except Exception as e:
        return False, f"Custom endpoint connection failed: {e}"


def generate_content_with_fallback(
    api_key: str,
    prompt: str,
    response_schema: Type[BaseModel],
    images: Optional[List[bytes]] = None,
    preferred_model: Optional[str] = None,
    provider: Optional[str] = None,
    workspace_id: Optional[str] = None,
    system_prompt: Optional[str] = None,
    max_tokens: Optional[int] = None,
    allow_model_fallback: bool = False,
    gemini_cache_name: Optional[str] = None,
) -> str:
    """
    Main entry point for structured AI calls (Claude, Gemini / Tuned Gemini, or Custom Trained Model).
    The chosen model is pinned so every student in an exam is graded consistently.
    """
    images = images or []

    if provider == "Custom Model":
        return _call_custom_openai_endpoint(
            prompt=prompt,
            images=images,
            response_schema=response_schema,
            preferred_model=preferred_model,
            system_prompt=system_prompt,
            max_tokens=max_tokens or 8192,
        )

    if is_claude_key(api_key, provider):
        model = preferred_model or "claude-sonnet-4-6"
        if "gemini" in model.lower():
            model = "claude-sonnet-4-6"
        kwargs = {}
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        return _call_claude_multimodal(
            api_key=api_key,
            prompt=prompt,
            images=images,
            response_schema=response_schema,
            preferred_model=model,
            workspace_id=workspace_id,
            system_prompt=system_prompt,
            allow_model_fallback=allow_model_fallback,
            **kwargs,
        )

    model = preferred_model or "gemini-2.5-flash"
    if "claude" in model.lower():
        model = "gemini-2.5-flash"
    kwargs = {}
    if max_tokens:
        kwargs["max_tokens"] = max_tokens
    return _call_gemini_multimodal(
        api_key=api_key,
        prompt=prompt,
        images=images,
        response_schema=response_schema,
        preferred_model=model,
        system_prompt=system_prompt,
        allow_model_fallback=allow_model_fallback,
        gemini_cache_name=gemini_cache_name,
        **kwargs,
    )


def resolve_model_name(api_key: str, provider: Optional[str], preferred_model: Optional[str]) -> str:
    """Returns the exact model name that generate_content_with_fallback will use."""
    if provider == "Custom Model":
        cfg = _custom_model_cfg()
        return (preferred_model or cfg.get("custom_endpoint_model") or "custom-trained-model").strip()
    if is_claude_key(api_key, provider):
        m = preferred_model or "claude-sonnet-4-6"
        return "claude-sonnet-4-6" if "gemini" in m.lower() else m
    m = preferred_model or "gemini-2.5-flash"
    return "gemini-2.5-flash" if "claude" in m.lower() else m


def test_api_connection(
    api_key: str,
    model_name: Optional[str] = None,
    workspace_id: Optional[str] = None,
    provider: Optional[str] = None,
) -> Tuple[bool, str, List[str]]:
    """
    Tests whether the selected provider (Claude, Gemini, or Custom Model) is reachable.
    Returns: (is_success, status_message, list_of_available_models)
    """
    if provider == "Custom Model":
        cfg = _custom_model_cfg()
        m = (model_name or cfg.get("custom_endpoint_model") or "").strip()
        ok, msg = test_custom_endpoint(
            cfg.get("custom_endpoint_url", ""),
            m,
            (api_key or "").strip() or cfg.get("custom_endpoint_api_key", ""),
        )
        return ok, msg, ([m] if m else [])

    if not api_key or not api_key.strip():
        return False, "API key is empty.", []

    if is_claude_key(api_key, provider):
        client = _claude_client(api_key, workspace_id)
        remote_models = []
        try:
            remote_models = [m.id for m in client.models.list()]
        except Exception as e:
            err_s = str(e)
            if "anthropic-workspace-id" in err_s.lower() or ("workspace" in err_s.lower() and "header" in err_s.lower()):
                return False, f"Anthropic Workspace ID is required: {err_s}.", []
            if any(k in err_s.lower() for k in ["authentication_error", "401", "invalid x-api-key"]):
                return False, f"Invalid API Key: {err_s}", []
            _safe_log(f"[AI_CLIENT] test_api_connection models.list notice: {e}")

        chosen_model = model_name
        if not chosen_model or (chosen_model not in remote_models and remote_models):
            chosen_model = remote_models[0] if remote_models else "claude-sonnet-4-6"

        try:
            client.messages.create(
                model=chosen_model,
                max_tokens=10,
                messages=[{"role": "user", "content": "Respond with OK"}],
            )
            return True, f"Connected to Anthropic Claude! Model '{chosen_model}' responded successfully.", remote_models or CLAUDE_MODELS
        except Exception as e:
            err_s = str(e)
            if "anthropic-workspace-id" in err_s.lower() or ("workspace" in err_s.lower() and "header" in err_s.lower()):
                return False, f"Workspace ID required: {err_s}.", remote_models
            if any(k in err_s.lower() for k in ["credit balance", "balance is too low", "purchase credits", "plans & billing"]):
                return False, f"Credit balance is too low: {err_s}\nAdd API credits at https://console.anthropic.com/settings/plans", remote_models
            if "not_found_error" in err_s.lower() or "404" in err_s:
                available_str = ", ".join(remote_models) if remote_models else "None listed"
                return False, f"Model '{chosen_model}' is not accessible on your account (404 Not Found).\nAvailable models: {available_str}", remote_models
            return False, f"Connection failed: {err_s}", remote_models

    try:
        client = genai.Client(api_key=api_key.strip())
        models = get_available_models(api_key, provider="Google Gemini")
        is_gemini_m = model_name and ("gemini" in model_name or model_name.startswith("tunedModels/"))
        test_m = model_name if is_gemini_m else (models[0] if models else "gemini-2.5-flash")
        client.models.generate_content(
            model=test_m,
            contents="Respond with OK",
        )
        return True, f"Connected to Google Gemini! Model '{test_m}' responded successfully.", models
    except Exception as e:
        return False, f"Gemini connection failed: {e}", []
