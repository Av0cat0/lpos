"""Score the matching code on the hand-checked sets in this folder (the answers are ground truth, not what the code says).

    python evals/score.py                 # score the code in this checkout
    python evals/score.py --code ../base  # score another checkout's code (main) on THESE answers: the pull request gate
    python evals/score.py --json          # machine-readable, for evals/compare.py
    python evals/score.py --wrong         # list the cases the code gets wrong

Sets:
    names.csv     kind (company|street), a, b, same        do two names (Hebrew/English) refer to the same company / street?
    cv_match.csv  cv_line, requirement, shows_it           does this CV line show that job requirement?
The sets favour hard cases on purpose, so the score is lower than what you see in the app.
An agent must not change an answer to make its own change pass: a corrected answer is the owner's decision.
"""
import argparse
import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def _rows(name):
    with open(HERE / name, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _names(n):
    out = []
    for r in _rows("names.csv"):
        key = n.skeleton_key if r["kind"] == "company" else n.street_skeleton
        got = int(key(r["a"]) == key(r["b"]))
        out.append((got == int(r["same"]), f"{r['kind']}: {r['a']!r} vs {r['b']!r} -> said {'same' if got else 'different'}, truth {'same' if int(r['same']) else 'different'}"))
    return out


def _cv_match(cv):
    out = []
    for r in _rows("cv_match.csv"):
        got = int(bool(cv.term_regex(r["requirement"]).search(r["cv_line"])))
        out.append((got == int(r["shows_it"]), f"{r['cv_line']!r} / {r['requirement']!r} -> said {'shows' if got else 'does not show'}, truth {'shows' if int(r['shows_it']) else 'does not'}"))
    return out


SETS = {"names": ("names", _names), "cv_match": ("cv", _cv_match)}


_CODE_MODULES = ("names", "cv", "claude_cli")


def score(code_dir=None):
    """{set: {correct, total, wrong: [...]}} for the code in `code_dir` (default: the modules already importable, i.e. this
    checkout). A set whose code can't be imported there (an older checkout without the module) is {"error": "..."} and is
    not compared."""
    saved = {}
    if code_dir:  # another checkout: load ITS modules, then put ours back
        saved = {m: sys.modules.pop(m) for m in _CODE_MODULES if m in sys.modules}
        sys.path.insert(0, str(Path(code_dir).resolve()))
    try:
        result = {}
        for name, (module, fn) in SETS.items():
            try:
                result_set = fn(__import__(module))
            except Exception as e:  # noqa: BLE001 - any failure of the other checkout just means "no baseline"
                result[name] = {"error": f"{type(e).__name__}: {e}"}
                continue
            result[name] = {"correct": sum(ok for ok, _ in result_set), "total": len(result_set), "wrong": [msg for ok, msg in result_set if not ok]}
        return result
    finally:
        if code_dir:
            sys.path.pop(0)
            for m in _CODE_MODULES:
                sys.modules.pop(m, None)
            sys.modules.update(saved)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--code", help="score the code in this folder instead of this checkout")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--wrong", action="store_true", help="list the cases that are wrong")
    args = ap.parse_args()
    if not args.code:
        sys.path.insert(0, str(ROOT))  # this checkout's code; with --code ONLY that folder may supply it, never a silent fallback
    res = score(args.code)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return
    for name, r in res.items():
        if "error" in r:
            print(f"{name:10s} not scored: {r['error']}")
            continue
        print(f"{name:10s} {r['correct']:3d} / {r['total']:3d} right ({100 * r['correct'] / r['total']:.0f}%)")
        if args.wrong:
            for w in r["wrong"]:
                print("    wrong:", w)


if __name__ == "__main__":
    main()
