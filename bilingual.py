"""Hebrew <-> English names and addresses, to improve geocoding and to catch duplicates across languages.

    python bilingual.py names        # every company's name in both languages (+ match keys); registry legal names
    python bilingual.py streets      # Hebrew/English street pairs from OpenStreetMap  (--limit=N, resumable, 1 request/s)
    python bilingual.py cities       # Hebrew/English city pairs; folds English-named cities into the Hebrew ones
    python bilingual.py duplicates   # companies that may be the same company, found through either language
    python bilingual.py              # names + duplicates (the quick, offline-ish steps)

Idempotent: safe to run after every data update.
"""
import re
import sys
import time
from collections import Counter

import requests

import names as N
from db import connect

REGISTRY_API = "https://data.gov.il/api/3/action/datastore_search"
REGISTRY_RESOURCE = "f004176c-b85f-4542-8901-7b3176f9a054"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
HEADERS = {"User-Agent": "JobRadar/1.0 (hitech company finder)"}


def clean_registry_name(s):
    """The registry spells the quote in בע"מ as '~' and pads with spaces."""
    return " ".join((s or "").replace("~", '"').split())


# ------------------------------------------------------------------ company names

def registry_names(numbers, batch=150):
    """{company number: (hebrew legal name, english legal name)} from the Companies Registry."""
    out = {}
    for i in range(0, len(numbers), batch):
        chunk = numbers[i:i + batch]
        for attempt in range(3):
            try:
                r = requests.post(REGISTRY_API, json={"resource_id": REGISTRY_RESOURCE, "filters": {"מספר חברה": chunk}, "limit": batch,
                                                       "fields": ["מספר חברה", "שם חברה", "שם באנגלית"]}, headers=HEADERS, timeout=60)
                r.raise_for_status()
                for x in r.json()["result"]["records"]:
                    out[int(x["מספר חברה"])] = (clean_registry_name(x.get("שם חברה")), clean_registry_name(x.get("שם באנגלית")))
                break
            except (requests.RequestException, KeyError, ValueError):
                if attempt == 2:
                    raise
                time.sleep(3)
    return out


def put_name(con, company_id, lang, name, kind, source):
    """Insert or refresh one (company, language, kind) name with its keys. Returns True if something changed."""
    keys = (N.name_key(name), N.core_key(name), N.skeleton_key(name))
    old = con.execute("SELECT name, name_key FROM dim_company_name WHERE company_id = ? AND lang = ? AND kind = ?", (company_id, lang, kind)).fetchone()
    if old and old["name"] == name:
        return False
    if old:
        con.execute("""UPDATE dim_company_name SET name = ?, name_key = ?, core_key = ?, skeleton_key = ?, source = ?
                       WHERE company_id = ? AND lang = ? AND kind = ?""", (name, *keys, source, company_id, lang, kind))
    else:
        con.execute("""INSERT INTO dim_company_name (company_id, lang, name, kind, name_key, core_key, skeleton_key, source)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""", (company_id, lang, name, kind, *keys, source))
    return True


def run_names(con):
    companies = con.execute("SELECT company_id, company_key, name FROM dim_company WHERE is_active = 1").fetchall()
    added = 0
    with con:
        for c in companies:
            lang = N.script(c["name"])
            if lang in ("he", "en") and put_name(con, c["company_id"], lang, c["name"], "display", "data source"):
                added += 1
    print(f"names: {len(companies)} active companies, {added} display names added or refreshed")

    # registry legal names, for companies that have a company number and no legal name yet
    have = {r[0] for r in con.execute("SELECT DISTINCT company_id FROM dim_company_name WHERE kind = 'legal'")}
    todo = {int(c["company_key"]): c["company_id"] for c in companies if re.fullmatch(r"\d{9}", c["company_key"]) and c["company_id"] not in have}
    if todo:
        print(f"  asking the Companies Registry for the legal names of {len(todo)} companies...", flush=True)
        found = registry_names(list(todo))
        n = 0
        with con:
            for num, (he, en) in found.items():
                cid = todo[num]
                if he and N.script(he) == "he":
                    n += put_name(con, cid, "he", he, "legal", "registry")
                if en and N.script(en) == "en":
                    n += put_name(con, cid, "en", en, "legal", "registry")
        print(f"  {len(found)} found in the registry, {n} legal names stored ({len(todo) - len(found)} not in the registry)")

    # the same record carries both languages: the display name fills its own language, the legal name the other
    with con:
        changed = con.execute("""
            UPDATE dim_company SET
              name_he = (SELECT name FROM dim_company_name n WHERE n.company_id = dim_company.company_id AND n.lang = 'he' ORDER BY n.kind = 'display' DESC LIMIT 1),
              name_en = (SELECT name FROM dim_company_name n WHERE n.company_id = dim_company.company_id AND n.lang = 'en' ORDER BY n.kind = 'display' DESC LIMIT 1)
            WHERE is_active = 1 AND (
              name_he IS NOT (SELECT name FROM dim_company_name n WHERE n.company_id = dim_company.company_id AND n.lang = 'he' ORDER BY n.kind = 'display' DESC LIMIT 1)
              OR name_en IS NOT (SELECT name FROM dim_company_name n WHERE n.company_id = dim_company.company_id AND n.lang = 'en' ORDER BY n.kind = 'display' DESC LIMIT 1))""").rowcount
    both, he_only, en_only = (con.execute(f"SELECT COUNT(*) FROM dim_company WHERE is_active = 1 AND {w}").fetchone()[0] for w in
                              ("name_he IS NOT NULL AND name_en IS NOT NULL", "name_he IS NOT NULL AND name_en IS NULL", "name_he IS NULL AND name_en IS NOT NULL"))
    print(f"  name_he/name_en updated on {changed} companies. Active companies with both languages: {both}, Hebrew only: {he_only}, English only: {en_only}")


# ------------------------------------------------------------------ streets and cities (OpenStreetMap)

_last = 0.0


def nominatim(q, **extra):
    global _last
    wait = 1.1 - (time.time() - _last)
    if wait > 0:
        time.sleep(wait)
    _last = time.time()
    try:
        r = requests.get(NOMINATIM, params={"q": q, "format": "json", "countrycodes": "il", "limit": 3, "namedetails": 1, "accept-language": "he", **extra},
                         headers=HEADERS, timeout=20)
        r.raise_for_status()
        return r.json()
    except requests.RequestException:
        return None  # network trouble: not the same as "no such place"


def run_streets(con, limit):
    done = {(r[0], r[1]) for r in con.execute("SELECT city_id, name_he FROM dim_street_alias")}
    rows = con.execute("""SELECT l.street_name, l.city_id, ci.city_name, COUNT(*) n FROM dim_company_location l JOIN dim_city ci USING (city_id)
                          WHERE l.is_active = 1 AND l.is_address_ok = 1 AND l.street_name IS NOT NULL GROUP BY l.street_name, l.city_id
                          ORDER BY n DESC""").fetchall()
    todo = [r for r in rows if N.script(r["street_name"]) == "he" and N.script(r["city_name"]) == "he" and (r["city_id"], r["street_name"]) not in done]
    if limit:
        todo = todo[:limit]
    print(f"streets: {len(rows)} distinct street/city pairs with exact addresses, {len(todo)} still to pair...", flush=True)
    paired = missed = 0
    for i, r in enumerate(todo, 1):
        res = nominatim(f"{r['street_name']}, {r['city_name']}")
        if res is None:
            continue  # try again next run
        en = None
        for x in res:
            nd = x.get("namedetails") or {}
            if x.get("class") == "highway" and N.street_key_he(nd.get("name", "")) == N.street_key_he(r["street_name"]):
                en = nd.get("name:en") or nd.get("int_name")
                break
        with con:
            con.execute("""INSERT OR IGNORE INTO dim_street_alias (city_id, name_he, name_en, key_he, skeleton_key, source) VALUES (?, ?, ?, ?, ?, ?)""",
                        (r["city_id"], r["street_name"], en, N.street_key_he(r["street_name"]), N.street_skeleton(r["street_name"]), "osm" if en else "osm-no-english"))
        paired += bool(en)
        missed += not en
        if i % 50 == 0:
            print(f"  {i}/{len(todo)} looked up ({paired} with an English name)", flush=True)
    print(f"streets: {paired} paired, {missed} without an English name in OSM; dim_street_alias holds "
          f"{con.execute('SELECT COUNT(*) FROM dim_street_alias WHERE name_en IS NOT NULL').fetchone()[0]} Hebrew/English pairs")


def run_cities(con, limit):
    cities = con.execute("SELECT city_id, city_name FROM dim_city WHERE city_name_he IS NULL OR city_name_en IS NULL").fetchall()
    if limit:
        cities = cities[:limit]
    print(f"cities: {len(cities)} to pair...", flush=True)
    paired = refused = 0
    for r in cities:
        name = r["city_name"]
        res = nominatim(f"{name}, ישראל" if N.script(name) == "he" else f"{name}, Israel")
        if res is None:
            continue
        for x in res:
            nd = x.get("namedetails") or {}
            if x.get("class") not in ("place", "boundary"):
                continue
            he, en = nd.get("name:he") or nd.get("name"), nd.get("name:en")
            if not he or not en:
                continue
            given = he if N.script(name) == "he" else en
            # accept only if the pair really is this city: the name we hold sounds like the name OSM gives
            if N.street_skeleton(name) == N.street_skeleton(given) or N.street_key_he(name) == N.street_key_he(given):
                with con:
                    con.execute("UPDATE dim_city SET city_name_he = ?, city_name_en = ? WHERE city_id = ?", (he, en, r["city_id"]))
                paired += 1
                break
        else:
            refused += 1
    print(f"cities: {paired} paired, {refused} left alone (no confident match)")
    fold_cities(con)


def fold_cities(con):
    """English-named city rows whose Hebrew name is known: merge into the Hebrew row (or rename when there is none)."""
    merged = renamed = 0
    with con:
        for r in con.execute("SELECT city_id, city_name, city_name_he, city_name_en FROM dim_city WHERE city_name_he IS NOT NULL").fetchall():
            if N.script(r["city_name"]) != "en" or r["city_name_he"] == r["city_name"]:
                continue
            target = con.execute("SELECT city_id FROM dim_city WHERE city_name = ?", (r["city_name_he"],)).fetchone()
            if target:
                con.execute("UPDATE dim_company_location SET city_id = ? WHERE city_id = ?", (target["city_id"], r["city_id"]))
                con.execute("UPDATE dim_street_alias SET city_id = ? WHERE city_id = ? AND NOT EXISTS (SELECT 1 FROM dim_street_alias a WHERE a.city_id = ? AND a.name_he = dim_street_alias.name_he)",
                            (target["city_id"], r["city_id"], target["city_id"]))
                con.execute("DELETE FROM dim_street_alias WHERE city_id = ?", (r["city_id"],))
                con.execute("UPDATE dim_city SET city_name_en = COALESCE(city_name_en, ?), city_name_he = COALESCE(city_name_he, city_name) WHERE city_id = ?",
                            (r["city_name_en"] or r["city_name"], target["city_id"]))
                con.execute("DELETE FROM dim_city WHERE city_id = ?", (r["city_id"],))
                merged += 1
            else:
                con.execute("UPDATE dim_city SET city_name = ?, city_name_en = COALESCE(city_name_en, ?) WHERE city_id = ?", (r["city_name_he"], r["city_name"], r["city_id"]))
                renamed += 1
    print(f"cities: {merged} English-named rows merged into their Hebrew city, {renamed} renamed to Hebrew")


# ------------------------------------------------------------------ duplicates

def run_duplicates(con, show=6):
    rows = con.execute("SELECT * FROM v_possible_duplicates").fetchall()
    # one line per pair: its strongest evidence
    order = {"very likely": 0, "likely": 1, "possible": 2, "weak": 3}
    best = {}
    for r in rows:
        k = (r["company_a"], r["company_b"])
        if k not in best or order[r["strength"]] < order[best[k]["strength"]]:
            best[k] = r
    by = Counter(r["strength"] for r in best.values())
    print(f"duplicates: {len(best)} company pairs may be the same company: " + ", ".join(f"{by[s]} {s}" for s in order if by[s]))
    types = Counter(r["match_type"] for r in rows)
    print(f"  found through: {dict(types)}")
    for strength in ("very likely", "likely", "possible"):
        sample = [r for r in best.values() if r["strength"] == strength][:show]
        if sample:
            print(f"  {strength}:")
            for r in sample:
                print(f"    {r['name_a']!r:36} ({r['key_a']})  <->  {r['name_b']!r:36} ({r['key_b']})  [{r['match_type']}]")
    return best


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    opt = dict(a.lstrip("-").split("=", 1) for a in argv if a.startswith("--") and "=" in a)
    limit = int(opt["limit"]) if "limit" in opt else None
    what = args[0] if args else "default"
    con = connect()
    if what in ("names", "default", "all"):
        run_names(con)
    if what in ("cities", "all"):
        run_cities(con, limit)
    if what in ("streets", "all"):
        run_streets(con, limit)
    if what in ("duplicates", "default", "all"):
        run_duplicates(con)


if __name__ == "__main__":
    main(sys.argv[1:])
