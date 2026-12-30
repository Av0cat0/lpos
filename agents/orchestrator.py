"""Orchestrates the address-enrichment agents.

    python -m agents.orchestrator [--agent city|partial_address|city_only|links] [--limit N] [--seed N] [--dry-run] [--no-llm] [--model M]

Pools every agent's open cases, draws a random sample of at most MAX_CASES (200) across all of them, and runs each
case: code first; if code cannot, code searches the web and Claude (the local `claude` CLI) reads the sources
(agent instructions live in agents/definitions/*.md); otherwise the row goes to fact_problematic_location (location
agents) and the unresolved list. Ends by writing the report of unresolved items to data/reports/.
"""
import argparse
import random
from collections import Counter

from agents import geo, report, store
from agents.address_agents import CityOnlyAgent, PartialAddressAgent
from agents.base import Ctx
from agents.city_agent import CityAgent
from agents.llm import LLM, ClaudeUnavailable as LLMUnavailable
from agents.links_agent import LinksAgent
from db import connect, load_cache, save_cache

MAX_CASES = 200  # hard cap on cases per run, whatever --limit says
AGENTS = {a.name: a for a in (CityAgent(), PartialAddressAgent(), CityOnlyAgent(), LinksAgent())}


def next_agent(row):
    """After the city agent fills a city, which address agent continues the same case."""
    return AGENTS["partial_address"] if row and row["street_name"] else AGENTS["city_only"]


def city_scope(con, city):
    """{agent target_type: ids} restricted to one city (the city agent is out: its rows have no city)."""
    loc = {r[0] for r in con.execute("""SELECT l.location_id FROM dim_company_location l JOIN dim_city c ON c.city_id = l.city_id
                                        WHERE l.is_active = 1 AND c.city_name = ?""", (city,))}
    comp = {r[0] for r in con.execute("""SELECT DISTINCT l.company_id FROM dim_company_location l JOIN dim_city c ON c.city_id = l.city_id
                                         WHERE l.is_active = 1 AND c.city_name = ?""", (city,))}
    return {"location": loc, "company": comp}


def draw_cases(con, only, limit, seed, city=None):
    """Random sample of (agent_name, target_id) across the pools of all (or one) agents."""
    scope = city_scope(con, city) if city else None
    pool = [(a.name, i) for a in AGENTS.values() if only in (None, a.name) and not (scope and a.name == "city")
            for i in a.candidates(con) if scope is None or i in scope[a.target_type]]
    print("Pool: " + ", ".join(f"{n}={c}" for n, c in sorted(Counter(n for n, _ in pool).items())) + f" (total {len(pool)})")
    return random.Random(seed).sample(pool, min(limit, MAX_CASES, len(pool)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--agent", choices=list(AGENTS))
    ap.add_argument("--limit", type=int, default=MAX_CASES)
    ap.add_argument("--seed", type=int)
    ap.add_argument("--city", help="only cases of companies located in this city, e.g. 'תל אביב-יפו'")
    ap.add_argument("--dry-run", action="store_true", help="print the sampled cases only; no agents run, no changes")
    ap.add_argument("--no-llm", action="store_true", help="code-only run")
    ap.add_argument("--model", help="Claude model alias or name, e.g. haiku, sonnet, opus (default: CLAUDE_MODEL or sonnet)")
    args = ap.parse_args()

    con = connect()
    cases = draw_cases(con, args.agent, args.limit, args.seed, args.city)
    print(f"Sampled {len(cases)} cases: {dict(Counter(n for n, _ in cases))}")
    if args.dry_run:
        for name, tid in cases:
            print(f"  {name:16s} {AGENTS[name].target_type} {tid}")
        return

    llm = None
    if not args.no_llm:
        ok, msg = LLM.available(args.model)
        if ok:
            llm = LLM(args.model)
            print(f"LLM: {msg}")
        else:
            print(f"WARNING: {msg}\nCode-only run; cases needing the LLM are left for a later run")
    with con:
        run_id = con.execute("INSERT INTO fact_etl_run (run_type, started_at, run_status) VALUES ('address_agents', ?, 'running')",
                             (store.now(),)).lastrowid
    cache = load_cache(con)
    ctx = Ctx(con, run_id, llm, cache)
    status = "success"
    try:
        for n, (name, tid) in enumerate(cases, 1):
            agent = AGENTS[name]
            res = agent.run_case(ctx, tid)
            label = name
            if res.status == "handoff":  # city found: the same case continues with an address agent
                label = f"{name}>"
                nxt = next_agent(store.load_location(con, tid))
                res = nxt.run_case(ctx, tid)
                label += nxt.name
            ctx.stats[f"{label}:{res.status}"] += 1
            print(f"[{n}/{len(cases)}] {label} #{tid}: {res.status} {res.detail}", flush=True)
            if n % 25 == 0:
                save_cache(con, cache)
    except LLMUnavailable as e:  # Claude went away mid-run: stop here, what was done is kept, the rest is drawn again next time
        status = "failed"
        print(f"\nSTOPPED: {e}", flush=True)
    except BaseException:
        status = "failed"
        raise
    finally:
        save_cache(con, cache)
        fixed = sum(v for k, v in ctx.stats.items() if k.endswith(":fixed") and not k.startswith("links"))
        links = sum(v for k, v in ctx.stats.items() if k.startswith("links") and k.endswith(":fixed"))
        note = f"{len(cases)} cases; " + ", ".join(f"{k}={v}" for k, v in sorted(ctx.stats.items()))
        if llm:
            note += f"; llm calls={llm.calls} tokens={llm.tokens} api_list_price=${llm.cost:.2f}"
        with con:
            con.execute("""UPDATE fact_etl_run SET finished_at = ?, run_status = ?, locations_updated = ?, companies_updated = ?, note = ?
                           WHERE run_id = ?""", (store.now(), status, fixed, links, note[:1000], run_id))
        print("\n" + note)
    out = report.write_report(con)
    print(f"Report: {out[0]} ({out[2]} items)" if out else "Nothing unresolved to report.")


if __name__ == "__main__":
    main()
