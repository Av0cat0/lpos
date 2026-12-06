"""Partial-address agent (street without number / street not found) and city-only agent (city, no street).

Both resolve to a real street address that geocodes inside Israel; anything weaker fails (no approximate pins).
"""
from agents import geo, search, store, web
from agents.base import BaseAgent, Result, case_vars, confident


class _AddressAgent(BaseAgent):
    def load(self, con, target_id):
        return store.load_location(con, target_id)

    def _finish(self, ctx, row, street, number, how, tokens=0):
        """Geocode a candidate address; fixed only when it resolves."""
        hit = geo.geocode_address(ctx.cache, street, number, row["city"])
        if not hit:
            return Result("fail", f"{how}: '{street} {number}' did not geocode in {row['city']}", tokens=tokens)
        lat, lon, street_used = hit
        return Result("fixed", f"{how}: {street_used} {number}", {"street": street_used, "number": number, "lat": lat, "lon": lon}, tokens)

    def apply(self, ctx, row, result):
        d = result.data
        store.set_location_ok(ctx.con, row["location_id"], row["city_id"], row["city"], d["street"], d["number"], d["lat"], d["lon"])

    def try_llm(self, ctx, row):
        ans, ev, tokens = self.research(ctx, case_vars(row))
        if not ev.sources:
            return Result("skip", "web search returned nothing (rate-limited or offline?)")
        if not confident(ans, ev) or not ans.get("street") or not ans.get("house_number"):
            return Result("fail", "model found no confident street address in the sources", tokens=tokens)
        street, number = str(ans["street"]).strip(), str(ans["house_number"]).strip()
        own = case_vars(row)["website_host"]
        if not search.grounded_address(ev, street, number, row["name"], own):  # no invented or unrelated addresses
            return Result("fail", f"'{street} {number}' not found on any source page that names the company", tokens=tokens)
        return self._finish(ctx, row, street, number, f"model ({ans['source_urls'][0]})", tokens)

    def _site_pages(self, row):
        url = row["website_url"]
        return web.site_pages(url) if url and not web.is_directory(url) else []


class PartialAddressAgent(_AddressAgent):
    name = "partial_address"

    def select_ids(self, con):
        return store.location_ids(con, "l.city_id IS NOT NULL AND l.street_name IS NOT NULL")

    def missing(self, row):
        return ["house_number"] if not row["house_number"] else ["geocodable_address"]

    def try_code(self, ctx, row):
        if row["house_number"]:  # street + number present but not found: retry spelling variants
            res = self._finish(ctx, row, row["street_name"], row["house_number"], "street-name variants")
            if res.status == "fixed":
                return res
        pages = self._site_pages(row)
        found = web.find_address(pages, row["city"], street=row["street_name"]) if pages else None
        if found:
            return self._finish(ctx, row, found[0], found[1], "company website")
        return Result("fail", "street spelling variants / company website gave no usable number")


class CityOnlyAgent(_AddressAgent):
    name = "city_only"

    def select_ids(self, con):
        return store.location_ids(con, "l.city_id IS NOT NULL AND l.street_name IS NULL")

    def missing(self, row):
        return ["street_address"]

    def try_code(self, ctx, row):
        sib = store.sibling_ok_address(ctx.con, row["company_id"], row["city_id"], row["location_id"])
        if sib:
            return self._finish(ctx, row, sib["street_name"], sib["house_number"], "same company, resolved location in same city")
        pages = self._site_pages(row)
        found = web.find_address(pages, row["city"]) if pages else None
        if found:
            return self._finish(ctx, row, found[0], found[1], "company website")
        return Result("fail", "no address on the company website" if pages else "no reachable company website")
