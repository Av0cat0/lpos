"""Build data/companies.json from the mluggy/techmap dataset plus mr.gov.il.

One row per company address. Addresses without coordinates are geocoded with
Nominatim by street address only: no approximate/city-level fallback. Addresses that can't be
located are kept with is_address_ok = 0 and no coordinates, for a separate agent to resolve.
Data: https://github.com/mluggy/techmap (ODbL 1.0, (c) Michael Lugassy).

The second source is the government-websites page on mr.gov.il (six tabs of
public bodies). It lists only names and websites, so those rows are located by
no address, so they are stored as problematic addresses (nothing is guessed from the name).
"""
import hashlib
import io
import json
import sys
import time
import zipfile
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

import requests

from db import backup_to, connect, current_rows, load_cache, save_cache
from load_db import GS_PREFIX, PIT_PREFIX, import_rows, mark_dead

ZIP_URL = "https://github.com/mluggy/techmap/archive/refs/heads/main.zip"
GOV_URL = "https://mr.gov.il/ilgstorefront/he/gov-websites"
GOV_PREFIX = "gov-"  # id prefix of rows from this source
GOV_MIN_RATIO = 0.5  # a page with far fewer entries than last time is treated as broken
# Tab labels on the page -> category names shown in the app. Unknown labels pass through.
GOV_CATEGORIES = {
    "חברות וחברות בת-ממשלתיות": "Government companies",
    "רשויות ומוסדות נוספים": "Other public bodies",
    "מוסדות להשכלה גבוהה": "Higher education",
    "קופות חולים": "Health funds",
    "תאגידים סטטוטוריים": "Statutory corporations",
    "מועצות דתיות": "Religious councils",
}
NOMINATIM = "https://nominatim.openstreetmap.org/search"
HEADERS = {"User-Agent": "JobRadar/1.0 (hitech company finder)"}
BACKUP_DIR = Path(__file__).parent / "data" / "backups"
KEEP_BACKUPS = 14  # one per day, so two weeks
MISS_RETRY_DAYS = 30  # re-try "not found" queries after this long
MIN_KEEP_RATIO = 0.8  # refuse to overwrite the list with a result this much smaller


def geocode(query):
    r = requests.get(
        NOMINATIM,
        params={"q": query, "format": "json", "countrycodes": "il", "limit": 1},
        headers=HEADERS,
        timeout=15,
    )
    r.raise_for_status()
    data = r.json()
    try:
        if not isinstance(data, list):
            raise TypeError(f"expected a list, got {type(data).__name__}")
        return (float(data[0]["lat"]), float(data[0]["lon"])) if data else None
    except (KeyError, IndexError, TypeError, ValueError) as e:
        # A malformed answer is an error, not an honest "no such place": resolve() must not cache it as a miss.
        raise requests.RequestException(f"unexpected Nominatim answer: {e}") from e


def resolve(cache, query):
    """Geocode `query` through the cache. Returns (lat, lon) or None.

    Hits are kept forever, misses are retried after MISS_RETRY_DAYS, and network
    errors are never cached so a flaky run can't poison later ones.
    """
    e = cache.get(query)
    if e and "lat" in e:
        return e["lat"], e["lon"]
    if e and (date.today() - date.fromisoformat(e["miss_at"])).days < MISS_RETRY_DAYS:
        return None
    try:
        hit = geocode(query)
    except requests.RequestException:
        return None
    finally:
        time.sleep(1.1)  # Nominatim usage policy: max 1 request/second
    cache[query] = {"lat": hit[0], "lon": hit[1]} if hit else {"miss_at": date.today().isoformat()}
    return hit


def backup_current(con):
    """Copy the current DB to data/backups/ and keep only the newest KEEP_BACKUPS."""
    BACKUP_DIR.mkdir(exist_ok=True)
    dest = BACKUP_DIR / f"jobradar-{date.today().isoformat()}.db"
    if not dest.exists():  # a re-run the same day keeps the first (pre-update) copy
        backup_to(con, dest)
    for stale in sorted(BACKUP_DIR.glob("jobradar-*.db"))[:-KEEP_BACKUPS]:
        stale.unlink()
    print(f"Backed up previous data to {dest.name}")


class _GovTabs(HTMLParser):
    """Reads the tab labels and the (name, url) links of each tab pane.

    Tabs are `div.tab[data-number]`, panes `div.tab-content[data-number]`.
    """

    def __init__(self):
        super().__init__()
        self.labels, self.links = {}, {}
        self._tab = self._pane = self._href = None
        self._depth = 0
        self._text = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if tag == "div" and "tab-content" in cls:
            self._pane, self._depth = a.get("data-number"), 1
            self.links.setdefault(self._pane, [])
        elif tag == "div" and self._pane is not None:
            self._depth += 1
        elif tag == "div" and "tab" in cls:
            self._tab, self._text = a.get("data-number"), ""
        elif tag == "a" and self._pane is not None and a.get("href"):
            self._href, self._text = a["href"], ""

    def handle_data(self, data):
        if self._tab is not None or self._href is not None:
            self._text += data

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links[self._pane].append((" ".join(self._text.split()), self._href))
            self._href = None
        elif tag == "div" and self._pane is not None:
            self._depth -= 1
            if self._depth == 0:
                self._pane = None  # so links after the last pane (footer) aren't collected
        elif tag == "div" and self._tab is not None:
            self.labels[self._tab] = " ".join(self._text.split())
            self._tab = None


def gov_id(url):
    """Stable id from the site address (host + path), so statuses survive reruns."""
    u = urlsplit(url.strip().lower())
    key = u.netloc.removeprefix("www.") + u.path.rstrip("/")
    return GOV_PREFIX + hashlib.sha1(key.encode()).hexdigest()[:10]


def fetch_gov_rows():
    """Every organisation on the mr.gov.il page, once each, without coordinates."""
    r = requests.get(GOV_URL, headers=HEADERS, timeout=60)
    r.raise_for_status()
    page = _GovTabs()
    page.feed(r.text)
    rows, seen = [], set()
    for num, links in sorted(page.links.items()):
        label = page.labels.get(num, "")
        for name, url in links:
            if not name or not url.startswith(("http://", "https://")):
                continue
            cid = gov_id(url)
            if cid in seen:  # same site listed under two tabs: first tab wins
                continue
            seen.add(cid)
            rows.append({
                "id": cid, "name": name, "description": "",
                "category": GOV_CATEGORIES.get(label, label), "size": "",
                "website": url, "careers": "", "linkedin": "", "multinational": False,
                "address": "", "street": "", "house_number": "", "city": "",
                "lat": None, "lon": None, "issue": "no street address in source",
            })
    return rows


def fetch_gov_source(old_rows):
    """Fresh gov rows, or last run's rows when the page is down or looks broken."""
    previous = [r for r in old_rows if r["id"].startswith(GOV_PREFIX)]
    try:
        fresh = fetch_gov_rows()
    except requests.RequestException as e:
        print(f"WARNING: mr.gov.il unreachable ({e}); keeping {len(previous)} previous rows")
        return previous
    if len(fresh) < len(previous) * GOV_MIN_RATIO:
        print(f"WARNING: mr.gov.il returned only {len(fresh)} entries; keeping {len(previous)} previous rows")
        return previous
    return fresh


def linkedin_url(c):
    """Only the maintainer-supplied LinkedIn id/number is used - no guessing."""
    ref = c.get("linkedinId") or c.get("linkedinNum")
    return f"https://www.linkedin.com/company/{ref}/" if ref else ""


def main():
    con = connect()
    # only the rows of the sources this script covers (techmap + gov); Guidestar/Pituchim locations are loaded elsewhere
    old_rows = [r for r in current_rows(con) if not r["id"].startswith((GS_PREFIX, PIT_PREFIX))]
    print("Downloading dataset...")
    r = requests.get(ZIP_URL, headers=HEADERS, timeout=120)
    r.raise_for_status()
    z = zipfile.ZipFile(io.BytesIO(r.content))
    root = z.namelist()[0]
    categories = json.loads(z.read(root + "categories.json"))
    sizes = json.loads(z.read(root + "sizes.json"))

    rows, to_geocode, dead = [], [], []
    for path in z.namelist():
        if not (path.startswith(root + "companies/") and path.endswith(".json")):
            continue
        c = json.loads(z.read(path))
        stem = path.rsplit("/", 1)[-1][:-5]  # company number
        if c.get("isActive") is False:
            dead.append((stem, c.get("name", "")))
            continue
        for i, a in enumerate(c.get("addresses") or []):
            street = " ".join(str(p) for p in (a.get("street"), a.get("houseNumber")) if p)
            row = {
                "id": f"{stem}-{i}",
                "name": c.get("name", ""),
                "description": c.get("description", ""),
                "category": categories.get(str(c.get("categoryId")), ""),
                "size": sizes.get(c.get("size"), ""),
                "website": c.get("websiteUrl", ""),
                "careers": c.get("careersUrl", ""),
                "linkedin": linkedin_url(c),
                "multinational": bool(c.get("isMultinational")),
                "address": ", ".join(filter(None, [street, a.get("city")])),
                # structured parts of the address (used by the relational DB)
                "street": str(a.get("street") or "").strip(),
                "house_number": str(a.get("houseNumber") or "").strip(),
                "city": str(a.get("city") or "").strip(),
                "lat": a.get("lat"),
                "lon": a.get("lon"),
                "issue": None,
            }
            rows.append(row)
            if row["lat"] is None or row["lon"] is None:
                if street:
                    to_geocode.append((row, [f"{street}, {a.get('city') or ''}".strip(", ")]))
                else:
                    row["issue"] = "no street address in source"

    print("Reading mr.gov.il...")
    for row in fetch_gov_source(old_rows):
        rows.append(row)

    print(f"{len(rows)} addresses, {len(to_geocode)} need geocoding")
    cache = load_cache(con)
    try:
        for i, (row, candidates) in enumerate(to_geocode, 1):
            for q in candidates:
                hit = resolve(cache, q)
                if hit:
                    row["lat"], row["lon"] = hit
                    break
            else:
                row["issue"] = "street not found by geocoder"
            if i % 20 == 0:
                print(f"  geocoded {i}/{len(to_geocode)}")
                save_cache(con, cache)  # keep progress if the run is interrupted
    finally:
        save_cache(con, cache)

    bad = sum(r["lat"] is None for r in rows)
    print(f"{len(rows)} locations: {len(rows) - bad} with coordinates, {bad} problematic addresses (kept, is_address_ok = 0)")
    if old_rows and len(rows) < len(old_rows) * MIN_KEEP_RATIO:
        sys.exit(f"Refusing to update the DB: new data has {len(rows)} rows vs {len(old_rows)} now.")
    if old_rows:
        backup_current(con)
    r = import_rows(con, rows, "daily_update")
    newly_dead = mark_dead(con, "techmap", dead, "inactive in the techmap dataset")
    print(f"Dead companies: {newly_dead} newly recorded, {r['dead_skipped']} incoming rows skipped as known-dead")
    if r["locked"]:
        print(f"Kept {r['locked']} hand-edited addresses untouched")
    print(f"Changes: {r['l_new']} new, {r['l_upd']} updated, {r['l_rem']} removed ({len(rows)} total)")
    print(f"Saved {len(rows)} locations to the database")


if __name__ == "__main__":
    main()
