# JobRadar

A directory of Israeli high-tech companies, searchable by location and radius, with an agent pipeline that fills in
missing addresses, cities, websites and LinkedIn pages.

- **Web app:** Flask, one page, radius search over geocoded company locations, per-location status tracking.
- **Storage:** a single SQLite file (WAL mode), star-schema naming (`dim_*`, `fact_*`, `bridge_*`).
- **Loaders:** idempotent ETL from several sources, with hand-edited and agent-fixed addresses protected from overwrite.
- **Agents:** code first, a local LLM (Ollama) second, escalation last. No paid API.

## Contents

1. [Requirements](#requirements)
2. [Quick start](#quick-start)
3. [Repository layout](#repository-layout)
4. [Architecture](#architecture)
5. [Database](#database)
6. [Data loading](#data-loading)
7. [Web app and HTTP API](#web-app-and-http-api)
8. [Address agents](#address-agents)
9. [Operations](#operations)
10. [Testing](#testing)
11. [Known limitations](#known-limitations)
12. [Data sources and licensing](#data-sources-and-licensing)

## Requirements

| Component | Notes |
|---|---|
| Python | 3.10 or later (developed on 3.13) |
| Packages | `flask`, `requests`, `ddgs` (`pip install -r requirements.txt`) |
| Ollama | Only for the LLM step of the agents. Default model `qwen3:14b`; `qwen3:8b` is faster |
| Network | Nominatim (geocoding), DuckDuckGo (agent search), source sites (loaders) |

## Quick start

```bash
pip install -r requirements.txt

# Build the database from the public tech-map dataset and mr.gov.il (geocoding is rate limited, so be patient)
python build_data.py

# Start the app on http://127.0.0.1:5000
python app.py
```

To import the JSON snapshot that ships with the repository instead of downloading:

```bash
python load_db.py     # reads data/companies.json, data/status.json, data/geocode_cache.json
```

To run the agents:

```bash
ollama pull qwen3:8b
python -m agents.orchestrator --dry-run --seed 1          # show the sample, change nothing
python -m agents.orchestrator --model qwen3:8b            # solve up to 200 random cases
```

## Repository layout

```
app.py                      Flask app and JSON API
db.py                       SQLite connection, schema setup, migrations, geocode cache helpers
schema.sql                  Tables, indexes, views
build_data.py               ETL: tech-map dataset + mr.gov.il -> database (also owns geocode()/resolve())
load_db.py                  Row import logic shared by the loaders; one-off JSON import
fetch_pituchim.py           Downloads pituchim.com company cards to data/pituchim_raw.json
load_pituchim.py            Loads those cards (Israeli companies only)
load_guidestar.py           Loads a locally supplied data/guidestar_raw.json (Tel Aviv)
templates/index.html        Single-page UI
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
  llm.py                    Ollama client
  store.py                  All SQL the agents use
  report.py                 Unresolved-items report (CSV + HTML)
tests/test_agents.py        Offline unit tests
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
                                                                                     +--> Ollama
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

If Ollama is unreachable the run is code-only, and cases that need the model are skipped without being recorded.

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
| `--model NAME` | Ollama model, overrides `OLLAMA_MODEL` |

A case attempted in the last 30 days (`ATTEMPT_COOLDOWN_DAYS`), including a skip, is not drawn again.

### Configuration

Copy `.env.example` to `.env`, or set environment variables:

| Variable | Default |
|---|---|
| `OLLAMA_HOST` | `http://localhost:11434` |
| `OLLAMA_MODEL` | `qwen3:14b` |

The client calls `/api/chat` with `format: json`, `temperature: 0`, `think: false` and `num_ctx: 8192`. Search evidence is
kept deliberately small because prompt processing dominates run time on modest hardware.

To use an AMD integrated GPU, start Ollama with `OLLAMA_IGPU_ENABLE=1` (Vulkan). For example, on a second port:

```powershell
$env:OLLAMA_IGPU_ENABLE="1"; $env:OLLAMA_HOST="127.0.0.1:11435"; ollama serve
# in another shell
$env:OLLAMA_HOST="http://127.0.0.1:11435"; python -m agents.orchestrator --model qwen3:8b
```

### Outputs

- Fixed rows are updated in place.
- `data/reports/unresolved_<timestamp>.csv` and `.html` list items not yet reported. E-mail delivery is not implemented
  (`report.send_report` is a stub).
- `fact_etl_run` receives a row with `run_type = 'address_agents'` and per-outcome counts.

Observed on a laptop with `qwen3:8b`: a 200-case run takes roughly 2.5 hours or more, and fixes in the order of
20-30 addresses and 30-50 links. These figures depend heavily on hardware and search availability.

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
python -m unittest tests.test_agents
```

The tests are offline: temporary databases, mocked search and model calls.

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
