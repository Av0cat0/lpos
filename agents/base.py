"""BaseAgent: the code-first, LLM-second, escalate-last flow shared by all agents."""
import re
from collections import Counter

from agents import search, spec as spec_mod, store, web
from agents.llm import ClaudeUnavailable as LLMUnavailable

MIN_CONFIDENCE = 0.7  # LLM answers below this are rejected


class Result:
    """status: 'fixed' (done), 'handoff' (partly done, another agent continues), 'fail'."""

    def __init__(self, status, detail="", data=None, tokens=0):
        self.status, self.detail, self.data, self.tokens = status, detail, data or {}, tokens


class Ctx:
    """Everything an agent needs for one run."""

    def __init__(self, con, run_id, llm, cache):
        self.con, self.run_id, self.llm, self.cache = con, run_id, llm, cache
        self.stats = Counter()


def confident(answer, evidence=None):
    """The validation gate every LLM answer passes first: found, confident enough, and citing a real source.

    With `evidence`, at least one cited URL must be one of the sources the model was shown (no invented citations).
    """
    if not answer or not answer.get("found"):
        return False
    try:
        conf = float(answer.get("confidence", 0))
    except (TypeError, ValueError):
        return False
    urls = answer.get("source_urls")
    if conf < MIN_CONFIDENCE or not isinstance(urls, list) or not urls:
        return False
    return evidence is None or any(u in evidence.urls for u in urls)


def case_vars(row, **extra):
    """Placeholder values for an agent definition's queries and task, from a location/company row."""
    site = row.get("website_url")
    if web.is_directory(site):  # a directory profile is not the company's website
        site = None
    host = re.sub(r"^https?://(www\.)?", "", site or "").split("/")[0]
    return {"name": row.get("name"), "description": (row.get("description") or "none")[:300], "website": site or "none", "website_host": host,
            "city": row.get("city"), "street": row.get("street_name"), "house_number": row.get("house_number") or "unknown", **extra}


class BaseAgent:
    name = ""
    target_type = "location"  # or 'company'
    escalate_to_problematic = True  # location agents; the links agent only reports

    # ---- to implement
    def select_ids(self, con):
        raise NotImplementedError

    def load(self, con, target_id):
        raise NotImplementedError

    def try_code(self, ctx, row):
        """Deterministic attempt. Return Result, or None when the code step does not apply."""
        return None

    def try_llm(self, ctx, row):
        """LLM attempt (see research()). Return Result."""
        return None

    def research(self, ctx, values):
        """Code searches the web per this agent's definition (agents/definitions/<name>.md); the model reads the
        numbered sources and answers in JSON. Returns (answer | None, evidence, tokens)."""
        spec = spec_mod.load(self.name)
        ev = search.gather(spec.queries(values), own_host=values.get("website_host"))
        if not ev.sources:
            return None, ev, 0
        ans, tokens = ctx.llm.ask(spec.system, ev.prompt_block() + "\n\n" + spec.task(values))
        return ans, ev, tokens

    def apply(self, ctx, row, result):
        raise NotImplementedError

    def missing(self, row):
        """What is missing, as a list of short labels, for the unresolved/problematic record."""
        raise NotImplementedError

    # ---- shared flow
    def candidates(self, con):
        """Case ids not attempted recently (so repeated runs move on to new cases)."""
        skip = store.recently_attempted(con, self.name, self.target_type)
        return [i for i in self.select_ids(con) if i not in skip]

    def run_case(self, ctx, target_id):
        """Returns the final Result: 'fixed', 'handoff', 'fail', or 'skip' (nothing recorded)."""
        row = self.load(ctx.con, target_id)
        if not row:
            return Result("skip", "row no longer eligible")
        trail = []
        for method in ("code", "llm"):
            if method == "llm" and ctx.llm is None:
                # Without an LLM the case is not really failed: leave no trace so it is drawn again later.
                return Result("skip", "LLM unavailable (claude CLI missing or not signed in)")
            try:
                res = (self.try_code if method == "code" else self.try_llm)(ctx, row)
                if res is not None and res.status in ("fixed", "handoff"):
                    with ctx.con:
                        self.apply(ctx, row, res)
                        for t in trail:
                            store.log_attempt(ctx.con, ctx.run_id, self.name, self.target_type, target_id, t["method"], "fail", t["detail"], t["tokens"])
                        store.log_attempt(ctx.con, ctx.run_id, self.name, self.target_type, target_id, method, res.status, res.detail, res.tokens)
                    return res
            except LLMUnavailable:
                raise  # Claude itself is down: the run stops, this case is not recorded as failed
            except Exception as e:  # one bad case must not stop the run
                res = Result("fail", f"{type(e).__name__}: {e}")
            if res is not None and res.status == "skip":  # transient (e.g. search down): not a failure, no problematic row
                with ctx.con:
                    store.log_attempt(ctx.con, ctx.run_id, self.name, self.target_type, target_id, method, "skip", res.detail)
                return res
            if res is not None:
                trail.append({"method": method, "outcome": res.status, "detail": res.detail, "tokens": res.tokens})
        return self._escalate(ctx, row, trail)

    def _escalate(self, ctx, row, trail):
        reason = "; ".join(f"{t['method']}: {t['detail']}" for t in trail)[:500] or "no method succeeded"
        with ctx.con:
            for t in trail:
                store.log_attempt(ctx.con, ctx.run_id, self.name, self.target_type, row.get("location_id") or row["company_id"],
                                  t["method"], "fail", t["detail"], t["tokens"])
            if self.escalate_to_problematic:
                store.add_problematic(ctx.con, row["location_id"], row["company_id"], self.name, reason, trail)
            for m in self.missing(row):
                store.add_unresolved(ctx.con, ctx.run_id, self.name, row["company_id"], row.get("location_id"), m, reason)
        return Result("fail", reason)
