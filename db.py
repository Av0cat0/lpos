"""SQLite connection + schema setup for JobRadar (stdlib only).

    from db import connect
    with connect() as con: ...

SQLite is used because it is a single file, needs no server, ships with Python and is
plenty for ~10k rows. The schema is plain SQL (schema.sql), so moving to PostgreSQL
later is mostly a matter of changing types and the timestamp default.
"""
import re
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "data" / "jobradar.db"
SCHEMA = Path(__file__).parent / "schema.sql"

# Tables with an updated_at column; a trigger keeps it current on every UPDATE.
UPDATED_AT_TABLES = [
    "dim_source", "dim_category", "dim_size", "dim_city", "dim_company",
    "dim_company_location", "bridge_company_source", "geocode_cache",
]


def connect(path=DB_PATH):
    path.parent.mkdir(exist_ok=True)
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")   # per connection, off by default in SQLite
    con.execute("PRAGMA journal_mode = WAL")  # readers (the web app) don't block the updater
    init_schema(con)
    return con


def _create_sql(table):
    """The CREATE TABLE statement for `table` from schema.sql."""
    pattern = r"CREATE TABLE IF NOT EXISTS " + table + r" \(.*?\n\);"
    m = re.search(pattern, SCHEMA.read_text(encoding="utf-8"), re.S)
    return m.group(0)


def _has_col(con, table, col):
    return any(r[1] == col for r in con.execute(f"PRAGMA table_info({table})"))


def migrate(con):
    """One-off upgrade of a pre-GUID database: rebuild dim_source / dim_company with the new columns.

    SQLite can't add a NOT NULL column without a constant default, so the tables are rebuilt
    (create new, copy, drop old, rename). Views are dropped first and re-created by schema.sql.
    """
    exists = lambda t: con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
    if not exists("dim_source") or (_has_col(con, "dim_source", "source_guid") and _has_col(con, "dim_company", "source_guids")):
        return
    con.commit()
    con.execute("PRAGMA foreign_keys = OFF")
    try:
        con.execute("BEGIN")
        for (v,) in con.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall():
            con.execute(f"DROP VIEW {v}")
        if not _has_col(con, "dim_source", "source_guid"):
            con.execute(_create_sql("dim_source").replace("dim_source (", "dim_source_new (", 1))
            con.execute("""INSERT INTO dim_source_new (source_id, source_name, city, source_url, license, description, is_active, created_at, updated_at)
                           SELECT source_id, source_name, city, source_url, license, description, is_active, created_at, updated_at FROM dim_source""")
            con.execute("DROP TABLE dim_source")
            con.execute("ALTER TABLE dim_source_new RENAME TO dim_source")
        if not _has_col(con, "dim_company", "source_guids"):
            con.execute(_create_sql("dim_company").replace("dim_company (", "dim_company_new (", 1))
            con.execute("""INSERT INTO dim_company_new (company_id, company_key, name, description, category_id, size_id, website_url,
                               careers_url, linkedin_url, is_multinational, source_guids, is_active, created_at, updated_at)
                           SELECT c.company_id, c.company_key, c.name, c.description, c.category_id, c.size_id, c.website_url,
                               c.careers_url, c.linkedin_url, c.is_multinational,
                               (SELECT json_group_array(s.source_guid) FROM bridge_company_source b
                                  JOIN dim_source s ON s.source_id = b.source_id WHERE b.company_id = c.company_id),
                               c.is_active, c.created_at, c.updated_at FROM dim_company c""")
            con.execute("DROP TABLE dim_company")
            con.execute("ALTER TABLE dim_company_new RENAME TO dim_company")
        bad = con.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise sqlite3.IntegrityError(f"foreign key problems after migration: {bad[:3]}")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.execute("PRAGMA foreign_keys = ON")


def init_schema(con):
    migrate(con)
    con.executescript(SCHEMA.read_text(encoding="utf-8"))
    for t in UPDATED_AT_TABLES:
        # WHEN guard: only bump when the UPDATE didn't set updated_at itself (no loops).
        con.execute(f"""
            CREATE TRIGGER IF NOT EXISTS trg_{t}_updated_at AFTER UPDATE ON {t}
            FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at
            BEGIN
                UPDATE {t} SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE rowid = NEW.rowid;
            END""")
    con.commit()


def current_rows(con):
    """All active locations in the old companies.json row shape (plus status)."""
    out = []
    for r in con.execute("SELECT * FROM v_company_location_flat"):
        d = dict(r)
        d["multinational"], d["approx"] = bool(d["multinational"]), bool(d["approx"])
        for k in ("description", "careers", "linkedin", "address", "street_name", "house_number", "city"):
            d[k] = d[k] or ""
        d["size"], d["category"], d["website"] = d["size"] or "", d["category"] or "", d["website"] or ""
        d["street"] = d.pop("street_name")
        out.append(d)
    return out


def load_cache(con):
    """geocode_cache table -> {query: {'lat','lon'} | {'miss_at'}}"""
    return {r["query_text"]: ({"lat": r["lat"], "lon": r["lon"]} if r["lat"] is not None else {"miss_at": r["miss_at"]})
            for r in con.execute("SELECT * FROM geocode_cache")}


def save_cache(con, cache):
    with con:
        for q, e in cache.items():
            con.execute("""INSERT INTO geocode_cache (query_text, lat, lon, miss_at) VALUES (?, ?, ?, ?)
                           ON CONFLICT (query_text) DO UPDATE SET lat = excluded.lat, lon = excluded.lon, miss_at = excluded.miss_at
                           WHERE lat IS NOT excluded.lat OR lon IS NOT excluded.lon OR miss_at IS NOT excluded.miss_at""",
                        (q, e.get("lat"), e.get("lon"), e.get("miss_at")))


def backup_to(con, dest):
    """Consistent copy of the live DB (safe while the web app has it open)."""
    out = sqlite3.connect(dest)
    with out:
        con.backup(out)
    out.close()
