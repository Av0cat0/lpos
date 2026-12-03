-- JobRadar relational schema (SQLite 3). Applied by db.py; safe to run repeatedly.
--
-- Naming: dim_*  = descriptive entities (who/what/where)
--         fact_* = things that happen or are measured (status changes, update runs)
--         bridge_* = many-to-many links
-- Every table has created_at / updated_at (UTC ISO-8601). updated_at is bumped by a
-- trigger (added in db.py), so code never has to remember to set it. Immutable facts
-- have created_at only.
-- Keys: integer surrogate primary keys (small, fast joins, never change) plus a UNIQUE
-- natural key for matching incoming data (company_key, location_key, ...).

------------------------------------------------------------------ dimensions

-- Where company data comes from. city = a city name, or '*' when the source covers
-- every city. One row per (source, city) it applies to.
CREATE TABLE IF NOT EXISTS dim_source (
    source_id    INTEGER PRIMARY KEY,
    source_guid  TEXT NOT NULL UNIQUE DEFAULT (lower(hex(randomblob(4)) || '-' || hex(randomblob(2)) || '-4' || substr(hex(randomblob(2)), 2) || '-' || substr('89ab', abs(random()) % 4 + 1, 1) || substr(hex(randomblob(2)), 2) || '-' || hex(randomblob(6)))),
    source_name  TEXT NOT NULL,
    city         TEXT NOT NULL DEFAULT '*',
    source_url   TEXT,
    license      TEXT,
    description  TEXT,
    is_active    INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (source_name, city)
);

CREATE TABLE IF NOT EXISTS dim_category (
    category_id    INTEGER PRIMARY KEY,
    category_name  TEXT NOT NULL UNIQUE,
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS dim_size (
    size_id     INTEGER PRIMARY KEY,
    size_name   TEXT NOT NULL UNIQUE,          -- e.g. '1-10', '201-500'
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS dim_city (
    city_id     INTEGER PRIMARY KEY,
    city_name   TEXT NOT NULL UNIQUE,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- One row per company (not per address). company_key is the natural key from the
-- source: the Israeli company number for the tech map, 'gov-<hash>' for mr.gov.il.
CREATE TABLE IF NOT EXISTS dim_company (
    company_id        INTEGER PRIMARY KEY,
    company_key       TEXT NOT NULL UNIQUE,
    name              TEXT NOT NULL,
    description       TEXT,
    category_id       INTEGER REFERENCES dim_category (category_id),
    size_id           INTEGER REFERENCES dim_size (size_id),
    website_url       TEXT,
    careers_url       TEXT,
    linkedin_url      TEXT,
    is_multinational  INTEGER NOT NULL DEFAULT 0 CHECK (is_multinational IN (0, 1)),
    -- JSON array of dim_source.source_guid values that provided this company and its locations
    source_guids      TEXT NOT NULL CHECK (json_valid(source_guids) AND json_type(source_guids) = 'array' AND json_array_length(source_guids) > 0),
    is_active         INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),  -- 0 = gone from the source
    created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_company_name     ON dim_company (name);
CREATE INDEX IF NOT EXISTS idx_company_category ON dim_company (category_id);

-- One row per company address. location_key is the id the app and status.json
-- already use ('<company number>-<n>'), so existing statuses keep working.
CREATE TABLE IF NOT EXISTS dim_company_location (
    location_id   INTEGER PRIMARY KEY,
    location_key  TEXT NOT NULL UNIQUE,
    company_id    INTEGER NOT NULL REFERENCES dim_company (company_id),
    city_id       INTEGER REFERENCES dim_city (city_id),
    street_name   TEXT,                         -- NULL when the source has no street
    house_number  TEXT,
    address_text  TEXT,                         -- as displayed in the app
    -- Address quality. is_address_ok = 1: exact coordinates. 0: the address is problematic
    -- (not found / missing / ambiguous) and lat/lon stay NULL - no guessed or approximate pin.
    -- A separate agent resolves these: it sets lat, lon, is_address_ok = 1 and clears address_issue.
    lat              REAL,
    lon              REAL,
    is_address_ok    INTEGER NOT NULL DEFAULT 1 CHECK (is_address_ok IN (0, 1)),
    address_issue    TEXT,                      -- why it is problematic (NULL when ok)
    -- Fingerprint of the address exactly as a loader last wrote it (see db.addr_hash). If the row no
    -- longer matches it, someone edited the address by hand / the address agent fixed it, and loaders leave it alone.
    src_address_hash TEXT,
    is_active     INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK ((is_address_ok = 1 AND lat IS NOT NULL AND lon IS NOT NULL AND address_issue IS NULL)
        OR (is_address_ok = 0 AND lat IS NULL AND lon IS NULL AND address_issue IS NOT NULL))
);
-- The street index. Leading column is street_name, so it serves "by street name"
-- as well as "street in city" and "exact building" lookups.
CREATE INDEX IF NOT EXISTS idx_location_street
    ON dim_company_location (street_name, city_id, house_number) WHERE street_name IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_location_company ON dim_company_location (company_id);
CREATE INDEX IF NOT EXISTS idx_location_city    ON dim_company_location (city_id);
CREATE INDEX IF NOT EXISTS idx_location_latlon  ON dim_company_location (lat, lon);

-- Companies known to be dead (struck off, dissolved, inactive at the source). A company whose
-- company_key is listed here is never (re)activated by any loader, and is deactivated if present.
-- Delete the row to bring a company back on the next load.
CREATE TABLE IF NOT EXISTS dim_dead_company (
    dead_id      INTEGER PRIMARY KEY,
    company_key  TEXT NOT NULL UNIQUE,          -- same key as dim_company.company_key
    name         TEXT,
    source_id    INTEGER REFERENCES dim_source (source_id),  -- who reported it dead
    reason       TEXT,
    detected_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

------------------------------------------------------------------ bridge

-- Which source(s) list a company, and when we last saw it there.
CREATE TABLE IF NOT EXISTS bridge_company_source (
    company_id     INTEGER NOT NULL REFERENCES dim_company (company_id),
    source_id      INTEGER NOT NULL REFERENCES dim_source (source_id),
    first_seen_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    last_seen_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (company_id, source_id)
);
CREATE INDEX IF NOT EXISTS idx_bridge_source ON bridge_company_source (source_id);

------------------------------------------------------------------ facts

-- Append-only history of the status you set per location (the status.json content).
CREATE TABLE IF NOT EXISTS fact_status_event (
    status_event_id  INTEGER PRIMARY KEY,
    location_id      INTEGER NOT NULL REFERENCES dim_company_location (location_id),
    status           TEXT NOT NULL CHECK (status IN ('new', 'checked', 'not_relevant', 'no_details', 'no_jobs', 'special')),
    status_at        TEXT NOT NULL,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (location_id, status_at)
);

-- One row per data load/update run: the change counts the update script prints.
CREATE TABLE IF NOT EXISTS fact_etl_run (
    run_id             INTEGER PRIMARY KEY,
    run_type           TEXT NOT NULL,           -- e.g. 'json_import', 'daily_update'
    started_at         TEXT NOT NULL,
    finished_at        TEXT,
    run_status         TEXT NOT NULL CHECK (run_status IN ('running', 'success', 'failed')),
    companies_new      INTEGER NOT NULL DEFAULT 0,
    companies_updated  INTEGER NOT NULL DEFAULT 0,
    companies_removed  INTEGER NOT NULL DEFAULT 0,
    locations_new      INTEGER NOT NULL DEFAULT 0,
    locations_updated  INTEGER NOT NULL DEFAULT 0,
    locations_removed  INTEGER NOT NULL DEFAULT 0,
    note               TEXT,
    created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

------------------------------------------------------------------ address agents

-- Locations the address agents could not fix (code + LLM both failed). The dim_company_location
-- row stays (is_address_ok = 0), so the app and views keep working; this table says who failed and why.
CREATE TABLE IF NOT EXISTS fact_problematic_location (
    problem_id     INTEGER PRIMARY KEY,
    location_id    INTEGER NOT NULL UNIQUE REFERENCES dim_company_location (location_id),
    company_id     INTEGER NOT NULL REFERENCES dim_company (company_id),
    agent          TEXT NOT NULL,
    reason         TEXT NOT NULL,
    attempts_json  TEXT NOT NULL DEFAULT '[]',   -- what was tried: [{method, outcome, detail}, ...]
    status         TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Audit trail of every agent attempt. Also keeps a case from being retried on every run.
CREATE TABLE IF NOT EXISTS fact_agent_attempt (
    attempt_id   INTEGER PRIMARY KEY,
    run_id       INTEGER REFERENCES fact_etl_run (run_id),
    agent        TEXT NOT NULL,
    target_type  TEXT NOT NULL CHECK (target_type IN ('location', 'company')),
    target_id    INTEGER NOT NULL,
    method       TEXT NOT NULL CHECK (method IN ('code', 'llm')),
    outcome      TEXT NOT NULL,                  -- fixed | handoff | fail
    detail       TEXT,
    tokens       INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_attempt_target ON fact_agent_attempt (agent, target_type, target_id, created_at);

-- Things the agents could not fill. Feeds the report that is sent to the owner;
-- reported_at is set once an item has been included in a report.
CREATE TABLE IF NOT EXISTS fact_unresolved_item (
    item_id      INTEGER PRIMARY KEY,
    run_id       INTEGER REFERENCES fact_etl_run (run_id),
    agent        TEXT NOT NULL,
    company_id   INTEGER NOT NULL REFERENCES dim_company (company_id),
    location_id  INTEGER REFERENCES dim_company_location (location_id),
    missing      TEXT NOT NULL,                  -- e.g. 'city', 'house_number', 'website', 'linkedin'
    note         TEXT,
    reported_at  TEXT,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_unresolved_open ON fact_unresolved_item (reported_at);

------------------------------------------------------------------ support

-- Nominatim answers, so a name/address is never looked up twice (was geocode_cache.json).
CREATE TABLE IF NOT EXISTS geocode_cache (
    cache_id    INTEGER PRIMARY KEY,
    query_text  TEXT NOT NULL UNIQUE,
    lat         REAL,
    lon         REAL,
    miss_at     TEXT,                           -- date of a "not found" answer; retried after 30 days
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    CHECK ((lat IS NOT NULL AND lon IS NOT NULL AND miss_at IS NULL) OR (lat IS NULL AND lon IS NULL AND miss_at IS NOT NULL))
);

------------------------------------------------------------------ views

-- Latest status per location.
CREATE VIEW IF NOT EXISTS v_location_status AS
SELECT e.location_id, e.status, e.status_at
FROM fact_status_event e
WHERE e.status_event_id = (
    SELECT e2.status_event_id FROM fact_status_event e2
    WHERE e2.location_id = e.location_id
    ORDER BY e2.status_at DESC, e2.status_event_id DESC LIMIT 1);

-- The old companies.json row shape (+ current status), for switching the app over later.
CREATE VIEW IF NOT EXISTS v_company_location_flat AS
SELECT l.location_key AS id, c.name, c.description, cat.category_name AS category,
       sz.size_name AS size, c.website_url AS website, c.careers_url AS careers,
       c.linkedin_url AS linkedin, c.is_multinational AS multinational,
       l.address_text AS address, ci.city_name AS city, l.street_name, l.house_number,
       l.lat, l.lon, l.is_address_ok, l.address_issue,
       COALESCE(s.status, 'new') AS status, s.status_at
FROM dim_company_location l
JOIN dim_company c ON c.company_id = l.company_id
LEFT JOIN dim_category cat ON cat.category_id = c.category_id
LEFT JOIN dim_size sz ON sz.size_id = c.size_id
LEFT JOIN dim_city ci ON ci.city_id = l.city_id
LEFT JOIN v_location_status s ON s.location_id = l.location_id
WHERE l.is_active = 1 AND c.is_active = 1;

-- Buildings that host more than one company (exact street + number, real addresses only).
CREATE VIEW IF NOT EXISTS v_colocated_companies AS
SELECT ci.city_name, l.street_name, l.house_number,
       COUNT(DISTINCT l.company_id) AS company_count,
       group_concat(c.name, ' | ') AS companies
FROM dim_company_location l
JOIN dim_company c ON c.company_id = l.company_id
JOIN dim_city ci ON ci.city_id = l.city_id
WHERE l.is_active = 1 AND c.is_active = 1 AND l.is_address_ok = 1
  AND l.street_name IS NOT NULL AND l.house_number IS NOT NULL
GROUP BY l.city_id, l.street_name, l.house_number
HAVING COUNT(DISTINCT l.company_id) > 1;

-- Work queue for the address-fixing agent: active locations whose address is problematic.
CREATE VIEW IF NOT EXISTS v_address_issues AS
SELECT l.location_id, l.location_key, c.company_id, c.company_key, c.name AS company_name,
       ci.city_name AS city, l.street_name, l.house_number, l.address_text, l.address_issue,
       c.website_url, c.source_guids
FROM dim_company_location l
JOIN dim_company c ON c.company_id = l.company_id
LEFT JOIN dim_city ci ON ci.city_id = l.city_id
WHERE l.is_active = 1 AND c.is_active = 1 AND l.is_address_ok = 0;
