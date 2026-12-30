<!-- The process is in SDLC.md. Delete the lines that do not apply. -->

Closes #

## What changed and why

## Spec (for anything larger than a small fix; the owner approves it before code is written)
- Goal:
- Out of scope:
- How we will know it works:

## How it was checked
- [ ] `python -m pytest -q` and `python -m ruff check .`
- [ ] Matching, CV or advice rules changed: `python evals/score.py` before -> after:
- [ ] Visible change: opened `/` and `/cv` on another port with a copy of the database
- [ ] A bug fix started with a test that failed

## What was NOT checked

## Touches an outside source, the database, a workflow, a skill, a hook or an eval answer?
<!-- A new outside source goes into tests/test_faults.py. An eval answer is only changed by the owner's decision: say which and why. -->
- [ ] README "AI harness and toolkit" updated if a skill, agent, hook, workflow or eval changed

<!-- The `review` check is set by `python tools/review_pr.py <number>` on the owner's computer; every new commit needs its own review. -->
