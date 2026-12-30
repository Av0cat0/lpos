"""The local `claude` CLI (Claude Code) as a one-shot model: one prompt in, one answer out. Shared by the CV tailor and
the address agents, so there is a single place that decides how Claude is called.

    CLAUDE_BIN      default claude    command, or full path of the CLI
    CLAUDE_MODEL    default sonnet    an alias (sonnet, opus, haiku) or a full model name
    CLAUDE_TIMEOUT  default 300       seconds to wait for one answer
Read from the environment or a .env file in the project.

Every call goes through `claude -p` and is sandboxed: no tools, no skills, no MCP servers, no saved session, no user or
project settings, and it runs in an empty temporary folder, so nothing of this project reaches the prompt and the model
can only answer with text. WHAT YOU PASS IN IS SENT TO ANTHROPIC.
"""
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from collections import namedtuple
from pathlib import Path

DEFAULT_BIN, DEFAULT_MODEL, DEFAULT_TIMEOUT = "claude", "sonnet", 300

# data: the structured answer when a schema was given. cost: the CLI's API-list-price ESTIMATE in USD for these tokens;
# on a Claude subscription nothing is charged per call, the tokens count against the plan's usage limits instead.
Reply = namedtuple("Reply", "text data tokens cost")


class ClaudeUnavailable(Exception):
    """Claude can't be used right now (not installed, signed out, quota reached...). The message is shown as is."""


class ClaudeTimeout(ClaudeUnavailable):
    """One call took too long. Unlike the others this says nothing about the next call."""


def load_env():
    env = Path(__file__).resolve().parent / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            k, sep, v = line.partition("=")
            if sep and not k.strip().startswith("#") and v.strip():
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def settings(model=None):
    """(command, model, timeout seconds)."""
    load_env()
    return (os.environ.get("CLAUDE_BIN", DEFAULT_BIN), model or os.environ.get("CLAUDE_MODEL", DEFAULT_MODEL),
            int(os.environ.get("CLAUDE_TIMEOUT", DEFAULT_TIMEOUT)))


def _number(v, kind):
    """Bookkeeping numbers from the CLI's JSON: a surprising value counts as 0, it must never break a call."""
    try:
        n = kind(v or 0)
    except (TypeError, ValueError, OverflowError):  # OverflowError: the JSON parser accepts Infinity
        return kind(0)
    return n if math.isfinite(n) and n >= 0 else kind(0)  # NaN, infinite and negative values would poison any total


def ask(system, user, schema=None, model=None, timeout=None):
    """Send one prompt to Claude. Returns a Reply; raises ClaudeUnavailable (ClaudeTimeout for a slow call)."""
    binary, model, default_timeout = settings(model)
    timeout = timeout or default_timeout
    exe = shutil.which(binary)
    if not exe:
        raise ClaudeUnavailable("The `claude` command wasn't found. Install Claude Code and sign in (run `claude` once), "
                                "or set CLAUDE_BIN to its full path.")
    cmd = [exe, "-p", "--output-format", "json", "--system-prompt", system, "--tools", "", "--disable-slash-commands",
           "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config", "--model", model]
    if schema:
        cmd += ["--json-schema", json.dumps(schema)]
    try:
        with tempfile.TemporaryDirectory() as empty:
            r = subprocess.run(cmd, input=user, capture_output=True, text=True, encoding="utf-8", timeout=timeout, cwd=empty)
    except subprocess.TimeoutExpired:
        raise ClaudeTimeout(f"Claude took longer than {timeout} seconds to answer. Try again, or set CLAUDE_TIMEOUT higher.") from None
    except OSError as e:
        raise ClaudeUnavailable(f"Couldn't run the `claude` command: {e}") from e
    try:
        out = json.loads(r.stdout)
    except ValueError:
        out = None
    if r.returncode != 0 or not isinstance(out, dict) or out.get("is_error"):
        detail = (out.get("result") if isinstance(out, dict) else "") or r.stderr or r.stdout
        detail = " ".join(str(detail).split())[:200]
        hint = " Run `claude` in a terminal to sign in." if re.search(r"(?i)log(?:ged)?[ -]?in|sign(?:ed)?[ -]?in|auth|api key|credential|401", detail) else ""
        raise ClaudeUnavailable(f"Claude returned an error: {detail or 'exit code ' + str(r.returncode)}.{hint}")
    u = out.get("usage")
    u = u if isinstance(u, dict) else {}
    tokens = sum(_number(u.get(k), int) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))
    data = out.get("structured_output")
    return Reply(str(out.get("result") or ""), data if isinstance(data, dict) else None, tokens, _number(out.get("total_cost_usd"), float))
