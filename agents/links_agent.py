"""Links agent: fills a company's missing website / LinkedIn URL.

Code first (LinkedIn link on the company's own site); web search only for the rest. Every URL must be live
(LinkedIn only needs the right /company/ shape, it blocks bots). Failure only reports; the company row is fine.
"""
import re

from agents import search, store, web
from agents.base import BaseAgent, Result, case_vars, confident

_LI = re.compile(r"^https://www\.linkedin\.com/company/[A-Za-z0-9_%\-.]+$")


def _clean_linkedin(url):
    m = re.match(r"^https?://(?:[a-z]{2,3}\.)?linkedin\.com/company/([A-Za-z0-9_%\-.]+)", str(url or ""), re.I)
    return f"https://www.linkedin.com/company/{m.group(1)}" if m else None


class LinksAgent(BaseAgent):
    name = "links"
    target_type = "company"
    escalate_to_problematic = False

    def select_ids(self, con):
        return [r[0] for r in con.execute("""SELECT company_id FROM dim_company
                                             WHERE is_active = 1 AND (website_url IS NULL OR linkedin_url IS NULL)""")]

    def load(self, con, target_id):
        c = store.load_company(con, target_id)
        if c and (c["website_url"] is None or c["linkedin_url"] is None):
            c["location_id"] = None
            return c
        return None

    def missing(self, row):
        return [m for m, v in (("website", row["website_url"]), ("linkedin", row["linkedin_url"])) if not v]

    def try_code(self, ctx, row):
        if row["linkedin_url"] or not row["website_url"] or web.is_directory(row["website_url"]):
            return None  # nothing code can do without a website to read
        li = web.find_linkedin(web.site_pages(row["website_url"]))
        if li and (web.linkedin_matches(li, row["name"], row["website_url"]) or re.search(r"/company/\d+$", li)):
            return Result("fixed", "LinkedIn link found on company website", {"linkedin": li})
        if li:
            return Result("fail", f"LinkedIn link on website ({li}) does not match the company name")
        return Result("fail", "no LinkedIn link on company website")

    def try_llm(self, ctx, row):
        want = self.missing(row)
        ans, ev, tokens = self.research(ctx, case_vars(row, want=" and ".join(want), wanted=want))
        if not ev.sources:
            return Result("skip", "web search returned nothing (rate-limited or offline?)")
        if not confident(ans, ev):
            return Result("fail", "model found no confident link in the sources", tokens=tokens)
        data = {}
        site = ans.get("website")
        if "website" in want and isinstance(site, str) and site.startswith("http") and not search.SKIP_FETCH.search(site) and not web.is_directory(site):
            if search.grounded_url(ev, site) and web.url_alive(site):  # must be a result URL and live
                data["website"] = site
        li = _clean_linkedin(ans.get("linkedin"))
        if "linkedin" in want and li and search.grounded_url(ev, li)                 and web.linkedin_matches(li, row["name"], data.get("website") or row["website_url"]):
            data["linkedin"] = li
        if not data:
            return Result("fail", "links were missing, not in the sources, or dead", tokens=tokens)
        return Result("fixed", f"model ({ans['source_urls'][0]})", data, tokens)

    def apply(self, ctx, row, result):
        store.set_company_links(ctx.con, row["company_id"], result.data.get("website"), result.data.get("linkedin"))
