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

from db import connect

DATA = Path(__file__).parent / "data"
GOV_PREFIX = "gov-"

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


def sync(con, table, key_col, pk_col, incoming, cols):
    """Upsert `incoming` ({key: {col: value}}) into `table`. Returns (new, updated, removed, ids).

    Existing rows are compared column by column and only UPDATEd when something differs
    (so updated_at means "really changed"). Keys not in `incoming` get is_active = 0.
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
            con.execute(f"UPDATE {table} SET is_active = 0 WHERE {pk_col} = ?", (old[pk_col],))
            removed += 1
    ids = {r[key_col]: r[pk_col] for r in con.execute(f"SELECT {key_col}, {pk_col} FROM {table}")}
    return new, updated, removed, ids


def import_rows(con, rows, run_type, statuses=None, cache=None):
    """Sync a full list of company rows (companies.json row shape) into the DB.

    One transaction. Returns the change counts; the caller prints them.
    """
    statuses, cache = statuses or {}, cache or {}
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
        companies, locations, company_source = {}, {}, {}
        for r in rows:
            ck = company_key(r["id"])
            companies.setdefault(ck, dict(
                name=r["name"], description=nz(r["description"]),
                category_id=cats.get(nz(r["category"])), size_id=sizes.get(nz(r["size"])),
                website_url=nz(r["website"]), careers_url=nz(r["careers"]), linkedin_url=nz(r["linkedin"]),
                is_multinational=int(bool(r["multinational"])),
                source_guids=json.dumps([source_guids["gov" if ck.startswith(GOV_PREFIX) else "techmap"]])))
            company_source[ck] = source_ids["gov" if ck.startswith(GOV_PREFIX) else "techmap"]
        c_new, c_upd, c_rem, company_ids = sync(
            con, "dim_company", "company_key", "company_id", companies,
            ["name", "description", "category_id", "size_id", "website_url", "careers_url", "linkedin_url", "is_multinational", "source_guids"])

        for r in rows:
            locations[r["id"]] = dict(
                company_id=company_ids[company_key(r["id"])], city_id=cities.get(city_of(r)),
                street_name=nz(r.get("street")), house_number=nz(r.get("house_number")),
                address_text=nz(r["address"]), lat=float(r["lat"]), lon=float(r["lon"]), is_approx=int(bool(r["approx"])))
        l_new, l_upd, l_rem, location_ids = sync(
            con, "dim_company_location", "location_key", "location_id", locations,
            ["company_id", "city_id", "street_name", "house_number", "address_text", "lat", "lon", "is_approx"])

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

        con.execute("""UPDATE fact_etl_run SET finished_at = ?, run_status = 'success',
                       companies_new = ?, companies_updated = ?, companies_removed = ?,
                       locations_new = ?, locations_updated = ?, locations_removed = ?, note = ?
                       WHERE run_id = ?""",
                    (now(), c_new, c_upd, c_rem, l_new, l_upd, l_rem,
                     f"{len(rows)} json rows; {skipped} status entries had no matching location" if skipped else f"{len(rows)} json rows",
                     run_id))

    return dict(c_new=c_new, c_upd=c_upd, c_rem=c_rem, l_new=l_new, l_upd=l_upd, l_rem=l_rem, skipped=skipped)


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
