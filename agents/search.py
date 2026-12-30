"""Web search done in code (the model gets no tools, so it can only read what is given): DuckDuckGo results + page text become the numbered
sources the model reads. Also the code-side checks that an answer is really supported by those sources."""
import re
from urllib.parse import unquote
import time

from agents import web

SKIP_FETCH = re.compile(r"linkedin\.com|facebook\.com|instagram\.com|twitter\.com|x\.com|youtube\.com", re.I)
_QUOTES = re.compile(r"[\"'׳״`]")


def _search(query, n):
    """[{'href', 'title', 'body'}, ...] or [] on any failure (rate limit, no network)."""
    from ddgs import DDGS
    out = []
    for attempt in range(2):  # one retry after a pause: rate limits are the usual failure
        try:
            out = DDGS().text(query, max_results=n)
            break
        except Exception as e:
            if attempt:
                print(f"  search failed ({type(e).__name__}): {query}", flush=True)
            else:
                time.sleep(4)
    time.sleep(1.5)  # be polite to the search engine
    return out or []


# Restaurants and shops are never the company's office: drop them as sources unless the company's own domain.
_VENUE_HOST = re.compile(r"foursquare|ontopo|tabit|wolt\.com|10bis|tripadvisor|yelp|zap\.co\.il|rest\.co\.il|mishlohim|"
                         r"sneakervista|footlocker|foot-locker|zara|castro|fox\.co\.il|amazon\.|aliexpress|ebay|ksp\.co\.il|"
                         r"ivory\.co\.il|bug\.co\.il|openclosed|goodrestaurants|mako\.co\.il/food|google\.[a-z.]+/maps|waze\.com", re.I)
_VENUE_WORDS = re.compile(r"מסעדה|מסעדות|בית קפה|תפריט|משלוחים|חנות|חנויות|סניפי|"
                          r"\b(?:restaurants?|menu|cafe|bakery|stores?|shop|shopping)\b", re.I)


def _host(url):
    return re.sub(r"^https?://(www\.)?", "", str(url or "").lower()).split("/")[0]


def is_venue(source, own_host=None):
    """True for a restaurant / shop page that is not on the company's own domain."""
    host = _host(source["url"])
    own = _host(own_host)
    if own and (host == own or host.endswith("." + own)):
        return False
    return bool(_VENUE_HOST.search(source["url"]) or _VENUE_WORDS.search(f"{source['title']} {source['url']}"))


def _norm(s):
    return re.sub(r"\s+", " ", _QUOTES.sub("", s or "")).strip().lower()


def _text(html):
    html = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


class Evidence:
    def __init__(self, sources):
        self.sources = sources  # [{'url', 'title', 'snippet', 'text'}]

    @property
    def urls(self):
        return {s["url"] for s in self.sources}

    def prompt_block(self):
        return "Sources:\n" + "\n\n".join(
            f"[{i}] {s['url']}\n{s['title']}\n{s['snippet']}\n{s['text']}".strip() for i, s in enumerate(self.sources, 1))

    def texts(self):
        """Normalised full text of each source (title + snippet + fetched page)."""
        return [_norm(f"{s['title']} {s['snippet']} {s['text']}") for s in self.sources]


def gather(queries, per_query=4, max_pages=2, page_chars=1200, own_host=None):
    """Small on purpose: the prompt size is the cost, in time and money (Hebrew is token-hungry)."""
    """Search each query, then fetch the text of the first few non-social result pages."""
    seen, sources = set(), []
    for q in queries:
        for r in _search(q, per_query):
            url = r.get("href") or r.get("url")
            if url and url not in seen:
                seen.add(url)
                sources.append({"url": url, "title": r.get("title", ""), "snippet": r.get("body", ""), "text": ""})
    fetched = 0
    for s in sources:
        if fetched >= max_pages:
            break
        if SKIP_FETCH.search(s["url"]):
            continue
        if html := web.fetch(s["url"]):
            s["text"] = _text(html)[:page_chars]
            fetched += 1
    if own_host is not False:
        sources = [x for x in sources if not is_venue(x, own_host)]
    return Evidence(sources)


# ------------------------------------------------------------ grounding checks (does a source back the answer?)

NEAR_CHARS = 400  # how close to the address the company must be named, unless the page is about the company
_NOT_NAME = {"io", "ai", "ltd", "inc", "llc", "limited", "co", "corp", "company", "group", "the", "israel", "technologies",
             "technology", "tech", "systems", "solutions", "labs", "software", "בעמ", "חברה", "קבוצת", "טכנולוגיות"}


def _name_pattern(name):
    """Regex for the company's name: its first one or two distinctive words, adjacent (spaces/hyphens optional)."""
    words = re.findall(r"[a-z0-9א-ת]+", _norm(re.sub(r"\(.*?\)", " ", name or "")))
    words = ([w for w in words if w not in _NOT_NAME] or words)[:2]
    if not words:
        return None
    return re.compile(r"(?<![a-z0-9])" + r"[\s\-_.]*".join(map(re.escape, words)) + r"(?![a-z0-9])")


def names_company(source, name, pattern_match):
    """True when this page names the company: in its title or URL, or within NEAR_CHARS of the address."""
    pat = _name_pattern(name)
    if not pat:
        return False
    if pat.search(_norm(f"{source['title']} {unquote(source['url'])}")):
        return True
    text = _norm(f"{source['title']} {source['snippet']} {source['text']}")
    return any(pat.search(text[max(0, m.start() - NEAR_CHARS):m.end() + NEAR_CHARS]) for m in pattern_match.finditer(text))


def grounded_address(ev, street, number, name=None, own_host=None):
    """True when some source has the street and the number next to each other (either order) and, when `name`
    is given, that same page names the company (or is on the company's own domain)."""
    st, no = _norm(re.sub(r"^(?:רחוב|רח['׳]?)\s+", "", street or "")), _norm(number)
    if not st or not no:
        return False
    pat = re.compile(rf"{re.escape(st)}[\s,\-]{{0,3}}{re.escape(no)}(?![\dא-ת])|(?<![\d]){re.escape(no)}[\s,\-]{{0,3}}{re.escape(st)}")
    own = _host(own_host)
    for source, text in zip(ev.sources, ev.texts()):
        if not pat.search(text):
            continue
        if name is None or (own and _host(source["url"]) == own) or names_company(source, name, pat):
            return True
    return False


def grounded_city(ev, city, company_name):
    """True when a source mentions both the company (its first words) and the city."""
    c = _norm(city)
    words = _norm(company_name).split()[:2]
    return bool(c and words and any(c in t and all(w in t for w in words) for t in ev.texts()))


def grounded_url(ev, url):
    """True when the URL (or, for a website, its host) is one of the result URLs or appears in a source's text."""
    u = (url or "").lower().rstrip("/")
    if not u:
        return False
    host = re.sub(r"^https?://(www\.)?", "", u).split("/")[0]
    if any(u == x.lower().rstrip("/") or (host and re.sub(r"^https?://(www\.)?", "", x.lower()).split("/")[0] == host and "linkedin" not in host)
           for x in ev.urls):
        return True
    return any(u in (s["url"] + " " + s["title"] + " " + s["snippet"] + " " + s["text"]).lower() for s in ev.sources)
