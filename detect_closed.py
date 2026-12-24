"""Find companies that have closed and feed dim_dead_company (which every loader then respects).

Two detectors:

  registry  Israeli Companies Registry (data.gov.il, official open data). Authoritative: a company whose registry
            status is struck off (מחוקה) or wound up (מחוסלת מרצון / חיסול ע"י בימ"ש) is recorded as dead at once.
            Reported but NOT recorded, because the business may well carry on: companies in liquidation (בפרוק),
            ones dissolved in a merger (the acquirer continues - Gett, Talon, Qwak...), and ones "removed from the
            register" (that includes foreign firms' Israeli registrations such as ARM and Bio-Rad).
            Applies to companies with a 9-digit company number (techmap and Guidestar companies).

  website   Is the company's site gone? Deliberately conservative, because a down site is weak evidence:
            only a name that no longer resolves (dns_fail) or a server that actively refuses connections (conn_fail)
            counts. Timeouts, 403/404/5xx and TLS errors never do. "dns_fail" means a true NXDOMAIN confirmed by
            this machine's resolver AND two public ones over HTTPS (Google, Cloudflare): one resolver alone gave
            false alarms in testing. The exact hostname of the company's URL is checked (a site on www.x.com often
            has no record for x.com). A company is recorded dead only after its last
            3 checks, made on 3 different days at least --min-days apart, were all dead signals. And a run in
            which an implausible share of sites fail (our own network is down) is discarded.

    python detect_closed.py                 # both detectors
    python detect_closed.py registry        # or: websites
    python detect_closed.py --dry-run       # show what would be recorded, change nothing
Options: --limit N (websites only: check at most N hosts), --min-days D (default 14), --min-checks K (default 3)
"""
import json
import re
import socket
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import requests

from db import connect
from load_db import record_dead

REGISTRY_API = "https://data.gov.il/api/3/action/datastore_search"
REGISTRY_RESOURCE = "f004176c-b85f-4542-8901-7b3176f9a054"  # רשם החברות - רשימת החברות
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; JobRadar/1.0; company-liveness-check)"}

# Registry statuses ('~' is how the registry spells the quote mark in בע"מ / בימ"ש).
DEAD_STATUSES = {"מחוקה", "מחוסלת מרצון", "חיסול ע~י בימ~ש"}
WATCH_STATUSES = {  # reported, never recorded
    "בפרוק מרצון": "in liquidation", "בפרוק ע~י בימ~ש": "in liquidation",
    "מחוסלת עקב מיזוג": "merged into another company (business continues)",
    "נגרעה מהמרשם": "removed from the register (often a foreign firm's Israeli registration)",
}

DEAD_SIGNALS = {"dns_fail", "conn_fail"}
# Sites hosted on a shared platform say nothing about the company, and big socials/aggregators aren't "its site".
SKIP_HOSTS = ("startupim.com", "linkedin.com", "facebook.com", "twitter.com", "x.com", "instagram.com", "crunchbase.com",
              "youtube.com", "github.com", "github.io", "wixsite.com", "wordpress.com", "blogspot.com", "sites.google.com",
              "notion.site", "godaddysites.com", "weebly.com", "squarespace.com", "mr.gov.il", "gov.il")
MAX_INVALID_RATE = 0.25   # more dead signals than this in one run = our network is the problem
NXDOMAIN = {11001, 11004, -2, -5, 8}  # WSAHOST_NOT_FOUND, WSANO_DATA, EAI_NONAME, EAI_NODATA, EAI_NONAME(mac)


# ------------------------------------------------------------------ registry

def registry_lookup(numbers, batch=150):
    """{company number (int): (status, name)} for the numbers the registry knows."""
    out = {}
    for i in range(0, len(numbers), batch):
        chunk = numbers[i:i + batch]
        for attempt in range(3):
            try:
                r = requests.post(REGISTRY_API, json={"resource_id": REGISTRY_RESOURCE, "filters": {"מספר חברה": chunk}, "limit": batch,
                                                       "fields": ["מספר חברה", "שם חברה", "סטטוס חברה"]}, headers=HEADERS, timeout=60)
                r.raise_for_status()
                for x in r.json()["result"]["records"]:
                    out[int(x["מספר חברה"])] = (x["סטטוס חברה"], x["שם חברה"])
                break
            except (requests.RequestException, KeyError, ValueError):
                if attempt == 2:
                    raise
                time.sleep(3)
    return out


def run_registry(con, dry_run):
    dead_keys = {r[0] for r in con.execute("SELECT company_key FROM dim_dead_company")}
    rows = [(r["company_id"], r["company_key"], r["name"]) for r in con.execute(
        "SELECT company_id, company_key, name FROM dim_company WHERE is_active = 1") if re.fullmatch(r"\d{9}", r["company_key"]) and r["company_key"] not in dead_keys]
    print(f"registry: checking {len(rows)} companies that have a company number...", flush=True)
    found = registry_lookup([int(k) for _, k, _ in rows])
    statuses, dead, watch = Counter(), [], defaultdict(list)
    for cid, key, name in rows:
        hit = found.get(int(key))
        if not hit:
            statuses["(not in the companies registry)"] += 1
            continue
        status, reg_name = hit
        statuses[status] += 1
        if status in DEAD_STATUSES:
            dead.append((key, name, f"registry: {status}"))
        elif status in WATCH_STATUSES:
            watch[WATCH_STATUSES[status]].append(name)
    print("  registry status of our companies:", dict(statuses.most_common()))
    for label, names in watch.items():
        print(f"  watch list, not recorded - {label}: {len(names)} (" + ", ".join(names[:6]) + (", ..." if len(names) > 6 else "") + ")")
    tracked = 0
    if dead:
        cid_of = {k: cid for cid, k, _ in rows}
        ids = ",".join(str(cid_of[k]) for k, _, _ in dead)
        tracked = con.execute(f"""SELECT COUNT(DISTINCT l.company_id) FROM dim_company_location l
                                  JOIN fact_status_event e USING (location_id) WHERE l.company_id IN ({ids})""").fetchone()[0]
    print(f"  closed in the registry: {len(dead)}" + (f" ({tracked} of them have a status you set in the app)" if tracked else ""))
    for key, name, reason in dead[:10]:
        print(f"    {key}  {name}  [{reason}]")
    if dry_run or not dead:
        return {"dead": len(dead), "recorded": 0}
    new, deact = record_dead(con, dead, "registry")
    print(f"  recorded {new} new in dim_dead_company; {deact} companies deactivated")
    return {"dead": len(dead), "recorded": new}


# ------------------------------------------------------------------ websites

def host_of(url):
    """The exact hostname of a company URL (www. kept: it is the name that must resolve)."""
    if not url:
        return None
    u = urlsplit(url if "//" in url else "//" + url.strip())
    return (u.hostname or "").lower() or None


def doh_status(host, base):
    """DNS answer over HTTPS: 3 = NXDOMAIN, 0 = exists (maybe without an address), None = couldn't ask."""
    for _ in range(2):
        try:
            r = requests.get(base, params={"name": host, "type": "A"}, headers={"accept": "application/dns-json"}, timeout=10).json()
            return r.get("Status")
        except (requests.RequestException, ValueError):
            time.sleep(1)
    return None


def confirmed_nxdomain(host):
    """True only if both public resolvers say the name does not exist."""
    return doh_status(host, "https://dns.google/resolve") == 3 and doh_status(host, "https://cloudflare-dns.com/dns-query") == 3


def check_host(host):
    """(outcome, detail) for one host. Only dns_fail and conn_fail are dead signals."""
    try:
        socket.getaddrinfo(host, 443)
    except socket.gaierror as e:
        if e.errno in NXDOMAIN:
            return ("dns_fail", "NXDOMAIN (3 resolvers)") if confirmed_nxdomain(host) else ("dns_unconfirmed", "this machine's resolver failed, public ones did not agree")
        return "conn_error", f"dns error {e.errno}"
    except UnicodeError:
        return "conn_error", "bad hostname"
    last = ("conn_error", "")
    for scheme in ("https", "http"):
        try:
            r = requests.get(f"{scheme}://{host}", headers=HEADERS, timeout=(6, 10), allow_redirects=True, stream=True)
            code = r.status_code
            r.close()
            if code < 400 or code in (401, 403, 405, 429):
                return "ok", str(code)  # alive (maybe just blocking bots)
            last = ("http_error", str(code))
        except requests.exceptions.SSLError as e:
            last = ("ssl_error", str(e)[:80])
        except requests.exceptions.Timeout:
            last = ("timeout", "")
        except requests.exceptions.ConnectionError as e:
            msg = str(e)
            refused = any(t in msg for t in ("10061", "Connection refused", "actively refused"))
            last = ("conn_fail", "refused") if refused else ("conn_error", msg[:80])
        except requests.RequestException as e:
            last = ("conn_error", e.__class__.__name__)
    return last


def network_is_up():
    for h in ("example.com", "wikipedia.org", "cloudflare.com"):
        if check_host(h)[0] == "ok":
            return True
    return False


def run_websites(con, dry_run, limit, min_days, min_checks):
    by_host = defaultdict(list)
    for r in con.execute("""SELECT company_id, company_key, name, website_url FROM dim_company
                            WHERE is_active = 1 AND website_url IS NOT NULL AND company_key NOT LIKE 'gov-%'"""):
        h = host_of(r["website_url"])
        bare = (h or "").removeprefix("www.")
        if h and "." in h and not any(bare == s or bare.endswith("." + s) for s in SKIP_HOSTS):
            by_host[h].append((r["company_id"], r["company_key"], r["name"]))
    by_host = {h: c for h, c in by_host.items() if len(c) <= 3}  # a host shared by many companies is a platform, not a company site
    hosts = sorted(by_host)[:limit] if limit else sorted(by_host)
    print(f"websites: checking {len(hosts)} hosts ({sum(len(by_host[h]) for h in hosts)} companies)...", flush=True)
    if not network_is_up():
        print("  our own network looks down (example.com / wikipedia.org / cloudflare.com all failed): nothing recorded")
        return {"checked": 0}
    t0 = time.time()
    with ThreadPoolExecutor(40) as ex:
        results = list(ex.map(check_host, hosts))
    outcomes = Counter(o for o, _ in results)
    signals = sum(outcomes[o] for o in DEAD_SIGNALS)
    invalid = hosts and signals / len(hosts) > MAX_INVALID_RATE
    print(f"  done in {time.time() - t0:.0f}s: {dict(outcomes.most_common())}")
    if invalid:
        print(f"  WARNING: {signals}/{len(hosts)} sites failed in one run - that points to our network, not the companies. "
              f"These results are stored as 'invalid_run' and count for nothing.")
    if dry_run:
        for (h, (o, d)) in [(h, r) for h, r in zip(hosts, results) if r[0] in DEAD_SIGNALS][:15]:
            print(f"    {o:9} {h}  {d}  <- {by_host[h][0][2]}")
        return {"checked": len(hosts), "signals": signals}
    with con:
        for h, (o, d) in zip(hosts, results):
            for cid, _, _ in by_host[h]:
                con.execute("INSERT INTO fact_site_check (company_id, host, outcome, detail) VALUES (?, ?, ?, ?)",
                            (cid, h, "invalid_run" if (invalid and o in DEAD_SIGNALS) else o, d))
    dead = sites_confirmed_dead(con, min_days, min_checks)
    for key, name, reason in dead[:15]:
        print(f"    {key}  {name}  [{reason}]")
    new, deact = record_dead(con, dead, "website") if dead else (0, 0)
    print(f"  confirmed dead (>= {min_checks} dead-signal checks on separate days over >= {min_days} days): {len(dead)}; "
          f"recorded {new} new, {deact} companies deactivated")
    return {"checked": len(hosts), "signals": signals, "dead": len(dead)}


def sites_confirmed_dead(con, min_days, min_checks):
    """Companies whose last `min_checks` daily checks were all dead signals, spanning at least `min_days` days."""
    dead = []
    for c in con.execute("""SELECT DISTINCT f.company_id, c.company_key, c.name FROM fact_site_check f JOIN dim_company c USING (company_id)
                            WHERE c.is_active = 1 AND c.company_key NOT IN (SELECT company_key FROM dim_dead_company)
                            AND f.outcome IN ('dns_fail', 'conn_fail')""").fetchall():
        # the last check of each calendar day, newest first
        days = con.execute("""SELECT date(checked_at) d, outcome, host, MAX(checked_at) t FROM fact_site_check
                              WHERE company_id = ? AND outcome != 'invalid_run' GROUP BY date(checked_at) ORDER BY d DESC LIMIT ?""",
                           (c["company_id"], min_checks)).fetchall()
        if len(days) < min_checks or any(d["outcome"] not in DEAD_SIGNALS for d in days):
            continue
        span = con.execute("SELECT julianday(?) - julianday(?)", (days[0]["d"], days[-1]["d"])).fetchone()[0]
        if span >= min_days:
            dead.append((c["company_key"], c["name"], f"website down: {days[0]['host']} ({days[0]['outcome']}) in {min_checks} checks over {int(span)} days"))
    return dead


# ------------------------------------------------------------------ main

def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    opt = dict(a.lstrip("-").split("=", 1) if "=" in a else (a.lstrip("-"), True) for a in argv if a.startswith("--"))
    what = {"registry", "websites"} & set(args) or {"registry", "websites"}
    dry = bool(opt.get("dry-run"))
    con = connect()
    if "registry" in what:
        run_registry(con, dry)
    if "websites" in what:
        run_websites(con, dry, int(opt["limit"]) if "limit" in opt else None, int(opt.get("min-days", 14)), int(opt.get("min-checks", 3)))
    total = con.execute("SELECT COUNT(*) FROM dim_dead_company").fetchone()[0]
    by = dict(con.execute("SELECT COALESCE(detector, '?'), COUNT(*) FROM dim_dead_company GROUP BY 1").fetchall())
    print(f"dim_dead_company now holds {total} companies {by}")


if __name__ == "__main__":
    main(sys.argv[1:])
