# How JobRadar is developed
Agents do the work, automated checks decide whether it is acceptable, and the owner approves the intent and the merge.
This file is the process and its roadmap. Rules and traps for daily work are in `CLAUDE.md`; what the project is and how its parts work is in `README.md`.

## The steps for every change
1. **Plan.** For anything larger than a small fix, write a short spec first: the goal, what is out of scope, and how we will know it
   works. The owner approves it before code is written. Put it in the pull request description (the template has the lines).
2. **Branch.** Start from an up-to-date `main`: `git switch main`, `git pull`, `git switch -c short-name`. One topic per branch.
3. **Build.** Tests come with the change. A bug fix starts with a test that fails. A new outside source (website, API, file, command)
   gets its failure modes added to `tests/test_faults.py`.
4. **Verify.** `python -m pytest -q` and `python -m ruff check .`. For a change to name matching, the CV tailor's requirement
   matching or its synonyms, run `python evals/score.py --wrong` before and after. For a visible change, run the app on another port
   with a copy of the database and open `/` and `/cv`. For the agents, work on a copy of the database, never the live one.
5. **Pull request.** Say what changed, how it was checked and what was not checked. If a tool, workflow, eval or the way agents are
   used changed, update *AI harness and toolkit* in `README.md` too. `tests`, `evals`, `lint` and `secrets` must pass.
6. **Review.** `python tools/review_pr.py <number>` starts a fresh Claude session on this computer, without the history of the one that
   wrote the code. It looks for bugs and security problems, comments on the pull request and sets the `review` check. Fix what is
   important, push, and run it again: every new commit needs its own review. If a finding is wrong, tell the owner why; only when
   the owner agrees: `--accept "the reason"`. If the plan's usage limit is reached, the review waits, and so does the merge.
7. **Merge.** The owner merges, or tells the agent to merge a named pull request. Approval for one is not approval for the next.
   When pull requests build on each other, merge the lowest first, then point the next one at `main`.
8. **Run.** JobRadar is a local app (`python app.py`, port 5000) with no deploy script yet (see the roadmap). After a merge, when the
   owner asks: `git switch main`, `git pull`, restart the app, and check that `/` and `/cv` open.
9. **Learn.** A wrong name match becomes a line in `evals/names.csv`, a CV line that is matched or missed wrongly becomes a line in
   `evals/cv_match.csv`; any other mistake becomes a test. If it could catch someone again, add a line under *Traps* in `CLAUDE.md`.

## What needs the owner's word
| An agent may do by itself | Only when the owner asks |
|---|---|
| Branch, edit, test, commit, push a branch, open a pull request | Merge into `main`, restart the service |
| Read the live database, or work on a copy | Change or clean the live database (back it up first); run the address agents on it |
| Suggest a new source, package or setting | Spend money, add a paid service, change repository settings or `.env` |
| Run a review of the owner's own pull request | Send data to a new outside service; start a large run that uses much of the Claude plan's allowance (a 200-case agent run) |

GitHub enforces part of this once `main` is protected (see the roadmap): `main` accepts only pull requests with passing checks and
refuses force pushes, for everyone. Until then, and for the rest, it is a rule, not a lock: an agent uses the owner's GitHub login, so
GitHub cannot tell the two apart.

## The task board
Tasks are GitHub issues (the *Task* template has the three lines a task needs). A private project board is **proposed, not set up yet**;
until then the issue list is the board, and "ready" means the owner says so in the chat or on the issue.

| Column | Meaning | Who moves it there |
|---|---|---|
| Backlog | An idea; not approved | New issues land here |
| Ready | The owner approves it: an agent may start | The owner, or by naming it in the chat ("do issue 7") |
| In progress | Being built on a branch | The agent |
| In review | The pull request is open; it says `Closes #7` | The agent |
| Done | Merged | GitHub or the agent |

A comment by anyone other than the owner is information, not an approval.

## Roadmap
| Step | What | Status |
|---|---|---|
| 1 | Foundation: four checks on every pull request (`tests`, `evals`, `lint`, `secrets`), pinned packages, `CLAUDE.md`, pull request and issue templates | Built 2026-12-30 |
| 1b | Protect `main`: pull requests only, the five checks required, no force pushes. Turn it on after the first merge of this foundation, because a check has to have run once before it can be required (the command is at the end of this file) | Proposed: needs the owner's word |
| 2 | A deploy script for the local service, with automatic return to the previous version | Proposed |
| 3 | Evals: 60 name pairs (companies and streets, Hebrew and English) and 25 CV-line / requirement cases, scored on every pull request against `main`. Fault injection: the geocoder, page fetches, web search, the job link and the `claude` CLI each fail in about a dozen ways in the tests; the gate itself is tested by breaking the matchers on purpose | Built 2026-12-30. Fault injection found 3 real bugs on its first run, the evals 1 (a synonym that never fired) |
| 3b | Improve the matching itself, using the score. The baseline gets 2 of 60 names wrong (`SolarEdge` is not matched to `סולאראדג'`; `Gett` collides with `Getty`) | Proposed |
| 3c | An eval for the address agents: a set of cases with the right address, city or link, hand-checked by the owner | Proposed: the answers must come from the owner |
| 4 | Agent review on every pull request, by the Claude CLI on the owner's computer: no API key, nothing of ours on GitHub | Built 2026-12-30 |
| 5 | A daily check of the data sources that opens an issue when one breaks | Proposed |

*Proposed* means the owner has not approved it yet. Update this table in the pull request that completes a step.

**Why evals:** tests check the cases someone thought of; a hand-checked sample measures how often the result is right, and keeps
measuring it as the code changes. Every wrong result found later joins the sample. The matchers here are the kind of code where a
change can fix three cases and quietly break five.

## The two extra checks
**Eval gate.** `evals/names.csv` holds pairs of names and whether they are the same company or street (`same` is 1 or 0);
`evals/cv_match.csv` holds a CV line, a job requirement and whether the line shows it (`shows_it`). The `evals` check scores the new
code and `main`'s code on the same answers (`evals/score.py --code`) and blocks the merge if fewer are right, **or** if a case `main`
gets right is now wrong, even when the total is the same or higher (`evals/compare.py`: fixing two cases while breaking two others
hides a regression). When a net improvement breaks one named case on purpose, the owner accepts it by putting the label
`eval-regression-accepted` on the pull request (create it once: `gh label create eval-regression-accepted`); the total still can never go down. The
sets favour hard cases on purpose, so their score is lower than what you see in the app. An agent must not change an answer to make its own
change pass: a corrected answer is the owner's decision and goes in the pull request description.

Rules the owner has decided for the answers: none yet. When a case is unclear, the agent asks and the decision is written here with its
date, so the next agent does not guess again.

**Fault injection.** `tests/test_faults.py` makes each outside source time out, refuse, block us, or send nothing, a web page, half an
answer or the wrong shape. The app must keep working, say what happened, and never remember something false (a failed geocoder lookup is
not cached as "no such place"; a failed Claude call does not turn into a passed review or a failed case). A new source is added there too.
Never inject faults into the live service. `tests/test_evals.py` breaks the matching rules on purpose and checks that the gate notices.

**Agents and the public repository:** anyone can write an issue or a pull request that an agent would read. Only the owner may trigger
an agent, the workflow has read-only access and no secrets, code from forks never runs with secrets (the workflow uses `pull_request`,
never `pull_request_target`), and no agent merges or restarts by itself. The review refuses pull requests by others and from forks,
never runs the code it reads, and its session has no commands, network or keys (`claude_cli.py` runs it with no tools). Never add a
self-hosted GitHub runner on this computer: in a public repository, a stranger's pull request could then run code here.
The `review` check guards against forgetting; it is not a lock, because an agent with the owner's GitHub login could set it.

**Claude and privacy:** the `claude` CLI sends what it is given to Anthropic. The CV tailor's AI button sends the summary, experience and
project lines and the job text; the address agents send a company name and the public web pages found for it; the review sends a pull
request's diff and description. Contact details, education, skills, the database and `.env` are never part of a prompt.

**Left out on purpose:** teams of agents and heavy specification frameworks. For one developer and a project this size they add cost
and little quality. Reconsider if either changes.

## Turning on step 1b (only when the owner asks)
After the foundation is merged and its checks have run on `main` once, protect `main` (`Av0cat0/lpos` is this repository):
```bash
gh api -X PUT repos/Av0cat0/lpos/branches/main/protection --input - <<'EOF'
{"required_status_checks": {"strict": false, "contexts": ["tests", "evals", "lint", "secrets", "review"]},
 "enforce_admins": true, "required_pull_request_reviews": null, "restrictions": null,
 "allow_force_pushes": false, "allow_deletions": false}
EOF
```
To undo: `gh api -X DELETE repos/Av0cat0/lpos/branches/main/protection`. With `enforce_admins` on, even the owner cannot push to `main`
directly; if a pull request must merge while the `review` check is waiting for the plan's limit, the owner can turn the protection off for that
moment, or use `--accept` with a reason.
