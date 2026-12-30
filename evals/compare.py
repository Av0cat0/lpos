"""The pull request gate: python evals/compare.py head.json base.json

Blocks (exit 1) when the new code gets fewer answers right than main on any set. Equal or better passes.
A set that main cannot be scored on (it does not have the code yet) has no baseline and passes.
"""
import json
import sys


def compare(head, base):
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
        else:
            delta = h["correct"] - b["correct"]
            lines.append(f"ok    {name}: {h['correct']}/{h['total']} right, main gets {b['correct']}" + (f" (+{delta})" if delta else ""))
    return ok, lines


def main():
    head, base = (json.load(open(p, encoding="utf-8")) for p in sys.argv[1:3])
    ok, lines = compare(head, base)
    print("\n".join(lines))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
