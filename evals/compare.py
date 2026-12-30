"""The pull request gate: python evals/compare.py head.json base.json [--allow-swaps]

Blocks (exit 1) when, on any set, the new code gets fewer answers right than main, OR gets wrong a case that main got right
(a swap: fixing two cases while breaking two others keeps the total and still hides a regression). Otherwise it passes.
--allow-swaps (CI passes it only when the OWNER has put the label `eval-regression-accepted` on the pull request) lets a net
improvement break a named case; the total can still never go down.
A set that main cannot be scored on (it does not have the code yet) has no baseline and passes.
"""
import json
import sys


def _case(message):
    """The case a `wrong` entry of evals/score.py is about (the text before the answers that were given)."""
    return message.split(" -> said")[0]


def compare(head, base, allow_swaps=False):
    """(ok, lines) for two results of evals/score.py."""
    ok, lines = True, []
    for name, h in head.items():
        b = base.get(name, {})
        if "error" in h:
            ok = False
            lines.append(f"FAIL  {name}: the new code cannot be scored: {h['error']}")
        elif "error" in b or not b:
            lines.append(f"new   {name}: {h['correct']}/{h['total']} right (no baseline on main)")
        elif h["correct"] < b["correct"]:
            ok = False
            lines.append(f"FAIL  {name}: {h['correct']}/{h['total']} right, main gets {b['correct']}")
        elif (broken := [w for w in h.get("wrong", []) if _case(w) not in {_case(x) for x in b.get("wrong", [])}]) and not allow_swaps:
            ok = False
            lines.append(f"FAIL  {name}: {len(broken)} case(s) main gets right are now wrong (total {h['correct']}/{h['total']}, main {b['correct']}):")
            lines += [f"        {w}" for w in broken[:10]]
            lines.append("      (the owner can accept this with the label `eval-regression-accepted`)")
        else:
            delta = h["correct"] - b["correct"]
            lines.append(f"ok    {name}: {h['correct']}/{h['total']} right, main gets {b['correct']}" + (f" (+{delta})" if delta else ""))
    return ok, lines


def main():
    paths = [a for a in sys.argv[1:] if not a.startswith("--")]
    head, base = (json.load(open(p, encoding="utf-8")) for p in paths[:2])
    ok, lines = compare(head, base, allow_swaps="--allow-swaps" in sys.argv)
    print("\n".join(lines))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
