"""Download every company card from pituchim.com/he/startups into data/pituchim_raw.json (polite: ~2 req/s)."""
import html, json, re, sys, time
from pathlib import Path

import requests

URL = "https://pituchim.com/he/startups"
HEADERS = {"User-Agent": "JobRadar/1.0 (hitech company finder)"}
OUT = Path(__file__).parent / "data" / "pituchim_raw.json"


def parse(page_html):
    rows = []
    for a in re.findall(r"<article.*?</article>", page_html, flags=re.S):
        g = lambda pat, a=a: (html.unescape(m.group(1)).strip() if (m := re.search(pat, a, re.S)) else "")
        rows.append(dict(name=g(r"<h3>.*?>([^<]+)</a>"), website=g(r'<h3><a href="([^"]+)"'),
                         category=g(r'class="company-category">([^<]*)<'), location=g(r"</svg> <!-- -->([^<]+)</span>"),
                         description=g(r'class="company-description"><p[^>]*>([^<]*)<'), stage=g(r"<strong>([^<]*)</strong>")))
    return rows


def main():
    first = requests.get(URL, headers=HEADERS, timeout=30).text
    pages = int(re.search(r"עמוד \d+ מתוך (\d+)", first).group(1))
    rows = parse(first)
    for p in range(2, pages + 1):
        for attempt in range(3):
            try:
                r = requests.get(URL, params={"page": p}, headers=HEADERS, timeout=30)
                r.raise_for_status()
                break
            except requests.RequestException:
                time.sleep(3)
        else:
            sys.exit(f"page {p} failed")
        rows += parse(r.text)
        if p % 40 == 0:
            print(f"  page {p}/{pages}: {len(rows)} cards", flush=True)
        time.sleep(0.5)
    OUT.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{pages} pages, {len(rows)} cards saved to {OUT.name}")


if __name__ == "__main__":
    main()
