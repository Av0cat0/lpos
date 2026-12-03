"""City agent: locations with no city. Source city from the company's source GUID; if '*', web search."""
from agents import geo, search, store
from agents.base import BaseAgent, Result, case_vars, confident


class CityAgent(BaseAgent):
    name = "city"

    def select_ids(self, con):
        return store.location_ids(con, "l.city_id IS NULL")

    def load(self, con, target_id):
        return store.load_location(con, target_id)

    def missing(self, row):
        return ["city"]

    def try_code(self, ctx, row):
        cities = store.source_cities(ctx.con, row["source_guids"])
        if len(cities) == 1:
            return Result("handoff", f"city from source GUID: {cities[0]}", {"city": cities[0]})
        return Result("fail", "source covers every city ('*') or several cities" if not cities else f"sources disagree: {cities}")

    def try_llm(self, ctx, row):
        ans, ev, tokens = self.research(ctx, case_vars(row))
        if not ev.sources:
            return Result("skip", "web search returned nothing (rate-limited or offline?)")
        if not confident(ans, ev) or not ans.get("city"):
            return Result("fail", "model found no confident city in the sources", tokens=tokens)
        city = str(ans["city"]).strip()
        if not search.grounded_city(ev, city, row["name"]):
            return Result("fail", f"city '{city}' is not backed by a source mentioning the company", tokens=tokens)
        if not geo.city_exists(ctx.cache, city):
            return Result("fail", f"city not recognised by geocoder: {city}", tokens=tokens)
        return Result("handoff", f"city {city} ({ans['source_urls'][0]})", {"city": city}, tokens)

    def apply(self, ctx, row, result):
        city = result.data["city"]
        store.set_location_city(ctx.con, row["location_id"], store.city_id_for(ctx.con, city), city, bool(row["street_name"]))
