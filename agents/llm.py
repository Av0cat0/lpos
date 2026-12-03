"""Local LLM through Ollama (no API key, no credits): one prompt in, one JSON answer out.

    OLLAMA_HOST   default http://localhost:11434
    OLLAMA_MODEL  default qwen3:14b   (any pulled model; qwen3:8b is faster)
Read from the environment or a .env file in the project. ask() returns (None, tokens) on any failure so an
agent simply treats it as "not found". Uses requests only, like the rest of the project.
"""
import json
import os
from pathlib import Path

import requests

DEFAULT_HOST, DEFAULT_MODEL = "http://localhost:11434", "qwen3:14b"
NUM_CTX = 8192
TIMEOUT = 300  # seconds; a 14B model on CPU can be slow


def load_env():
    env = Path(__file__).resolve().parent.parent / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            k, sep, v = line.partition("=")
            if sep and not k.strip().startswith("#") and v.strip():
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def settings(model=None):
    load_env()
    return os.environ.get("OLLAMA_HOST", DEFAULT_HOST).rstrip("/"), model or os.environ.get("OLLAMA_MODEL", DEFAULT_MODEL)


class LLM:
    def __init__(self, model=None):
        self.host, self.model = settings(model)
        self.calls = 0
        self.tokens = 0

    @staticmethod
    def available(model=None):
        """(ok, message): the Ollama server answers and the model is pulled."""
        host, model = settings(model)
        try:
            names = {m["name"] for m in requests.get(f"{host}/api/tags", timeout=5).json().get("models", [])}
        except (requests.RequestException, ValueError):
            return False, f"Ollama is not reachable at {host} (start it with: ollama serve)"
        if model not in names and f"{model}:latest" not in names:
            return False, f"model '{model}' is not pulled (ollama pull {model}); have: {', '.join(sorted(names)) or 'none'}"
        return True, f"{model} at {host}"

    def ask(self, system, user):
        """Returns (dict | None, tokens_used)."""
        body = {
            "model": self.model, "stream": False, "format": "json", "think": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"temperature": 0, "num_ctx": NUM_CTX},
        }
        try:
            r = requests.post(f"{self.host}/api/chat", json=body, timeout=TIMEOUT)
            r.raise_for_status()
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            print(f"  LLM error: {type(e).__name__}: {e}", flush=True)
            return None, 0
        self.calls += 1
        used = data.get("prompt_eval_count", 0) + data.get("eval_count", 0)
        self.tokens += used
        return _parse_json(data.get("message", {}).get("content", "")), used


def _parse_json(text):
    """The last {...} object in the text (a model may add a sentence or a code fence around it)."""
    end = text.rfind("}")
    while end != -1:
        start = text.rfind("{", 0, end)
        while start != -1:
            try:
                obj = json.loads(text[start:end + 1])
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                pass
            start = text.rfind("{", 0, start)
        end = text.rfind("}", 0, end)
    return None
