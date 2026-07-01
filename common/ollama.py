"""The one Ollama HTTP client (spec 12, R2).

Single source of truth for reaching Ollama: host resolution, the chat call (stdlib urllib,
JSON-mode), model listing, and the model→context-window map. `edge/slm.py` and
`central/llm.py` consume this instead of each re-implementing the HTTP call. Pure stdlib.
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request

# Base-model -> context window (tokens), mirroring context_window/cv_export.py so the
# Context Visualizer bar is sized correctly. Keyed by the model name with the tag stripped.
CONTEXT_WINDOWS: dict[str, int] = {
    "llama3.2": 131_072,
    "llama3.1": 131_072,
    "llama3": 8_192,
    "qwen2.5": 32_768,
    "qwen2.5max": 32_768,
    "qwen2.5-coder": 32_768,
    "mistral": 32_768,
    "phi3": 131_072,
    "phi3.5": 131_072,
    "gemma2": 8_192,
    "gemma3": 131_072,
    "glm-4.7-flash": 131_072,
    "gpt-oss": 131_072,
}
DEFAULT_CONTEXT_WINDOW = 8_192

# Errors that mean "Ollama didn't give us a usable reply" — callers fall back on these.
CALL_ERRORS = (urllib.error.URLError, OSError, KeyError, ValueError)


def default_host() -> str:
    """Resolve the Ollama base URL: env → WSL gateway (Windows host) → localhost.

    On WSL2, Ollama typically runs on the Windows host, reachable at the WSL gateway IP,
    not ``localhost``. We autodetect it from the default route (see the ``ollama-wsl`` skill)
    so the common case needs no config.
    """
    env = os.environ.get("OLLAMA_HOST")
    if env:
        return env if env.startswith("http") else f"http://{env}"
    try:  # WSL gateway == Windows host IP
        out = subprocess.run(
            ["ip", "route", "show", "default"], capture_output=True, text=True, timeout=2
        ).stdout.split()
        if "via" in out:
            return f"http://{out[out.index('via') + 1]}:11434"
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return "http://localhost:11434"


def context_window_for(model: str) -> int:
    return CONTEXT_WINDOWS.get(model.split(":", 1)[0], DEFAULT_CONTEXT_WINDOW)


def list_models(host: str | None = None, timeout: float = 3.0) -> list[str]:
    """Model names available in the target Ollama install (`/api/tags`); [] if unreachable."""
    host = host or default_host()
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return sorted(m["name"] for m in data.get("models", []))
    except (urllib.error.URLError, OSError, ValueError, KeyError):
        return []


def chat(host: str, model: str, messages: list[dict], timeout: float,
         force_json: bool = True) -> str:
    """One JSON-mode chat completion; returns the assistant message content (raw string).

    Raises on transport/parse failure (see ``CALL_ERRORS``) — callers decide whether to
    retry or fall back.
    """
    payload = {"model": model, "messages": messages, "stream": False,
               "options": {"temperature": 0}}
    if force_json:
        payload["format"] = "json"
    req = urllib.request.Request(
        f"{host}/api/chat", data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))["message"]["content"]
