"""Load data/guidestar_raw.json (Guidestar, Tel Aviv hi-tech companies) into the DB.

Merge-aware: a company already in the DB (same company number) keeps its row and just gets the
Guidestar GUID appended to source_guids; unknown companies are inserted. Nothing from other
sources is deactivated. Addresses are geocoded through the shared cache (street first, then the
no city-level fallback: an address that can't be located is stored with is_address_ok = 0 and no
coordinates). Resumable and idempotent.

    python load_guidestar.py
"""
import json
from pathlib import Path

from build_data import resolve
from db import ADDR_COLS, addr_hash, connect, load_cache, save_cache
from load_db import GS_PREFIX, SOURCES, apply_dead, dead_keys, dim_ids, mark_dead, now, nz

RAW = Path(__file__).parent / "data" / "guidestar_raw.json"
CITY = "תל אביב-יפו"
CATEGORY = "High-tech"  # Guidestar BusinessLine 'היי טק'


def main():
    raw = json.loads(RAW.read_text(encoding="utf-8"))
    con = connect()
    # Guidestar itself flags dead entries; record them, then skip every known-dead company.
    mark_dead(con, "guidestar", [(g["regNum"], g["Name"]) for g in raw
                                 if g.get("isDeleted") or g.get("IsActive") is False or g.get("Status") not in (None, "1000")],
              "reported deleted/inactive by Guidestar")
    dead = dead_keys(con)
    skipped_dead = sum(g["regNum"] in dead for g in raw)
    raw = [g for g in raw if g["regNum"] not in dead]
    cache = load_cache(con)

    # 1. coordinates
    places = {}
    todo = []
    for g in raw:
        street = " ".join(p for p in (nz(g.get("addressStreet")), nz(g.get("addressHouseNum"))) if p)
        todo.append((g, street))
    try:
        for i, (g, street) in enumerate(todo, 1):
            places[g["regNum"]] = resolve(cache, f"{street}, {CITY}") if street else None
            if i % 25 == 0:
                print(f"  geocoded {i}/{len(todo)}", flush=True)
                save_cache(con, cache)
    finally:
        save_cache(con, cache)

    # 2. merge
    s = SOURCES["guidestar"]
    t = now()
    stats = dict(new=0, merged=0, loc_new=0, loc_skipped=0)
    with con:
        sid, guid = con.execute("SELECT source_id, source_guid FROM dim_source WHERE source_name = ? AND city = ?",
                                (s["source_name"], s["city"])).fetchone()
        run_id = con.execute("INSERT INTO fact_etl_run (run_type, started_at, run_status) VALUES ('guidestar_load', ?, 'running')", (t,)).lastrowid
        cat = dim_ids(con, "dim_category", "category_name", {CATEGORY})[CATEGORY]
        city = dim_ids(con, "dim_city", "city_name", {CITY})[CITY]
        for g in raw:
            ck, name = g["regNum"], g["Name"]
            row = con.execute("SELECT company_id, source_guids FROM dim_company WHERE company_key = ?", (ck,)).fetchone()
            if row:
                guids = json.loads(row["source_guids"])
                if guid not in guids:
                    con.execute("UPDATE dim_company SET source_guids = ? WHERE company_id = ?", (json.dumps([*guids, guid]), row["company_id"]))
                con.execute("UPDATE dim_company SET is_active = 1 WHERE company_id = ? AND is_active = 0", (row["company_id"],))
                cid = row["company_id"]
                stats["merged"] += 1
            else:
                cid = con.execute("""INSERT INTO dim_company (company_key, name, description, category_id, source_guids)
                                     VALUES (?, ?, ?, ?, ?)""",
                                  (ck, name, nz(g.get("BusinessEssence")), cat, json.dumps([guid]))).lastrowid
                stats["new"] += 1
            con.execute("""INSERT INTO bridge_company_source (company_id, source_id, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?)
                           ON CONFLICT (company_id, source_id) DO UPDATE SET last_seen_at = excluded.last_seen_at""", (cid, sid, t, t))

            place = places.get(ck)
            street, num = nz(g.get("addressStreet")), nz(g.get("addressHouseNum"))
            lat, lon = place if place else (None, None)
            issue = None if place else ("street not found by geocoder" if street else "no street address in source")
            same = street and con.execute("""SELECT 1 FROM dim_company_location WHERE company_id = ? AND is_active = 1 AND city_id = ?
                                  AND street_name IS ? AND house_number IS ? AND is_address_ok = 1""", (cid, city, street, num)).fetchone()
            if same:  # this company already has this exact address from another source
                stats["loc_skipped"] += 1
                continue
            addr = f"{street} {num}, {CITY}" if street and num else f"{street}, {CITY}" if street else CITY
            vals = dict(city_id=city, street_name=street, house_number=num, address_text=addr, lat=lat, lon=lon,
                        is_address_ok=int(place is not None), address_issue=issue)
            key = GS_PREFIX + ck
            old = con.execute(f"SELECT src_address_hash, is_active, {', '.join(ADDR_COLS)} FROM dim_company_location WHERE location_key = ?",
                              (key,)).fetchone()
            if old is None:
                names = ["location_key", "company_id", *ADDR_COLS, "src_address_hash"]
                marks = ", ".join("?" * len(names))
                con.execute(f"INSERT INTO dim_company_location ({', '.join(names)}) VALUES ({marks})",
                            [key, cid, *(vals[c] for c in ADDR_COLS), addr_hash(vals)])
                stats["loc_new"] += 1
            elif old["src_address_hash"] and addr_hash(old) != old["src_address_hash"]:
                stats["loc_locked"] = stats.get("loc_locked", 0) + 1  # edited by hand / fixed by the agent: keep it
            elif addr_hash(old) != addr_hash(vals) or not old["is_active"]:
                sets = ", ".join(f"{c} = ?" for c in [*ADDR_COLS, "src_address_hash"])
                con.execute(f"UPDATE dim_company_location SET {sets}, is_active = 1 WHERE location_key = ?",
                            [*(vals[c] for c in ADDR_COLS), addr_hash(vals), key])
        con.execute("""UPDATE fact_etl_run SET finished_at = ?, run_status = 'success', companies_new = ?, locations_new = ?, note = ? WHERE run_id = ?""",
                    (now(), stats["new"], stats["loc_new"], f"{len(raw)} guidestar rows; {stats['merged']} merged into existing companies", run_id))
        apply_dead(con)
    print(stats, f"skipped {skipped_dead} dead")


if __name__ == "__main__":
    main()
