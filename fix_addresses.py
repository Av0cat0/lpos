"""Repair problematic Tel Aviv addresses (is_address_ok = 0) with exact, verified street addresses.

Two methods, in this order:
  1. street_variant - locations that already have a street/number but the geocoder missed it
     (Guidestar writes 'ליפסקי לואי 9'; OSM has 'לואי ליפסקי'): retry spelling variants.
  2. website - city-only locations: read the company's own website (homepage + contact/about pages) for a
     'street number, Tel Aviv' address (JSON-LD PostalAddress or plain text), then geocode it.
A fix is accepted only when Nominatim returns the SAME house number inside Tel Aviv - never a street
midpoint, never another city. Fixed rows get coordinates and is_address_ok = 1; the loaders then treat them
as locked (hand-fixed), and every fix is logged in fact_address_fix.

    python fix_addresses.py [target_fixes=200] [max_attempts=1500]
"""
import difflib
import json
import re
import sys
import time

import requests

import names as N
from db import connect

NOMINATIM = "https://nominatim.openstreetmap.org/search"
HEADERS = {"User-Agent": "JobRadar/1.0 (hitech company finder)", "Accept-Language": "he"}
WEB_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; JobRadar/1.0)", "Accept-Language": "en,he"}
VIEWBOX = "34.70,32.15,34.86,32.02"  # Tel Aviv-Yafo and surroundings; results are re-checked by city below
def norm_city(c):
    """OSM writes 'תל־אביב–יפו' (maqaf + en dash); compare with every dash/space variant folded together."""
    return re.sub(r"[\s\-־‐-―]+", " ", c or "").strip().lower()


TLV_NAMES = {norm_city(c) for c in ("תל אביב-יפו", "תל אביב", "Tel Aviv-Yafo", "Tel Aviv", "Tel Aviv-Jaffa", "Tel Aviv Yafo")}
CITY = "תל אביב-יפו"
SKIP_SITES = ("startupim.com", "linkedin.com", "crunchbase.com", "facebook.com", "twitter.com", "instagram.com")
PATHS = ["", "contact", "contact-us", "about", "about-us", "he/contact", "company"]

# ---------------------------------------------------------------- geocoding

_last = 0.0


def nominatim(q):
    """One Nominatim lookup (rate-limited to 1/s); the first result inside Tel Aviv, or None."""
    global _last
    wait = 1.1 - (time.time() - _last)
    if wait > 0:
        time.sleep(wait)
    _last = time.time()
    try:
        r = requests.get(NOMINATIM, params={"q": q, "format": "json", "countrycodes": "il", "limit": 5, "addressdetails": 1,
                                            "viewbox": VIEWBOX, "bounded": 1}, headers=HEADERS, timeout=20)
        r.raise_for_status()
        return r.json()
    except requests.RequestException:
        return []


STREET_PREFIX = re.compile(r"^(?:דרך|שדרות|שד'|רחוב|רח'|סמטת|סמטה)\s+")


def street_key(name):
    """Street name reduced for comparison: no prefix/quotes/punctuation, words sorted (word order differs between sources)."""
    n = STREET_PREFIX.sub("", (name or "").strip())
    n = re.sub(r"[\"'״׳`()\-]", " ", n)
    return " ".join(sorted(n.split()))


def same_street(a, b):
    return difflib.SequenceMatcher(None, street_key(a), street_key(b)).ratio() >= 0.88


def exact_hit(results, number, expect_street):
    """A result in Tel Aviv with this very house number AND a street that matches `expect_street`
    (Nominatim search is fuzzy: it happily answers 'חנה סנש 4' for 'אורלוב חנה 4'). (road, number, lat, lon) or None."""
    num = re.sub(r"\s", "", str(number)).lower()
    for x in results:
        a = x.get("address", {})
        city = a.get("city") or a.get("town") or a.get("municipality") or ""
        if (str(a.get("house_number", "")).replace(" ", "").lower() == num and a.get("road")
                and norm_city(city) in TLV_NAMES and same_street(a["road"], expect_street)):
            return a["road"], a["house_number"], float(x["lat"]), float(x["lon"])
    return None


def alias_candidates(con, street, city_id):
    """Hebrew street names, spelled as OpenStreetMap spells them in that city, that sound like `street`
    (dim_street_alias, seeded by `bilingual.py streets`). Turns 'Lipsky St' or 'אלון יגאל' into 'ליפסקי' / 'יגאל אלון'.
    An English input must ALSO resemble the street's OSM English name: skeletons alone confuse 'HaTa'asiya'
    (התעשייה) with 'תושיה'."""
    sk = N.street_skeleton(street)
    if len(sk) < 2:
        return []
    rows = con.execute("SELECT DISTINCT name_he, name_en FROM dim_street_alias WHERE city_id = ? AND skeleton_key = ?", (city_id, sk)).fetchall()
    if N.script(street) != "he":
        want = " ".join(sorted(re.sub(r"[^a-z ]", "", N.street_key_en(street)).split()))
        scored = sorted(((difflib.SequenceMatcher(None, want, " ".join(sorted(re.sub(r"[^a-z ]", "", N.street_key_en(r["name_en"])).split()))).ratio(), r["name_he"])
                         for r in rows if r["name_en"]), reverse=True)
        # only the best spelling match (and near-ties): a lesser one could be a different street that happens to have that house number
        return [he for ratio, he in scored if scored and ratio >= max(0.7, scored[0][0] - 0.03)]
    return [r["name_he"] for r in rows]


def street_candidates(con, street, city_id):
    """Hebrew street spellings to try, best first. English input can only be resolved through the alias table."""
    out = alias_candidates(con, street, city_id)
    if N.script(street) == "he":
        out = [N.clean_street_he(street)] + out + variants(N.clean_street_he(street))
    seen, res = set(), []
    for v in out:
        if v and v not in seen:
            seen.add(v)
            res.append(v)
    return res


def geocode_candidate(con, street, num, city_id):
    """Exact, street-verified hit for a street + number read from a website (Hebrew or English street name)."""
    for v in street_candidates(con, street, city_id):
        hit = exact_hit(nominatim(f"{v} {num}, {CITY}"), num, v)
        if hit:
            return hit
    return None


GIVEN_NAMES = set("נתן חיים משה אברהם יוסף דוד שלמה יעקב יצחק אליהו מרדכי חנה שמואל יהודה אהרון מאיר רבי בן אבא אבן שמעון בנימין מנחם זאב צבי עמוס".split())


def variants(street):
    """Spellings of a Guidestar street name ('ליפסקי לואי', "שד' שאול המלך") that OSM may use."""
    s = street.strip()
    prefix = ""
    m = re.match(r"^(דרך|שדרות|שד'|שד׳|רחוב|רח'|סמטת|סמטה)\s+(.*)$", s)
    if m:
        prefix, s = ("שדרות " if m.group(1).startswith("שד") else m.group(1) + " "), m.group(2)
    words = re.sub(r"\(.*?\)", "", s).split()
    out = [prefix + s]
    if len(words) >= 2:
        out.append(prefix + " ".join(words[1:] + words[:1]))      # surname-first -> first-name-first
        out.append(prefix + " ".join(words[::-1]))
        out.append(prefix + "-".join(words[:1]) + " " + " ".join(words[1:]))
    if len(words) >= 2 and words[0] not in GIVEN_NAMES:  # often mapped by surname alone: 'זריצקי', not 'זריצקי יוסף'
        out += [prefix + words[0]]
    if prefix:
        out.append(s)
        out.append(prefix + " ".join(words[1:] + words[:1]) if len(words) > 1 else prefix + s)
    seen, res = set(), []
    for v in out:
        if v.strip() and v not in seen:
            seen.add(v)
            res.append(v)
    return res


# ---------------------------------------------------------------- reading company websites

STREET_EN = r"(?:St\.?|Street|Blvd\.?|Boulevard|Rd\.?|Road|Ave\.?|Avenue|Way|Alley)"
TLV_EN = r"Tel[\s\-‑]?Aviv"
RX = [
    # "12 Rothschild Blvd, Tel Aviv" / "12 Ha'arbaa St., 6th floor, Tel Aviv"
    (re.compile(r"\b(\d{1,3}[A-Za-z]?)\s+([A-Z][A-Za-z'’.\-]+(?:\s+[A-Za-z'’.\-]+){0,3}?)(?:\s+" + STREET_EN + r")?\s*[,\-–|·]\s*(?:[^,\n|]{0,28}[,\-–|]\s*)?" + TLV_EN), "num_first"),
    # "Rothschild Blvd 12, Tel Aviv"
    (re.compile(r"\b([A-Z][A-Za-z'’.\-]+(?:\s+[A-Za-z'’.\-]+){0,3}?)\s+(?:" + STREET_EN + r"\s+)?(\d{1,3}[A-Za-z]?)\s*[,\-–|·]\s*(?:[^,\n|]{0,28}[,\-–|]\s*)?" + TLV_EN), "street_first"),
    # Hebrew: "רוטשילד 12, תל אביב"
    (re.compile(r"(?:רחוב|רח'|שדרות|שד'|דרך)?\s*([֐-׿'\"״׳\- ]{2,30}?)\s+(\d{1,3}[א-ת]?)\s*[,\-–|·]\s*(?:[^,\n|]{0,25}[,\-–|]\s*)?תל[\s\-]אביב"), "street_first"),
]
BAD_STREET = re.compile(r"^(?:suite|floor|office|room|unit|p\.?o|box|phone|tel|fax|zip|apt|the|our|at|in|and)\b", re.I)


def page_text(html):
    html = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", html)
    html = re.sub(r"(?s)<[^>]+>", " | ", html)
    html = re.sub(r"&nbsp;|&#160;", " ", html).replace("&amp;", "&")
    return re.sub(r"\s+", " ", html)


def json_ld_addresses(html):
    out = []
    for blob in re.findall(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html):
        try:
            data = json.loads(blob)
        except ValueError:
            continue
        stack = [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack.extend(d)
            elif isinstance(d, dict):
                if "streetAddress" in d and re.search(TLV_EN + r"|תל.?אביב|Yafo|Jaffa", str(d.get("addressLocality", "")), re.I):
                    out.append(str(d["streetAddress"]))
                stack.extend(v for v in d.values() if isinstance(v, (dict, list)))
    return out


def split_street(s):
    """'12 Rothschild Blvd' / 'Rothschild Blvd 12' / 'רוטשילד 12' -> (street, number)."""
    s = re.sub(r"\s+", " ", s).strip(" ,.-")
    m = re.match(r"^(\d{1,3}[A-Za-z]?)\s+(.+)$", s) or None
    if m:
        return m.group(2), m.group(1)
    m = re.match(r"^(.+?)\s+(\d{1,3}[A-Za-zא-ת]?)$", s)
    return (m.group(1), m.group(2)) if m else None


def extract(html, url):
    """Tel Aviv street addresses found in one page: [(street, number, url)]."""
    found = []
    for s in json_ld_addresses(html):
        sp = split_street(s)
        if sp:
            found.append((*sp, url))
    text = page_text(html)
    for rx, order in RX:
        for m in rx.finditer(text):
            a, b = m.group(1), m.group(2)
            street, num = (b, a) if order == "num_first" else (a, b)
            street = street.strip(" ,.-")
            if street and not BAD_STREET.match(street) and len(street) > 2:
                found.append((street, num, url))
    return found


def dedupe(found):
    seen = set()
    return [c for c in found if (c[0].lower(), c[1]) not in seen and not seen.add((c[0].lower(), c[1]))][:4]


def site_urls(base):
    host = re.sub(r"^https?://", "", base).rstrip("/")
    return [f"https://{host}/{p}".rstrip("/") if p else f"https://{host}" for p in PATHS]


async def render_candidates(bases, concurrency=8):
    """Open each company site in headless Chrome (so JavaScript-built footers/contact blocks are visible).
    Returns {base: [(street, number, url)]}."""
    import asyncio

    from playwright.async_api import async_playwright

    out = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch(channel="chrome", headless=True)
        sem = asyncio.Semaphore(concurrency)

        async def one(base):
            async with sem:
                ctx = await browser.new_context(user_agent=WEB_HEADERS["User-Agent"], ignore_https_errors=True)
                await ctx.route("**/*", lambda route: route.abort() if route.request.resource_type in ("image", "media", "font") else route.continue_())
                page = await ctx.new_page()
                found = []
                try:
                    for i, url in enumerate(site_urls(base)):
                        try:
                            await page.goto(url, wait_until="domcontentloaded", timeout=15000)
                            await page.wait_for_timeout(1500)
                            found += extract(await page.content(), url)
                        except Exception:
                            if i == 0:
                                break  # site unreachable: skip its sub-pages
                            continue
                        if len(dedupe(found)) >= 3:
                            break
                finally:
                    await ctx.close()
                out[base] = dedupe(found)

        await asyncio.gather(*(one(b) for b in bases))
        await browser.close()
    return out


# ---------------------------------------------------------------- main

def apply_fix(con, loc_id, hit, method, found_text, evidence):
    road, num, lat, lon = hit
    with con:
        n = con.execute("""UPDATE dim_company_location SET street_name = ?, house_number = ?, address_text = ?, lat = ?, lon = ?,
                           is_address_ok = 1, address_issue = NULL WHERE location_id = ? AND is_address_ok = 0""",
                        (road, num, f"{road} {num}, {CITY}", lat, lon, loc_id)).rowcount
        if n:  # src_address_hash is deliberately left alone: the row now differs from the source's value = locked
            con.execute("INSERT INTO fact_address_fix (location_id, method, found_text, evidence_url, lat, lon) VALUES (?, ?, ?, ?, ?, ?)",
                        (loc_id, method, found_text, evidence, lat, lon))
    return bool(n)


def main():
    target = int(sys.argv[1]) if len(sys.argv) > 1 else 200
    max_attempts = int(sys.argv[2]) if len(sys.argv) > 2 else 1500
    con = connect()
    tlv = con.execute("SELECT city_id FROM dim_city WHERE city_name = ?", (CITY,)).fetchone()[0]
    stats = {"street_variant": [0, 0], "website": [0, 0], "no_website_address": 0, "no_exact_match": 0}  # [attempted, fixed]
    fixed = 0

    # 1. street present, geocoder missed it
    todo = con.execute("""SELECT l.location_id, l.street_name, l.house_number FROM dim_company_location l JOIN dim_company c USING (company_id)
                          WHERE l.is_active = 1 AND c.is_active = 1 AND l.is_address_ok = 0 AND l.city_id = ? AND l.street_name IS NOT NULL
                          AND l.house_number IS NOT NULL""", (tlv,)).fetchall()
    for r in todo:
        stats["street_variant"][0] += 1
        for v in street_candidates(con, r["street_name"], tlv):
            hit = exact_hit(nominatim(f"{v} {r['house_number']}, {CITY}"), r["house_number"], v)
            if hit and apply_fix(con, r["location_id"], hit, "street_variant", f"{v} {r['house_number']}", None):
                stats["street_variant"][1] += 1
                fixed += 1
                break
    print(f"street variants: {stats['street_variant'][1]}/{stats['street_variant'][0]} fixed", flush=True)

    # 2. city-only locations: read the company website
    pool = con.execute("""SELECT l.location_id, c.website_url FROM dim_company_location l JOIN dim_company c USING (company_id)
                          WHERE l.is_active = 1 AND c.is_active = 1 AND l.is_address_ok = 0 AND l.city_id = ? AND l.street_name IS NULL
                          AND l.location_key LIKE 'pit-%' AND c.website_url IS NOT NULL
                          ORDER BY c.name""", (tlv,)).fetchall()
    pool = [r for r in pool if not any(s in r["website_url"].lower() for s in SKIP_SITES)]
    done = 0
    for i in range(0, len(pool), 40):
        if fixed >= target or done >= max_attempts:
            break
        batch = pool[i:i + 40]
        import asyncio
        rendered = asyncio.run(render_candidates([r["website_url"] for r in batch]))  # parallel; geocoding below stays at 1 request/s
        for r in batch:
            cands = rendered.get(r["website_url"], [])
            if fixed >= target:
                break
            done += 1
            stats["website"][0] += 1
            if not cands:
                stats["no_website_address"] += 1
                continue
            for street, num, url in cands:
                hit = geocode_candidate(con, street, num, tlv)
                if hit and apply_fix(con, r["location_id"], hit, "website", f"{num} {street}", url):
                    stats["website"][1] += 1
                    fixed += 1
                    break
            else:
                stats["no_exact_match"] += 1
        print(f"  {done} sites checked, {fixed} fixed so far", flush=True)
    print(json.dumps(stats, ensure_ascii=False), "total fixed:", fixed)


if __name__ == "__main__":
    main()
