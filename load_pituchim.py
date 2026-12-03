"""Load data/pituchim_raw.json (see fetch_pituchim.py) into the DB - Israeli companies only.

* A card is "in Israel" when any of its locations is an Israeli place (foreign-only and
  location-less cards are skipped).
* Duplicate = same normalised company name as a company already in the DB (the category breaks
  ties when several share the name). Duplicates are merged: the Pituchim GUID is appended to
  source_guids and a bridge row is added; nothing else is touched.
* New companies get one location per Israeli city on the card. Pituchim has no street data, so
  these are problematic addresses (is_address_ok = 0, no coordinates) for the address agent.
Idempotent.   python load_pituchim.py
"""
import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

from db import addr_hash, connect
from load_db import PIT_PREFIX, SOURCES, apply_dead, dim_ids, now, nz

RAW = Path(__file__).parent / "data" / "pituchim_raw.json"

# English spellings used by the site -> the canonical Hebrew city name used in dim_city.
CITY_HE = {}
for he, names in {
    "תל אביב-יפו": "Tel Aviv-Yafo|Tel Aviv|Tel Aviv-Jaffa|Tel-Aviv-Jaffa|Tel-Aviv|Tel Aviv Yafo|Jaffa|Ezor Tel Aviv",
    "הרצליה": "Herzliya|Hertsliya|Herzliya Pituach", "ירושלים": "Jerusalem|West Jerusalem", "חיפה": "Haifa",
    "פתח תקווה": "Petah Tikva|Petach-Tikva|Petah-Tikva", "רמת גן": "Ramat Gan", "רעננה": "Ra'anana|Raanana|Ra’anana",
    "נתניה": "Netanya", "רחובות": "Rehovot", "כפר סבא": "Kefar Sava|Kfar Saba|Kefar Saba",
    "ראשון לציון": "Rishon LeTsiyon|Rishon LeZion", "קיסריה": "Caesarea",
    "מודיעין-מכבים-רעות": "Modi'in-Maccabim-Re'ut|Modi'in|Modiin|Modiin-Maccabim-Reut",
    "באר שבע": "Be'er Sheva|Beer Sheva|Beersheba|Beersheva", "הוד השרון": "Hod HaSharon|Hod Hasharon",
    "יקנעם עילית": "Yokne'am Illit|Yokneam Illit|Yokneam|Yoqneam Ilit|Yokne'am Moshava", "גבעתיים": "Giv'atayim|Givatayim",
    "נס ציונה": "Ness Ziona|Nes Ziona", "בני ברק": "Bnei Brak|בני ברק",
    "ראש העין": "Rosh Haayin|Rosh Ha'ayin|Rosh HaAyin|Rosh Ha'Ayin",
    "חולון": "Holon", "רמת השרון": "Ramat HaSharon|Ramat Hasharon", "אור יהודה": "Or Yehuda", "אשדוד": "Ashdod",
    "יבנה": "Yavne", "נצרת": "Nazareth", "לוד": "Lod", "אבן יהודה": "Even Yehuda", "נשר": "Nesher",
    "בית שמש": "Bet Shemesh|Beit Shemesh", "קריית אונו": "Kiryat Ono", "אשקלון": "Ashkelon",
    "קדימה-צורן": "Kadima Zoran|Kadima|Kadima-Zoran", "קריית גת": "Kiryat Gat", "חדרה": "Hadera", "כרמיאל": "Karmiel",
    "עפולה": "Afula", "בת ים": "Bat Yam", "נהריה": "Nahariyya|Nahariya", "אילת": "Eilat",
    "יהוד-מונוסון": "Yehud-Monosson|Yehud|Yahud", "קריית שמונה": "Kiryat Shmona|Qiryat Shemona",
    "זכרון יעקב": "Zikhron Ya'akov|Zichron Yaacov", "טירת כרמל": "Tirat Carmel",
    "מגדל העמק": "Migdal HaEmek|Migdal Haemek", "נוף הגליל": "Nof HaGalil",
    "בנימינה-גבעת עדה": "Binyamina-Giv'at Ada|Binyamina|Binyamina Giv'at Ada|Binyamina - Givat Ada",
    "פרדס חנה-כרכור": "Pardes Hanna-Karkur|Pardes Hana-Karkur|Pardes Hanna", "רמלה": "Ramla", "ערד": "Arad",
    "טבריה": "Tiberias", "עכו": "Acre", "צפת": "Safed", "שדרות": "Sderot", "נתיבות": "Netivot", "דימונה": "Dimona",
    "אריאל": "Ariel|Ari'el", "מעלה אדומים": "Ma'ale Adumim", "מבשרת ציון": "Mevaseret Zion",
}.items():
    for n in names.split("|"):
        CITY_HE[n] = he

# Tokens that are not in Israel (US/foreign cities, the West Bank city Ramallah) ...
FOREIGN = set((
    "New York|San Francisco|Palo Alto|Boston|London|United States|New York City|San Jose|Mountain View|Miami|Wilmington|"
    "Austin|Sunnyvale|Washington|Newark|San Mateo|Toronto|Brooklyn|Philadelphia|Redwood City|Waltham|Los Altos|Dover|Los Angeles|"
    "Cupertino|Menlo Park|Denver|Burlington|Limassol|Chicago|Marlborough|Luxembourg|Tenafly|Hoboken|Canal Street|Cambridge|"
    "West Palm Beach|Amsterdam|Las Vegas|Santa Monica|Foster City|Woburn|Culver City|Seattle|Bridgeton|Chandler|Needham|Tampa|"
    "Chatsworth|Chesterfield|Framingham|Garden City|Evanston|Jersey City|Villa Park|Newton|Singapore|Rockville|Nashville|Omaha|"
    "Newburyport|La Jolla|Florham Park|Basel|Charlotte|Cleveland|Stockholm|Arlington|Tyler|Burtonsville|Kirkland|Lawrence|Kensington|"
    "Miami Beach|Sterling|Camarillo|Davis|Brighton|Dallas|Clifton|Harrogate|Fort Lauderdale|Kloten|Manassas|West Street / River Street|"
    "Germantown|Reno|Englewood Cliffs|Flushing|Bucharest|Parsippany-Troy Hills|Middletown|Santa Clara|Claymont|Nanuet|Atlanta|"
    "Staines-upon-Thames|Woodbury|Fremont|Paris|Hayward|Melville|Westborough|Galway|San Diego|Norwalk|North Hollywood|Vancouver|"
    "Barcelona|Rzeszow|Berkeley|Burlingame|El Segundo|Hollywood|Scottsdale|Amsterdam Zuid-Oost|Boca Raton|Zürich|Boulder|Teaneck|"
    "Hingham|Glendale|Prague|Los Gatos|North Carolina|Sanford|Herndon|Shanghai|Rankin|Asnires-sur-Seine|Billerica|Cincinnati|Ramallah"
).split("|"))
# ... and tokens that carry no location at all. Every other token is an Israeli place.
UNKNOWN = {"null", "-", "Unknown", "Undisclosed", ""}


def tokens(location):
    out = []
    for part in re.split(r"[·/]", location):
        t = re.sub(r"\s*\+\d+$", "", part).strip()
        if t:
            out.append(t)
    return out


def israeli_places(location):
    """[] when the card is not in Israel, else the distinct Israeli places (None = just 'Israel', no city)."""
    places, seen = [], set()
    for t in tokens(location):
        if t in FOREIGN or t in UNKNOWN:
            continue
        city = None if t in ("Israel", "IL") or t.startswith("Israel (") or t.endswith("District") else CITY_HE.get(t, t)
        if (city or "") not in seen:
            seen.add(city or "")
            places.append(city)
    return places


def us_headquartered(location):
    """The first-listed place is outside Israel (Pituchim lists the HQ first): 'San Francisco · Israel'."""
    t = tokens(location)
    return bool(t) and t[0] in FOREIGN


def norm_name(n):
    n = re.sub(r"\(.*?\)", " ", n.lower())
    n = re.sub(r"\b(ltd|inc|llc|labs?|technologies|technology|tech|corp|co|the)\b|בע\"מ", " ", n)
    return re.sub(r"[^a-z0-9֐-׿]", "", n)


def norm_cat(c):
    return re.sub(r"[^a-z0-9]", "", (c or "").lower())


def site_key(url):
    """host + path: several thousand cards share one aggregator host (startupim.com/company/<name>), so the host alone isn't unique."""
    u = urlsplit(url if "//" in url else "//" + url)
    return u.netloc.lower().removeprefix("www.") + u.path.rstrip("/").lower()


def main():
    raw = json.loads(RAW.read_text(encoding="utf-8"))
    con = connect()
    s = SOURCES["pituchim"]
    t = now()
    st = Counter()
    with con:
        con.execute("""INSERT OR IGNORE INTO dim_source (source_name, city, source_url, license, description)
                       VALUES (:source_name, :city, :source_url, :license, :description)""", s)
        sid, guid = con.execute("SELECT source_id, source_guid FROM dim_source WHERE source_name = ? AND city = ?",
                                (s["source_name"], s["city"])).fetchone()
        run_id = con.execute("INSERT INTO fact_etl_run (run_type, started_at, run_status) VALUES ('pituchim_load', ?, 'running')", (t,)).lastrowid

        # existing active companies by normalised name -> [(company_id, normalised category)]
        by_name = {}
        for r in con.execute("""SELECT c.company_id, c.name, cat.category_name FROM dim_company c
                                LEFT JOIN dim_category cat ON cat.category_id = c.category_id
                                WHERE c.is_active = 1 AND c.company_key NOT LIKE 'pit-%'"""):
            by_name.setdefault(norm_name(r["name"]), []).append((r["company_id"], norm_cat(r["category_name"])))
        own_keys = {r[0]: r[1] for r in con.execute("SELECT company_key, company_id FROM dim_company WHERE company_key LIKE 'pit-%'")}

        seen_names, seen_keys, us_cards = set(), set(), []
        for g in raw:
            st["cards"] += 1
            places = israeli_places(g["location"])
            if not places:
                st["skipped: not in Israel" if any(x in FOREIGN for x in tokens(g["location"])) else "skipped: no location"] += 1
                continue
            if us_headquartered(g["location"]):  # "San Francisco · Israel": a US company with an Israeli office
                st["skipped: US-headquartered"] += 1
                us_cards.append(g)
                continue
            st["in Israel"] += 1
            nn = norm_name(g["name"])
            key = PIT_PREFIX + hashlib.sha1((site_key(g["website"]) or g["name"].lower()).encode()).hexdigest()[:10]
            if key in seen_keys or (nn and nn in seen_names):
                st["repeat within Pituchim (ignored)"] += 1
                continue
            seen_keys.add(key)
            seen_names.add(nn)

            if key in own_keys:  # imported as new by an earlier run
                st["already imported earlier"] += 1
                cid = own_keys[key]
            else:
                match = by_name.get(nn) if nn else None
                if match:  # duplicate of a company from another source: prefer the same category
                    same = [c for c, cat in match if cat and cat == norm_cat(g["category"])]
                    cid = same[0] if same else match[0][0]
                    guids = json.loads(con.execute("SELECT source_guids FROM dim_company WHERE company_id = ?", (cid,)).fetchone()[0])
                    if guid not in guids:
                        con.execute("UPDATE dim_company SET source_guids = ? WHERE company_id = ?", (json.dumps([*guids, guid]), cid))
                    st["duplicate (merged into existing)"] += 1
                    st["  of which same category"] += bool(same)
                    st["  of which several candidates"] += len(match) > 1
                else:
                    cat = dim_ids(con, "dim_category", "category_name", {g["category"]})[g["category"]] if nz(g["category"]) else None
                    cid = con.execute("""INSERT INTO dim_company (company_key, name, description, category_id, website_url, source_guids)
                                         VALUES (?, ?, ?, ?, ?, ?)""",
                                      (key, g["name"], nz(g["description"]), cat, nz(g["website"]), json.dumps([guid]))).lastrowid
                    cities = dim_ids(con, "dim_city", "city_name", {p for p in places if p})
                    for i, p in enumerate(places):
                        vals = dict(city_id=cities.get(p), street_name=None, house_number=None, address_text=p, lat=None, lon=None,
                                    is_address_ok=0,
                                    address_issue="city only in source (no street address)" if p else "no city or street address in source")
                        con.execute("""INSERT INTO dim_company_location (location_key, company_id, city_id, address_text, is_address_ok, address_issue, src_address_hash)
                                       VALUES (?, ?, ?, ?, 0, ?, ?)""",
                                    (f"{key}-{i}", cid, vals["city_id"], p, vals["address_issue"], addr_hash(vals)))
                        st["locations created (problematic, city-level)"] += 1
                    st["NEW companies"] += 1
            con.execute("""INSERT INTO bridge_company_source (company_id, source_id, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?)
                           ON CONFLICT (company_id, source_id) DO UPDATE SET last_seen_at = excluded.last_seen_at""", (cid, sid, t, t))
        # Undo earlier imports of US-headquartered companies: deactivate the ones Pituchim created, and
        # unlink Pituchim from existing companies it had only been merged into (unless a kept card shares the name).
        for g in us_cards:
            key = PIT_PREFIX + hashlib.sha1((site_key(g["website"]) or g["name"].lower()).encode()).hexdigest()[:10]
            nn = norm_name(g["name"])
            if key in own_keys:
                cid = own_keys[key]
                con.execute("UPDATE dim_company_location SET is_active = 0 WHERE company_id = ? AND is_active = 1", (cid,))
                st["removed: US companies created by earlier import"] += con.execute(
                    "UPDATE dim_company SET is_active = 0 WHERE company_id = ? AND is_active = 1", (cid,)).rowcount
            elif nn and nn not in seen_names:
                for cid, _cat in by_name.get(nn, []):
                    guids = json.loads(con.execute("SELECT source_guids FROM dim_company WHERE company_id = ?", (cid,)).fetchone()[0])
                    if guid in guids and len(guids) > 1:
                        con.execute("UPDATE dim_company SET source_guids = ? WHERE company_id = ?",
                                    (json.dumps([x for x in guids if x != guid]), cid))
                        con.execute("DELETE FROM bridge_company_source WHERE company_id = ? AND source_id = ?", (cid, sid))
                        st["unlinked: existing companies no longer tagged Pituchim"] += 1
        apply_dead(con)
        con.execute("""UPDATE fact_etl_run SET finished_at = ?, run_status = 'success', companies_new = ?, locations_new = ?, note = ? WHERE run_id = ?""",
                    (now(), st["NEW companies"], st["locations created (problematic, city-level)"],
                     f"{st['cards']} pituchim cards; {st['in Israel']} in Israel; {st['duplicate (merged into existing)']} merged", run_id))
    for k, v in st.items():
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
