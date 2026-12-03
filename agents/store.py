"""All DB reads/writes the address agents need (plain SQL, parameterised).

A location is only ever marked OK with real coordinates (schema CHECK); nothing is guessed.
"""
import json
from datetime import datetime, timedelta, timezone

ATTEMPT_COOLDOWN_DAYS = 30  # a case attempted within this window is not re-drawn


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def city_id_for(con, city_name):
    """Id of a city in dim_city, creating it when new."""
    con.execute("INSERT OR IGNORE INTO dim_city (city_name) VALUES (?)", (city_name,))
    return con.execute("SELECT city_id FROM dim_city WHERE city_name = ?", (city_name,)).fetchone()[0]


# ---------------------------------------------------------------- loading cases

_LOC_SELECT = """
    SELECT l.location_id, l.company_id, l.location_key, l.city_id, ci.city_name AS city, l.street_name, l.house_number,
           l.address_issue, c.name, c.description, c.company_key, c.website_url, c.source_guids
    FROM dim_company_location l
    JOIN dim_company c ON c.company_id = l.company_id
    LEFT JOIN dim_city ci ON ci.city_id = l.city_id
    WHERE l.is_active = 1 AND c.is_active = 1 AND l.is_address_ok = 0"""


def load_location(con, location_id):
    r = con.execute(_LOC_SELECT + " AND l.location_id = ?", (location_id,)).fetchone()
    return dict(r) if r else None


def load_company(con, company_id):
    r = con.execute("""SELECT company_id, company_key, name, description, website_url, linkedin_url, source_guids
                       FROM dim_company WHERE company_id = ? AND is_active = 1""", (company_id,)).fetchone()
    return dict(r) if r else None


def location_ids(con, where):
    """Ids of problematic locations matching an extra SQL condition on l (city_id / street_name)."""
    return [r["location_id"] for r in con.execute(_LOC_SELECT + f" AND ({where})")]


def recently_attempted(con, agent, target_type):
    """Ids already attempted by `agent` within the cooldown window."""
    since = (datetime.now(timezone.utc) - timedelta(days=ATTEMPT_COOLDOWN_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {r[0] for r in con.execute("""SELECT DISTINCT target_id FROM fact_agent_attempt
                                         WHERE agent = ? AND target_type = ? AND created_at >= ?""",
                                      (agent, target_type, since))}


def source_cities(con, source_guids_json):
    """Distinct non-'*' cities of the sources listed in a company's source_guids."""
    guids = json.loads(source_guids_json)
    marks = ",".join("?" * len(guids))
    return sorted({r[0] for r in con.execute(f"SELECT city FROM dim_source WHERE source_guid IN ({marks})", guids)} - {"*"})


def sibling_ok_address(con, company_id, city_id, exclude_location_id):
    """Another already-resolved location of the same company in the same city (code-only fix for city-only rows)."""
    r = con.execute("""SELECT street_name, house_number, lat, lon FROM dim_company_location
                       WHERE company_id = ? AND city_id = ? AND is_address_ok = 1 AND is_active = 1
                         AND street_name IS NOT NULL AND location_id != ? LIMIT 1""",
                    (company_id, city_id, exclude_location_id)).fetchone()
    return dict(r) if r else None


# ---------------------------------------------------------------- writes

def set_location_ok(con, location_id, city_id, city_name, street, number, lat, lon):
    """Mark an address resolved: real street + coordinates, issue cleared (satisfies the table CHECK)."""
    text = f"{street} {number}, {city_name}" if number else f"{street}, {city_name}"
    con.execute("""UPDATE dim_company_location SET city_id = ?, street_name = ?, house_number = ?, address_text = ?,
                       lat = ?, lon = ?, is_address_ok = 1, address_issue = NULL WHERE location_id = ?""",
                (city_id, street, number or None, text, lat, lon, location_id))
    con.execute("UPDATE fact_problematic_location SET status = 'resolved' WHERE location_id = ?", (location_id,))


def set_location_city(con, location_id, city_id, city_name, has_street):
    """City found but the address is still not exact: stays problematic, with the issue text updated."""
    issue = "street not found by geocoder" if has_street else "city only in source (no street address)"
    con.execute("""UPDATE dim_company_location SET city_id = ?, address_issue = ?,
                       address_text = COALESCE(address_text, ?) WHERE location_id = ?""",
                (city_id, issue, city_name, location_id))


def set_company_links(con, company_id, website=None, linkedin=None):
    """Fill only fields that are still empty."""
    if website:
        con.execute("UPDATE dim_company SET website_url = ? WHERE company_id = ? AND website_url IS NULL", (website, company_id))
    if linkedin:
        con.execute("UPDATE dim_company SET linkedin_url = ? WHERE company_id = ? AND linkedin_url IS NULL", (linkedin, company_id))


def log_attempt(con, run_id, agent, target_type, target_id, method, outcome, detail="", tokens=0):
    con.execute("""INSERT INTO fact_agent_attempt (run_id, agent, target_type, target_id, method, outcome, detail, tokens)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", (run_id, agent, target_type, target_id, method, outcome, (detail or "")[:500], tokens))


def add_problematic(con, location_id, company_id, agent, reason, attempts):
    con.execute("""INSERT INTO fact_problematic_location (location_id, company_id, agent, reason, attempts_json)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT (location_id) DO UPDATE SET agent = excluded.agent, reason = excluded.reason,
                       attempts_json = excluded.attempts_json, status = 'open'""",
                (location_id, company_id, agent, reason[:500], json.dumps(attempts, ensure_ascii=False)))


def add_unresolved(con, run_id, agent, company_id, location_id, missing, note):
    """One open item per (agent, company, location, missing); a repeat just refreshes the note."""
    dup = con.execute("""SELECT item_id FROM fact_unresolved_item WHERE reported_at IS NULL AND agent = ? AND company_id = ?
                         AND location_id IS ? AND missing = ?""", (agent, company_id, location_id, missing)).fetchone()
    if dup:
        con.execute("UPDATE fact_unresolved_item SET note = ?, run_id = ? WHERE item_id = ?", (note[:500], run_id, dup[0]))
    else:
        con.execute("""INSERT INTO fact_unresolved_item (run_id, agent, company_id, location_id, missing, note)
                       VALUES (?, ?, ?, ?, ?, ?)""", (run_id, agent, company_id, location_id, missing, note[:500]))
