"""Loads an agent definition from agents/definitions/<name>.md.

File layout (also valid as a Claude Code subagent file):
    ---
    name: ...
    description: ...
    ---
    <system prompt: everything before the first '## ' heading>
    ## Search queries      one query per line; '[tag] ' prefix = only when that field is missing
    ## Task                the user prompt for one case
Placeholders are written {{name}}; unknown ones render as an empty string.
"""
import re
from functools import lru_cache
from pathlib import Path

DEF_DIR = Path(__file__).resolve().parent / "definitions"


def render(template, values):
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(values.get(m.group(1)) or ""), template)


class Spec:
    def __init__(self, meta, system, queries, task):
        self.meta, self.system, self._queries, self._task = meta, system, queries, task
        self.name, self.description = meta.get("name", ""), meta.get("description", "")

    def queries(self, values):
        """Rendered search queries for one case. `values['wanted']` (list) enables '[tag] ' lines."""
        out = []
        for line in self._queries:
            m = re.match(r"^\[(\w+)\]\s*(.*)$", line)
            if m and m.group(1) not in values.get("wanted", ()):
                continue
            q = re.sub(r"\s+", " ", render(m.group(2) if m else line, values)).strip()
            if q and q not in out:
                out.append(q)
        return out

    def task(self, values):
        return render(self._task, values).strip()


@lru_cache(maxsize=None)
def load(name):
    text = (DEF_DIR / f"{name}.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if not m:
        raise ValueError(f"{name}.md: missing --- front matter ---")
    meta = {k.strip(): v.strip() for k, _, v in (ln.partition(":") for ln in m.group(1).splitlines() if ":" in ln)}
    parts = re.split(r"^## (.+)$", m.group(2), flags=re.M)
    sections = {parts[i].strip().lower(): parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)}
    if "task" not in sections or "search queries" not in sections:
        raise ValueError(f"{name}.md: needs '## Search queries' and '## Task' sections")
    queries = [ln.strip() for ln in sections["search queries"].splitlines() if ln.strip()]
    return Spec(meta, parts[0].strip(), queries, sections["task"])
