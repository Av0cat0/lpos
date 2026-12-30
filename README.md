# JobRadar

A directory of Israeli high-tech companies, searchable by location and radius, with an agent pipeline that fills in
missing addresses, cities, websites and LinkedIn pages.

- **Web app:** Flask, one page, radius search over geocoded company locations, per-location status tracking.
- **Storage:** a single SQLite file (WAL mode), star-schema naming (`dim_*`, `fact_*`, `bridge_*`).
- **Loaders:** idempotent ETL from several sources, with hand-edited and agent-fixed addresses protected from overwrite.
- **Agents:** code first, Claude (through the local `claude` CLI) second, escalation last. Uses your Claude Code login (no API key).
- **CV tailor:** upload a CV and a job link; the CV is reordered for the role and shown with how it matches.

## Contents

1. [Requirements](#requirements)
2. [Quick start](#quick-start)
3. [Repository layout](#repository-layout)
4. [Architecture](#architecture)
5. [Database](#database)
6. [Data loading](#data-loading)
7. [Web app and HTTP API](#web-app-and-http-api)
8. [Address agents](#address-agents)
9. [CV tailor](#cv-tailor)
10. [Operations](#operations)
11. [Testing](#testing)
12. [AI harness and toolkit](#ai-harness-and-toolkit)
13. [Known limitations](#known-limitations)
14. [Data sources and licensing](#data-sources-and-licensing)

## Requirements

| Component | Notes |
|---|---|
| Python | 3.10 or later (developed on 3.13) |
| Packages | `flask`, `requests`, `ddgs`, `python-docx`, `pypdf` (`pip install -r requirements.txt`) |
| Claude Code (`claude`) | For the LLM step of the agents and the CV tool's "reword with AI" button. Must be on `PATH` and signed in (run `claude` once). Everything else works without it |
| Network | Nominatim (geocoding), DuckDuckGo (agent search), source sites (loaders) |

## Quick start

```bash
pip install -r requirements.txt

# Build the database from the public tech-map dataset and mr.gov.il (geocoding is rate limited, so be patient)
python build_data.py

# Start the app on http://127.0.0.1:5000
python app.py
```

If you were given a ready-made database, put it at `data/jobradar.db` (the file is git-ignored) and skip the build:
`python app.py` is all you need.

To import the JSON snapshot that ships with the repository instead of downloading:

```bash
python load_db.py     # reads data/companies.json, data/status.json, data/geocode_cache.json
```

To run the agents:

```bash
python -m agents.orchestrator --dry-run --seed 1          # show the sample, change nothing
python -m agents.orchestrator --model haiku               # solve up to 200 random cases (cheaper model)
python -m agents.orchestrator                             # same with the default model (sonnet)
```

## Repository layout

```
app.py                      Flask app and JSON API
claude_cli.py               The one place that calls the local `claude` CLI (sandboxed); used by agents and the CV tailor
db.py                       SQLite connection, schema setup, migrations, geocode cache helpers
schema.sql                  Tables, indexes, views
build_data.py               ETL: tech-map dataset + mr.gov.il -> database (also owns geocode()/resolve())
load_db.py                  Row import logic shared by the loaders; one-off JSON import
fetch_pituchim.py           Downloads pituchim.com company cards to data/pituchim_raw.json
load_pituchim.py            Loads those cards (Israeli companies only)
load_guidestar.py           Loads a locally supplied data/guidestar_raw.json (Tel Aviv)
names.py                    Hebrew/English name and street normalisation (pure functions)
bilingual.py                Names/streets/cities in both languages; flags cross-language duplicate leads
detect_closed.py            Finds closed companies (registry status, dead websites) -> dim_dead_company
fix_addresses.py            Repairs problematic Tel Aviv addresses (street spelling variants, company website)
cv.py                       CV tailor: read CV + job posting, reorder, match, optional local-LLM rewording
templates/index.html        Company map UI
templates/cv.html           CV tailor UI
templates/_nav.html         Top navigation shared by both pages
run_update.bat              Wrapper for the daily refresh (appends to data/update.log)
register_daily_update.ps1   Registers that wrapper as a Windows scheduled task
agents/
  orchestrator.py           CLI entry point: sampling, run loop, run bookkeeping, report
  base.py                   BaseAgent flow, validation gate, escalation
  city_agent.py             Location without a city
  address_agents.py         Partial-address and city-only agents
  links_agent.py            Missing website / LinkedIn
  definitions/*.md          Per-agent prompt, search queries and task
  spec.py                   Definition file parser and templating
  search.py                 Web search, page fetch, venue filter, grounding checks
  web.py                    Code-only scraping: addresses, LinkedIn links, name matching
  geo.py                    Street spelling variants, geocoding, Israel bounding box
  llm.py                    The agents' model: Claude through claude_cli.py
  store.py                  All SQL the agents use
  report.py                 Unresolved-items report (CSV + HTML)
tests/                      Offline tests: agents, CV tailor, claude_cli, evals gate, review tool, secrets scan, fault injection
test_names.py               Regression tests for names.py (runs without a test framework)
evals/                      Hand-checked answer sets (names.csv, cv_match.csv), score.py and the pull request gate compare.py
tools/                      review_pr.py (agent review of a pull request), check_secrets.py
.github/                    CI workflow (tests, evals, lint, secrets), pull request and issue templates
SDLC.md / CLAUDE.md         How changes are made / rules and traps for daily work
requirements.txt            Pinned runtime packages (requirements-dev.txt adds pytest and ruff; ruff.toml is the lint config)
```

## Architecture

```
 sources                     ETL                      SQLite                    consumers
 ---------------------       ------------------       ---------------------     -----------------
 mluggy/techmap (zip)  --->  build_data.py     --->   dim_company          ---> app.py (Flask)
 mr.gov.il             --->  build_data.py     --->   dim_company_location
 pituchim.com          --->  fetch/load_pituchim      dim_source, ...      <--> agents/
 Guidestar (local file)--->  load_guidestar    --->   fact_*, geocode_cache          |
                                                                                     +--> Nominatim
                                                                                     +--> DuckDuckGo
                                                                                     +--> Claude (local claude CLI -> Anthropic)
```

## Database

The file is `data/jobradar.db` (git-ignored). `db.connect()` applies `schema.sql` on connect, runs the migration for
older layouts, and installs `updated_at` triggers.

| Table | Purpose |
|---|---|
| `dim_company` | One row per company. `company_key` is the natural key; `source_guids` is a JSON array of source GUIDs |
| `dim_company_location` | One row per address. `location_key` is the id the app exposes |
| `dim_source` | Data sources, each with a GUID and the city it covers (`*` = every city) |
| `dim_city`, `dim_category`, `dim_size` | Lookups |
| `dim_dead_company` | Companies that no loader may reactivate |
| `bridge_company_source` | Which sources list a company, and when last seen |
| `fact_status_event` | Append-only history of the user-set status per location |
| `fact_etl_run` | One row per loader or agent run, with counts and a note |
| `fact_agent_attempt` | Audit trail of every agent attempt; drives the retry cooldown |
| `fact_problematic_location` | Locations no agent could fix, with the attempts as JSON |
| `fact_unresolved_item` | Missing fields waiting to be included in a report |
| `geocode_cache` | Nominatim answers, including misses |

Views: `v_company_location_flat` (what the app reads), `v_location_status` (latest status), `v_colocated_companies`
(buildings with several companies), `v_address_issues` (open address work).

### Address invariant

`dim_company_location` has a `CHECK` constraint: a row is either

- `is_address_ok = 1` with `lat` and `lon` set and `address_issue` NULL, or
- `is_address_ok = 0` with `lat` and `lon` NULL and a non-NULL `address_issue`.

There are no approximate or city-centre pins.

### Protecting fixes from reloads

Loaders store a fingerprint of the address as they wrote it (`src_address_hash`). If a row no longer matches its
fingerprint, it was edited by hand or fixed by an agent, and later loads leave the address untouched.

## Data loading

| Command | Behaviour |
|---|---|
| `python build_data.py` | Downloads the tech map and mr.gov.il, geocodes missing coordinates, backs up the database, imports. Refuses to import if the new row count drops below a safety ratio |
| `python load_db.py` | One-off import of the JSON snapshot in `data/` |
| `python fetch_pituchim.py` then `python load_pituchim.py` | Adds Israeli companies from pituchim.com; merges duplicates by normalised name. Pituchim has no street data |
| `python load_guidestar.py` | Merges by company number. Requires `data/guidestar_raw.json`, which is **not** distributed with this repository |

All loaders are idempotent. Rows that disappear from a source are flagged `is_active = 0`, never deleted.

Daily refresh on Windows:

```powershell
powershell -ExecutionPolicy Bypass -File register_daily_update.ps1 -Time 03:00
```

## Web app and HTTP API

`python app.py` starts the Flask development server with `debug=True`. It is meant for local use; do not expose it to a
network as is. Queries hit the database on every request, so agent fixes appear without a restart.

| Route | Method | Parameters | Returns |
|---|---|---|---|
| `/` | GET | | The UI |
| `/api/search` | GET | `location` (free text), `radius` (km, 0 < r <= 50) | `center` and `companies`, sorted by distance |
| `/api/cities` | GET | | Cities with the highest source coverage |
| `/api/status` | POST | JSON `{"id": "<location_key>", "status": "<status>"}` | The stored status and timestamp |
| `/cv` | GET | | The CV tailor UI |
| `/api/cv/tailor` | POST | multipart: `cv` (.docx/.pdf/.txt, max 5 MB), `job_url` or `job_text`, `keep_order` (`1`/`0`), `mode` (`reword` for the AI step) | Rearranged `sections`, `score`, `matched` / `missing` keywords, `evidence`, `strongest` lines, `moves` |
| `/api/cv/docx` | POST | JSON `{"sections": [...]}` from the call above | The CV as a `.docx` download |

Statuses: `new`, `checked`, `not_relevant`, `no_details`, `no_jobs`, `special`.

Radius search uses a bounding box on the `(lat, lon)` index, then an exact haversine distance.

## Address agents

### Agents

| Agent | Selects | Code step | LLM step | On failure |
|---|---|---|---|---|
| `city` | Locations with no city | City of the company's source, when its sources name exactly one non-`*` city | Find the office city on the web | Problematic + unresolved |
| `partial_address` | City and street, but not resolved | Retry geocoding with street spelling variants; read the company website | Find the full address on the web | Problematic + unresolved |
| `city_only` | City, no street | Reuse a resolved location of the same company in that city; read the company website | Find street and number on the web | Problematic + unresolved |
| `links` | Companies missing website or LinkedIn | LinkedIn link on the company's own site | Find the missing links on the web | Unresolved only |

When the `city` agent finds a city, the same case continues with `partial_address` or `city_only`.

### Case flow

```
draw up to 200 random cases
  -> try_code ------ fixed / handoff --> apply, log attempt
       |
       v
     try_llm: code searches the web -> model reads numbered sources -> JSON
       |-- passes every check ---------> apply, log attempt
       |-- search returned nothing ----> "skip": logged, nothing escalated
       |-- otherwise ------------------> escalate
```

If Claude can't be used at the start (CLI missing or not signed in) the run is code-only, and cases that need the model
are skipped without being recorded. If it goes away during a run (signed out, quota reached) the run stops with a
message, keeps what it already fixed, and records nothing for the remaining cases, so they are drawn again next time.
A single slow answer (over `CLAUDE_TIMEOUT`) is just a "not found" for that case.

### Validation

The model never browses and never writes to the database. Code checks its answer:

| Check | Rule |
|---|---|
| Confidence gate | `found` is true, `confidence >= 0.7`, and at least one cited URL is among the supplied sources |
| Address grounding | Street and house number appear next to each other in a source, and that page names the company (in its title or URL, or within 400 characters of the address) or is on the company's own domain |
| City grounding | A single source mentions both the company name and the city; the geocoder knows the city |
| Geocoding | The address resolves through Nominatim inside Israel's bounding box |
| Website | The URL or host appears in the sources, is not a social network, directory or company-registry page, and responds |
| LinkedIn | A `/company/` URL found in the sources whose slug equals the company name (generic words such as `ltd` or `technologies` ignored) or the label of the company's own domain. All-numeric slugs are accepted only from the company's own website |
| Venue filter | Restaurant and shop pages are removed from the sources unless they are on the company's own domain |

### Agent definition files

Each file in `agents/definitions/` holds front matter, a system prompt, and two sections:

```markdown
---
name: city_only
description: ...
---
System prompt and rules.

## Search queries
{{name}} כתובת {{city}}
[linkedin] site:linkedin.com/company {{name}}

## Task
Company: {{name}}
...
Reply as JSON: {...}
```

Placeholders: `name`, `description`, `website`, `website_host`, `city`, `street`, `house_number`, and for the links
agent `want`. A query line prefixed with `[tag]` runs only when that field is wanted. Prompts and queries can be changed
without touching Python; the validation rules live in code.

### Command line

```
python -m agents.orchestrator [options]
```

| Option | Meaning |
|---|---|
| `--agent {city,partial_address,city_only,links}` | Run one agent's pool only |
| `--limit N` | Number of cases; capped at 200 (`MAX_CASES`) |
| `--seed N` | Reproducible sample |
| `--city NAME` | Only companies with a location in this city, for example `"תל אביב-יפו"`. Excludes the `city` agent |
| `--dry-run` | Print the sample; no agents, no writes |
| `--no-llm` | Code steps only |
| `--model NAME` | Claude model alias (`haiku`, `sonnet`, `opus`) or full name, overrides `CLAUDE_MODEL` |

A case attempted in the last 30 days (`ATTEMPT_COOLDOWN_DAYS`), including a skip, is not drawn again.

### Configuration

Copy `.env.example` to `.env`, or set environment variables:

| Variable | Default | |
|---|---|---|
| `CLAUDE_BIN` | `claude` | Command or full path of the CLI |
| `CLAUDE_MODEL` | `sonnet` | Alias (`sonnet`, `opus`, `haiku`) or full model name |
| `CLAUDE_TIMEOUT` | `300` | Seconds to wait for one answer |

Every call goes through `claude -p`, sandboxed: no tools, skills, MCP servers, saved session or settings, run in an empty
temporary folder, so the model can only answer with text. **What goes into the prompt is sent to Anthropic**: the company
name and the public web pages found for it. Search evidence is kept deliberately small because the prompt size is the cost.

Usage: no API key and no per-call charge when `claude` is signed in with a Claude subscription; the calls count against
that plan's usage limits. (The CLI also reports a dollar figure, the same tokens at API list prices. The run summary
shows it as `api_list_price`; it is only a size estimate unless you sign in with an API key, where it is the real bill.)
Observed on 6 random cases: about 3,900 tokens per case, and `haiku` uses far less of the allowance than `sonnet`
(it is priced at roughly a tenth). If the limit is reached mid-run the run stops cleanly and resumes later. Most of the time
per case (about 20 seconds) is web search and page fetching, not the model.

### Outputs

- Fixed rows are updated in place.
- `data/reports/unresolved_<timestamp>.csv` and `.html` list items not yet reported. E-mail delivery is not implemented
  (`report.send_report` is a stub).
- `fact_etl_run` receives a row with `run_type = 'address_agents'` and per-outcome counts.

A 200-case run takes roughly an hour, limited by web search. The cases drawn are the ones code could not solve, so
most are hard: with `sonnet`, 1 of 6 sampled cases was fixed and the validation gate rejected the rest (an address
that was not on any source page, a city no source tied to the company). These figures depend heavily on search
availability (DuckDuckGo rate-limits; those cases are skipped, not failed).

## CV tailor

Open `/cv`, upload a CV (.docx, .pdf or .txt, English or Hebrew) and give a link to a position or paste its text. The CV is
reordered so what matches the role comes first, and the result shows how the CV matches the job. Nothing is stored.
Reading, matching and rearranging run entirely on your machine (only the job link is fetched, public http(s) hosts only).
The optional AI rewording is the one exception, see below.

What it does, all in `cv.py`:

- **Reads the CV.** Handles PDF quirks (letter-spaced headings such as `E X P E R I E N C E`, hard-wrapped bullets), list
  bullets in .docx, an untitled summary under the contact line, and splits roles on real date ranges.
- **Reads the job.** Keywords come from the requirements part of the posting: the company name, the "about us" pitch, the
  legal footer and generic words are dropped. A small synonym map lets a tool count as the requirement it implies
  (Jenkins -> CI/CD, Kafka or RabbitMQ -> message queue, AWS or GCP -> cloud).
- **Reorders.** Bullets inside each role, skills, and section order, by relevance. Roles keep their chronological order
  unless "keep my jobs in their original order" is unticked. Education is left as written.
- **Shows the match.** Highlights the words that satisfy a requirement (underlined when a tool stands in for it, with a
  tooltip naming the requirement), marks lines that match several requirements, lists the evidence behind each covered
  requirement and your strongest matching lines, and lists the requirements the CV does not mention.
- **Optional AI rewording** ("Rearrange & reword with AI"). Calls the local `claude` CLI (`claude -p`, Claude Code), so
  **the summary, experience and project lines of the CV and the job text are sent to Anthropic**; contact details,
  education and skills are not. The call is sandboxed: no tools, skills, MCP servers, saved session or settings, and it
  runs in an empty temporary folder. Each rewrite is checked and silently dropped unless it keeps every number, tool,
  acronym and name, keeps most other words and the language, stays about the same length, and newly brings in a job
  keyword. The note under the result is computed from those checks, not taken from the model. Every reworded line can
  be undone, and job terms the CV never used are flagged.

  Configured with the same `CLAUDE_BIN`, `CLAUDE_MODEL` and `CLAUDE_TIMEOUT` variables as the agents (see
  [Configuration](#configuration)).

Rearranging cannot add skills the CV lacks: requirements the CV does not mention are listed so you can add them only if
they are true.

## Operations

Back up before a large run (safe while the app is open):

```bash
python -c "from db import connect, backup_to; backup_to(connect(), 'data/backup.db')"
```

Review what a run changed:

```sql
SELECT a.agent, c.name, l.address_text, a.detail
FROM fact_agent_attempt a
JOIN dim_company_location l ON l.location_id = a.target_id
JOIN dim_company c ON c.company_id = l.company_id
WHERE a.run_id = :run_id AND a.target_type = 'location' AND a.outcome = 'fixed';
```

For address fixes made by the model, `detail` records the first cited source URL.

Open escalations:

```sql
SELECT * FROM fact_problematic_location WHERE status = 'open';
```

Run one agent process at a time: concurrent runs would draw overlapping cases and compete for the database and the
search rate limit.

## Testing

```bash
pip install -r requirements-dev.txt                 # pinned versions; use a virtual environment
python -m pytest -q                                 # everything: agents, CV tailor, evals gate, review tool, fault injection, names
python -m ruff check .                              # correctness lint (ruff.toml)
python evals/score.py --wrong                       # accuracy on the hand-checked sets
```

The tests are offline: temporary databases, mocked search, model and CLI calls. They do not need `data/jobradar.db`, the network or
a signed-in `claude`. `python test_names.py` also works without pytest.

## AI harness and toolkit

How agents are used on this project is described in [`SDLC.md`](SDLC.md) (the process) and [`CLAUDE.md`](CLAUDE.md) (rules and traps).
What exists:

| Piece | What it does | Runs |
|---|---|---|
| `claude_cli.py` | The one sandboxed way to call the local `claude` CLI: no tools, settings, session or project folder | In the app, the agents, the review |
| CI `tests`, `lint`, `secrets`, `evals` | `pytest` (incl. fault injection), `ruff` (correctness), `tools/check_secrets.py`, and the eval gate against `main` | GitHub, on every pull request and push to `main` |
| `evals/names.csv`, `evals/cv_match.csv` | 60 name pairs and 25 CV-line/requirement cases with the right answers; `score.py` measures the matchers, `compare.py` blocks a pull request that gets fewer right than `main` | CI and by hand |
| `tests/test_faults.py` | Every outside source (geocoder, page fetches, web search, the job link, the `claude` CLI) failing in about a dozen ways | pytest |
| `tools/review_pr.py` | A fresh Claude session reviews a pull request's diff, comments on it and sets the `review` check | The owner's computer: `python tools/review_pr.py <number>` |
| `.github/` templates | The pull request description (spec, how it was checked, what was not) and the task issue | GitHub |
| `.claude/skills/ui-ux-pro-max` | A UI design skill for Claude Code (git-ignored, local only) | Claude Code |

Nothing in CI uses a secret, an API key or Claude: the workflow has read-only access and runs on `pull_request`, so a stranger's pull
request cannot reach anything. Agent review and every Claude call go through the owner's own `claude` login, on their computer.

## Known limitations

Agent results should be spot-checked.

- **Address sources are not all authoritative.** A page that names the company (or a namesake) can still give an address
  that is not the company's. Registry pages that name a company only in Hebrew are rejected for English-named companies.
- **Venue filtering is heuristic.** It relies on a host list and keywords, so it can miss venues or drop a legitimate page.
- **Same-name companies** remain a source of false matches.
- **Website links are not name-checked.** A site belonging to a namesake can be stored. Directory and registry pages are
  rejected (`web.is_directory`), but some source datasets already supply directory pages as websites; the agents do not
  read those.
- **LinkedIn name matching is strict.** It rejects some correct pages whose slug differs from the company name.
- **Search availability varies.** DuckDuckGo timeouts and rate limits produce skips.
- **Nominatim usage policy** limits geocoding to one request per second.

## Data sources and licensing

- [mluggy/techmap](https://github.com/mluggy/techmap): ODbL 1.0, (c) Michael Lugassy.
- Government website list from mr.gov.il.
- Company cards from pituchim.com.
- Guidestar data supplied locally by the project owner.
- Geocoding by [Nominatim](https://nominatim.org/) / OpenStreetMap contributors (ODbL).

Check each source's terms before redistributing its data. The raw Guidestar and Pituchim files are git-ignored.

No license file is included for the code.
