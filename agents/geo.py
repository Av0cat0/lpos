"""Geocoding for the agents: reuses build_data.resolve (Nominatim + geocode_cache, 1 req/s)."""
import re

from build_data import resolve

# Israel bounding box: a geocoder answer outside it is rejected
LAT_RANGE, LON_RANGE = (29.4, 33.5), (34.2, 35.95)
_STREET_PREFIX = re.compile(r"^(?:רחוב|רח['׳]?|שדרות|שד['׳]?)\s+")


def street_variants(street):
    """Spelling variants of a Hebrew street name to retry against the geocoder, most specific first."""
    s = street.strip()
    base = _STREET_PREFIX.sub("", s)
    out = [s, base, base.replace("״", '"').replace("׳", "'"), base.replace('"', "").replace("'", ""), "שדרות " + base, "רחוב " + base]
    seen, res = set(), []
    for v in out:
        v = re.sub(r"\s+", " ", v).strip()
        if v and v not in seen:
            seen.add(v)
            res.append(v)
    return res


def in_israel(lat, lon):
    return LAT_RANGE[0] <= lat <= LAT_RANGE[1] and LON_RANGE[0] <= lon <= LON_RANGE[1]


def geocode_address(cache, street, number, city):
    """(street, number, city) -> (lat, lon, street_used) or None. Tries street spelling variants."""
    for v in street_variants(street):
        q = f"{v} {number}, {city}" if number else f"{v}, {city}"
        hit = resolve(cache, q)
        if hit and in_israel(*hit):
            return hit[0], hit[1], v
    return None


def city_exists(cache, city):
    """True when the geocoder knows `city` as a place in Israel (validates LLM-proposed cities)."""
    hit = resolve(cache, f"{city}, ישראל")
    return bool(hit and in_israel(*hit))
