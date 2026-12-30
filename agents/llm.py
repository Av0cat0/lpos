"""The model the agents use: Claude, through the local `claude` CLI (see claude_cli.py). One prompt in, one JSON answer out.

    CLAUDE_BIN / CLAUDE_MODEL / CLAUDE_TIMEOUT   see claude_cli.py (model default: sonnet; `--model haiku` is cheaper)
WHAT THE AGENTS PUT IN THE PROMPT (the company name and the public web pages found for it) IS SENT TO ANTHROPIC.

ask() returns (None, tokens) when one answer is unusable or late, so the agent treats that case as "not found". When
Claude itself can't be used (CLI missing, signed out, quota reached) it raises claude_cli.ClaudeUnavailable instead,
so a run stops cleanly rather than recording every remaining case as a failure.
"""
import json

import claude_cli
from claude_cli import ClaudeUnavailable, ClaudeTimeout, load_env  # noqa: F401  (re-exported for the agents)


class LLM:
    def __init__(self, model=None):
        _, self.model, _ = claude_cli.settings(model)
        self.calls = 0
        self.tokens = 0
        self.cost = 0.0  # USD at API list prices, as estimated by the CLI (not a charge on a subscription)

    @staticmethod
    def available(model=None):
        """(ok, message): the CLI is installed, signed in and answers. Costs one tiny request."""
        _, model, _ = claude_cli.settings(model)
        try:
            claude_cli.ask("Reply with JSON only.", 'Reply with {"ok": true}', model=model, timeout=90)
        except ClaudeUnavailable as e:
            return False, str(e)
        return True, f"Claude ({model}) through the local claude CLI"

    def ask(self, system, user):
        """Returns (dict | None, tokens_used)."""
        try:
            reply = claude_cli.ask(system, user, model=self.model)
        except ClaudeTimeout as e:
            print(f"  LLM error: {e}", flush=True)
            return None, 0
        self.calls += 1
        self.tokens += reply.tokens
        self.cost += reply.cost
        return _parse_json(reply.text), reply.tokens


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
