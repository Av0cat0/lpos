"""Load data/companies.json (+ status.json, geocode_cache.json) into data/jobradar.db.

Idempotent: run it as often as you like. Rows are matched on their natural keys
(company_key, location_key); only changed rows are touched, rows that vanished from the
JSON are flagged is_active = 0 (never deleted, so history and statuses stay valid).
All in one transaction - a failure leaves the DB as it was.

    python load_db.py
"""
import json
from datetime import datetime, timezone
from pathlib import Path

from db import ADDR_COLS, addr_hash, connect

DATA = Path(__file__).parent / "data"
GOV_PREFIX = "gov-"
GS_PREFIX = "gs-"    # location_key prefix of Guidestar locations (owned by load_guidestar.py)
PIT_PREFIX = "pit-"  # ... and of Pituchim companies/locations (owned by load_pituchim.py)

# Reference data. city '*' = the source applies to every city.
SOURCES = {
    "techmap": dict(
        source_name="Israeli Tech Map", city="*",
        source_url="https://github.com/mluggy/techmap", license="ODbL 1.0",
        description="Israeli high-tech companies with addresses, sizes and links (mluggy/techmap)."),
    "guidestar": dict(
        source_name="Guidestar", city="תל אביב-יפו",
        source_url=None, license=None,
        description="Guidestar data supplied by the project owner; covers Tel Aviv only."),
    "pituchim": dict(
        source_name="Pituchim", city="*",
        source_url="https://pituchim.com/he/startups", license=None,
        description="Israeli startups and tech companies directory (pituchim.com); city-level locations only."),
    "gov": dict(
        source_name="mr.gov.il government websites", city="*",
        source_url="https://mr.gov.il/ilgstorefront/he/gov-websites", license=None,
        description="Government companies, public bodies, universities, health funds, statutory corporations, religious councils."),
}


# The tech map spells a few cities in English; store one canonical (Hebrew) name per city.
CITY_ALIASES = {
    "Afula": "עפולה", "Be'er Sheva": "באר שבע", "Herzliya": "הרצליה", "Jerusalem": "ירושלים",
    "Kefar Sava": "כפר סבא", "Petah Tikva": "פתח תקווה", "Ramat Gan": "רמת גן", "Rosh Haayin": "ראש העין",
    "Tel Aviv Yaffo": "תל אביב-יפו", "Tel Aviv-Yafo": "תל אביב-יפו", "Yavne": "יבנה", "Yokne'am Illit": "יקנעם עילית",
}


def city_of(r):
    c = nz(r.get("city"))
    return CITY_ALIASES.get(c, c)


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def nz(v):
    """'' / None / whitespace -> None, otherwise the stripped string."""
    v = (str(v).strip() if v is not None else "")
    return v or None


def company_key(row_id):
    # techmap ids are '<company number>-<n>'; gov ids are 'gov-<hash>' (one location each)
    return row_id if row_id.startswith(GOV_PREFIX) else row_id.rsplit("-", 1)[0]


def dim_ids(con, table, col, names):
    """Make sure every name exists in a (id, name) dimension; return {name: id}."""
    for n in sorted(names):
        con.execute(f"INSERT OR IGNORE INTO {table} ({col}) VALUES (?)", (n,))
    pk = table.replace("dim_", "") + "_id"
    return {r[col]: r[pk] for r in con.execute(f"SELECT {pk}, {col} FROM {table}")}


def sync(con, table, key_col, pk_col, incoming, cols, on_missing=None):
    """Upsert `incoming` ({key: {col: value}}) into `table`. Returns (new, updated, removed, ids).

    Existing rows are compared column by column and only UPDATEd when something differs
    (so updated_at means "really changed"). Keys not in `incoming` get is_active = 0, unless
    on_missing(old_row) returns True (it handled the row itself, e.g. another source still owns it).
    """
    existing = {r[key_col]: r for r in con.execute(f"SELECT * FROM {table}")}
    new = updated = removed = 0
    for key, vals in incoming.items():
        old = existing.get(key)
        if old is None:
            names = [key_col, *cols, "is_active"]
            con.execute(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                        [key, *(vals[c] for c in cols), 1])
            new += 1
        elif old["is_active"] == 0 or any(old[c] != vals[c] for c in cols):
            sets = ", ".join(f"{c} = ?" for c in [*cols, "is_active"])
            con.execute(f"UPDATE {table} SET {sets} WHERE {pk_col} = ?", [*(vals[c] for c in cols), 1, old[pk_col]])
            updated += 1
    for key, old in existing.items():
        if key not in incoming and old["is_active"] == 1:
            if on_missing and on_missing(old):
                continue
            con.execute(f"UPDATE {table} SET is_active = 0 WHERE {pk_col} = ?", (old[pk_col],))
            removed += 1
    ids = {r[key_col]: r[pk_col] for r in con.execute(f"SELECT {key_col}, {pk_col} FROM {table}")}
    return new, updated, removed, ids


def dead_keys(con):
    return {r[0] for r in con.execute("SELECT company_key FROM dim_dead_company")}


def apply_dead(con):
    """Deactivate every active company (and its locations) whose key is in dim_dead_company. Returns the count."""
    con.execute("""UPDATE dim_company_location SET is_active = 0 WHERE is_active = 1 AND company_id IN
                   (SELECT company_id FROM dim_company WHERE company_key IN (SELECT company_key FROM dim_dead_company))""")
    return con.execute("""UPDATE dim_company SET is_active = 0 WHERE is_active = 1
                          AND company_key IN (SELECT company_key FROM dim_dead_company)""").rowcount


def mark_dead(con, source_key, dead, reason):
    """Record companies a data source reports as dead: dead = [(company_key, name)]. Returns how many were new."""
    s = SOURCES[source_key]
    sid = con.execute("SELECT source_id FROM dim_source WHERE source_name = ? AND city = ?", (s["source_name"], s["city"])).fetchone()[0]
    new = 0
    with con:
        for key, name in dead:
            new += con.execute("""INSERT OR IGNORE INTO dim_dead_company (company_key, name, source_id, reason, detector) VALUES (?, ?, ?, ?, ?)""",
                               (key, name, sid, reason, s["source_name"])).rowcount
        apply_dead(con)
    return new


def record_dead(con, dead, detector):
    """Record companies a detector found closed: dead = [(company_key, name, reason)]. Returns (newly recorded,
    companies deactivated). Already-listed companies keep their first detector and reason."""
    new = 0
    with con:
        for key, name, reason in dead:
            new += con.execute("""INSERT OR IGNORE INTO dim_dead_company (company_key, name, source_id, reason, detector) VALUES (?, ?, NULL, ?, ?)""",
                               (key, name, reason, detector)).rowcount
        deactivated = apply_dead(con)
    return new, deactivated


def strip_mine(con, old, mine):
    """Company vanished from techmap/gov: if another source still lists it, drop only our GUID and keep it active."""
    others = [g for g in json.loads(old["source_guids"]) if g not in mine]
    if others:
        con.execute("UPDATE dim_company SET source_guids = ? WHERE company_id = ?", (json.dumps(others), old["company_id"]))
    return bool(others)


def import_rows(con, rows, run_type, statuses=None, cache=None):
    """Sync a full list of company rows (companies.json row shape) into the DB.

    One transaction. Returns the change counts; the caller prints them.
    """
    statuses, cache = statuses or {}, cache or {}
    dead = dead_keys(con)
    dead_skipped = sum(company_key(r["id"]) in dead for r in rows)
    rows = [r for r in rows if company_key(r["id"]) not in dead]  # known-dead companies never (re)enter
    started = now()
    with con:  # one transaction: commit on success, roll back on any error
        run_id = con.execute("INSERT INTO fact_etl_run (run_type, started_at, run_status) VALUES (?, ?, 'running')",
                             (run_type, started)).lastrowid

        # sources (seed only: edits made in the DB are kept)
        source_ids, source_guids = {}, {}
        for k, s in SOURCES.items():
            con.execute("""INSERT OR IGNORE INTO dim_source (source_name, city, source_url, license, description)
                           VALUES (:source_name, :city, :source_url, :license, :description)""", s)
            source_ids[k], source_guids[k] = con.execute(
                "SELECT source_id, source_guid FROM dim_source WHERE source_name = ? AND city = ?",
                (s["source_name"], s["city"])).fetchone()

        cats = dim_ids(con, "dim_category", "category_name", {nz(r["category"]) for r in rows} - {None})
        sizes = dim_ids(con, "dim_size", "size_name", {nz(r["size"]) for r in rows} - {None})
        cities = dim_ids(con, "dim_city", "city_name", {city_of(r) for r in rows} - {None})

        # companies: one per company_key, attributes taken from its first row
        # This run only covers techmap + gov. Companies also supplied by other sources (guidestar)
        # keep those GUIDs, and are not deactivated just because techmap/gov dropped them.
        mine = {source_guids["techmap"], source_guids["gov"]}
        prior = {r["company_key"]: json.loads(r["source_guids"]) for r in con.execute("SELECT company_key, source_guids FROM dim_company")}
        companies, locations, company_source = {}, {}, {}
        for r in rows:
            ck = company_key(r["id"])
            companies.setdefault(ck, dict(
                name=r["name"], description=nz(r["description"]),
                category_id=cats.get(nz(r["category"])), size_id=sizes.get(nz(r["size"])),
                website_url=nz(r["website"]), careers_url=nz(r["careers"]), linkedin_url=nz(r["linkedin"]),
                is_multinational=int(bool(r["multinational"])),
                source_guids=None))
            g = source_guids["gov" if ck.startswith(GOV_PREFIX) else "techmap"]
            companies[ck]["source_guids"] = json.dumps([*(x for x in prior.get(ck, []) if x not in mine), g])
            company_source[ck] = source_ids["gov" if ck.startswith(GOV_PREFIX) else "techmap"]
        c_new, c_upd, c_rem, company_ids = sync(
            con, "dim_company", "company_key", "company_id", companies,
            ["name", "description", "category_id", "size_id", "website_url", "careers_url", "linkedin_url", "is_multinational", "source_guids"],
            on_missing=lambda old: strip_mine(con, old, mine))

        # An address edited by hand (or fixed by the address agent) no longer matches the fingerprint of what a
        # loader last wrote. Such a location is "locked": its address columns are never overwritten.
        current = {r["location_key"]: r for r in con.execute(
            f"SELECT location_key, src_address_hash, {', '.join(ADDR_COLS)} FROM dim_company_location")}
        locked = 0
        for r in rows:
            lat, lon = r.get("lat"), r.get("lon")
            ok = lat is not None and lon is not None
            vals = dict(
                company_id=company_ids[company_key(r["id"])], city_id=cities.get(city_of(r)),
                street_name=nz(r.get("street")), house_number=nz(r.get("house_number")),
                address_text=nz(r["address"]), lat=float(lat) if ok else None, lon=float(lon) if ok else None,
                is_address_ok=int(ok), address_issue=None if ok else (r.get("issue") or "address could not be located"))
            old = current.get(r["id"])
            if old is not None and old["src_address_hash"] and addr_hash(old) != old["src_address_hash"]:
                vals.update({c: old[c] for c in ADDR_COLS}, src_address_hash=old["src_address_hash"])
                locked += 1
            else:
                vals["src_address_hash"] = addr_hash(vals)
            locations[r["id"]] = vals
        l_new, l_upd, l_rem, location_ids = sync(
            con, "dim_company_location", "location_key", "location_id", locations,
            ["company_id", "city_id", "street_name", "house_number", "address_text", "lat", "lon", "is_address_ok", "address_issue", "src_address_hash"],
            on_missing=lambda old: old["location_key"].startswith((GS_PREFIX, PIT_PREFIX)))

        # company <-> source links, refreshing last_seen_at for everything present now
        t = now()
        for ck, sid in company_source.items():
            con.execute("""INSERT INTO bridge_company_source (company_id, source_id, first_seen_at, last_seen_at)
                           VALUES (?, ?, ?, ?)
                           ON CONFLICT (company_id, source_id) DO UPDATE SET last_seen_at = excluded.last_seen_at""",
                        (company_ids[ck], sid, t, t))

        # status history (one event per status.json entry; re-runs add nothing)
        skipped = 0
        for key, st in statuses.items():
            if key not in location_ids:
                skipped += 1
                continue
            con.execute("INSERT OR IGNORE INTO fact_status_event (location_id, status, status_at) VALUES (?, ?, ?)",
                        (location_ids[key], st["status"], st["at"]))

        # geocode cache
        for q, e in cache.items():
            con.execute("""INSERT INTO geocode_cache (query_text, lat, lon, miss_at) VALUES (?, ?, ?, ?)
                           ON CONFLICT (query_text) DO UPDATE SET lat = excluded.lat, lon = excluded.lon, miss_at = excluded.miss_at
                           WHERE lat IS NOT excluded.lat OR lon IS NOT excluded.lon OR miss_at IS NOT excluded.miss_at""",
                        (q, e.get("lat"), e.get("lon"), e.get("miss_at")))

        apply_dead(con)
        con.execute("""UPDATE fact_etl_run SET finished_at = ?, run_status = 'success',
                       companies_new = ?, companies_updated = ?, companies_removed = ?,
                       locations_new = ?, locations_updated = ?, locations_removed = ?, note = ?
                       WHERE run_id = ?""",
                    (now(), c_new, c_upd, c_rem, l_new, l_upd, l_rem,
                     f"{len(rows)} rows; {dead_skipped} skipped as dead" + (f"; {skipped} status entries had no matching location" if skipped else ""),
                     run_id))

    return dict(locked=locked, dead_skipped=dead_skipped, c_new=c_new, c_upd=c_upd, c_rem=c_rem, l_new=l_new, l_upd=l_upd, l_rem=l_rem, skipped=skipped)


def main():
    """One-off import of the legacy JSON files (the app itself no longer uses them)."""
    rows = json.loads((DATA / "companies.json").read_text(encoding="utf-8"))
    sf, cf = DATA / "status.json", DATA / "geocode_cache.json"
    con = connect()
    r = import_rows(con, rows, "json_import",
                    json.loads(sf.read_text(encoding="utf-8")) if sf.exists() else {},
                    json.loads(cf.read_text(encoding="utf-8")) if cf.exists() else {})
    print(f"companies: {r['c_new']} new, {r['c_upd']} updated, {r['c_rem']} removed")
    print(f"locations: {r['l_new']} new, {r['l_upd']} updated, {r['l_rem']} removed")
    if r["skipped"]:
        print(f"WARNING: {r['skipped']} status entries point at unknown locations (skipped)")


if __name__ == "__main__":
    main()
