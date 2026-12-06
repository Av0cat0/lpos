"""Code-only web helpers: fetch a company site and pull addresses / LinkedIn links out of it."""
import json
import re
from urllib.parse import urljoin

import requests

HEADERS = {"User-Agent": "JobRadar/1.0 (hitech company finder)"}
MAX_BYTES = 400_000
_HE = r"[א-ת\"'׳״\-]"
_CONTACT_HINT = re.compile(r"contact|about|צור|קשר|אודות|ליצירת", re.I)
_LINKEDIN = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/company/[A-Za-z0-9_%\-.]+", re.I)


# Directory and company-registry pages: fine as a source for an address, never a company's own website.
_DIRECTORY = re.compile(r"startupim\.com|checkid\.co\.il|kycisrael\.com|israeli-companies\.com|info\.cap\.co\.il|"
                        r"dunsguide\.co\.il|opencorporates\.com|opendatalei\.com|obudget\.org|theindex\.co\.il|"
                        r"ica\.justice\.gov\.il|guidestar\.org\.il|(?<![a-z-])israel\.com", re.I)


def is_directory(url):
    host = re.sub(r"^https?://", "", str(url or "").strip().lower()).split("/")[0]
    return bool(_DIRECTORY.search(host))


def fetch(url, timeout=10):
    """Page HTML (truncated) or None."""
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout)
        if r.status_code != 200 or "html" not in r.headers.get("content-type", "html"):
            return None
        return r.text[:MAX_BYTES]
    except requests.RequestException:
        return None


def url_alive(url, timeout=10):
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout, stream=True)
        r.close()
        return r.status_code < 400
    except requests.RequestException:
        return False


def site_pages(url, max_extra=2):
    """HTML of the home page plus up to `max_extra` contact/about pages."""
    home = fetch(url)
    if not home:
        return []
    pages, seen = [home], {url}
    for m in re.finditer(r"""<a\s[^>]*href=["']([^"'#]+)["'][^>]*>(.*?)</a>""", home, re.S | re.I):
        if len(pages) > max_extra:
            break
        href, label = m.group(1), re.sub(r"<[^>]+>", "", m.group(2))
        link = urljoin(url, href)
        if link not in seen and link.startswith("http") and (_CONTACT_HINT.search(href) or _CONTACT_HINT.search(label)):
            seen.add(link)
            if html := fetch(link):
                pages.append(html)
    return pages


def city_variants(city):
    c = city.strip()
    return {c, c.replace("-", " "), c.split("-")[0].strip(), c.replace(" - ", "-")}


def _strip_street(s):
    return re.sub(r"^(?:ב?רחוב|רח['׳]?)\s+", "", s.strip())


def _json_ld_addresses(html):
    for m in re.finditer(r"""<script[^>]+application/ld\+json[^>]*>(.*?)</script>""", html, re.S | re.I):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        stack = [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack.extend(d)
            elif isinstance(d, dict):
                if d.get("streetAddress"):
                    yield d["streetAddress"], d.get("addressLocality", "")
                stack.extend(v for v in d.values() if isinstance(v, (dict, list)))


def find_address(pages, city, street=None):
    """Look for (street, house_number) on the pages. Returns (street, number) or None.

    With `street` given (partial address) only that street's number is searched. Otherwise a
    marked Hebrew address ('רחוב <name> <number>') or a JSON-LD PostalAddress in the same city is required,
    so unrelated text is not mistaken for an address.
    """
    cvars = city_variants(city)
    for html in pages:
        text = re.sub(r"<[^>]+>", " ", html)
        if street:
            m = re.search(re.escape(_strip_street(street)) + r"\s*,?\s*(\d{1,4}[א-ת]?)\b", text)
            if m:
                return street, m.group(1)
            continue
        for sa, loc in _json_ld_addresses(html):
            m = re.match(rf"^\s*(.+?)\s+(\d{{1,4}}[א-ת]?)\s*$", sa)
            if m and (not loc or any(v in loc for v in cvars)) and (not loc or re.search(_HE, m.group(1))):
                return _strip_street(m.group(1)), m.group(2)
        if not any(v in text for v in cvars):
            continue
        m = re.search(rf"(?:ב?רחוב|רח['׳]?)\s+({_HE}{{2,}}(?:\s+{_HE}{{2,}}){{0,2}})\s+(\d{{1,4}}[א-ת]?)\b", text)
        if m:
            return m.group(1).strip(), m.group(2)
    return None


def find_linkedin(pages):
    """First linkedin.com/company/... URL linked from the pages, normalised."""
    for html in pages:
        m = _LINKEDIN.search(html)
        if m:
            return re.sub(r"^https?://(?:[a-z]{2,3}\.)?", "https://www.", m.group(0)).rstrip("/.")
    return None


_GENERIC = {"inc", "ltd", "llc", "limited", "israel", "il", "co", "corp", "corporation", "company", "group",
            "technologies", "technology", "tech", "systems", "solutions", "labs", "lab", "software", "the", "global"}


def _norm_tokens(text):
    toks = re.findall(r"[a-z0-9]+", str(text or "").lower())
    return [t for t in toks if t not in _GENERIC]


def linkedin_matches(url, name, website=None):
    """True when the /company/<slug> plausibly belongs to this company: the slug equals the company name
    (ignoring legal/generic words and spacing), or equals the label of the company's own domain.
    All-numeric slugs can't be name-checked, so they pass only when `trusted` (see callers)."""
    m = re.search(r"/company/([^/?#]+)", str(url or ""))
    if not m:
        return False
    slug = "".join(_norm_tokens(re.sub(r"[-_.]+", " ", m.group(1))))
    if not slug or slug.isdigit():
        return False
    if slug == "".join(_norm_tokens(name)):
        return True
    host = re.sub(r"^https?://(?:www\.)?", "", str(website or "").lower()).split("/")[0]
    return bool(host) and slug == "".join(_norm_tokens(host.split(".")[0]))
