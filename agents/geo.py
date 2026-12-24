"""Geocoding for the agents: reuses build_data.resolve (Nominatim + geocode_cache, 1 req/s)."""
import re

from build_data import resolve

# Israel bounding box: a geocoder answer outside it is rejected
LAT_RANGE, LON_RANGE = (29.4, 33.5), (34.2, 35.95)
_STREET_PREFIX = re.compile(r"^(?:רחוב|רח['׳]?|שדרות|שד['׳]?)\s+")


_PREFIXES = ("רחוב", "רח'", "רח׳", "שדרות", "שד'", "שד׳", "שד", "דרך")


def street_variants(street):
    """Spelling variants of a Hebrew street name to retry against the geocoder, most specific first.

    Covers prefixes (רחוב / שדרות / דרך, abbreviated or not), quote styles, parentheses, and the municipal
    "surname first-name" order that OpenStreetMap writes the other way round (אורלוב חנה -> חנה אורלוב).
    """
    s = re.sub(r"\s+", " ", street.strip())
    no_paren = re.sub(r"\s*\([^)]*\)", "", s).strip()
    out = [s]
    for src in dict.fromkeys([s, no_paren]):
        prefix = ""
        base = src
        for p in _PREFIXES:
            if base.startswith(p + " "):
                prefix, base = p, base[len(p) + 1:].strip()
                break
        base = base.replace("״", '"').replace("׳", "'")
        words = base.replace('"', "").replace("'", "").split()
        forms = [base, " ".join(words)]
        if 2 <= len(words) <= 3:
            forms += [" ".join(words[1:] + words[:1]), " ".join(words[-1:] + words[:-1])]  # rotated name order
            if len(words) == 3:
                forms.append(words[2] + " " + words[0] + "-" + words[1])
        for f in forms:
            out.append(f)
            if prefix in ("שד", "שד'", "שד׳", "שדרות"):
                out.append("שדרות " + f)
            elif prefix == "דרך":
                out += ["דרך " + f, "דרך " + " ".join(f.split()[::-1]) if len(f.split()) > 1 else f]
            else:
                out += ["שדרות " + f, "רחוב " + f]
    seen, res = set(), []
    for v in out:
        v = re.sub(r"\s+", " ", v).strip()
        if v and v not in seen and (v == s or "(" not in v):
            seen.add(v)
            res.append(v)
    return res


def in_israel(lat, lon):
    return LAT_RANGE[0] <= lat <= LAT_RANGE[1] and LON_RANGE[0] <= lon <= LON_RANGE[1]


# Rough boxes, to reject a same-named street in another city when the query names one of these cities.
CITY_BOX = {"תל אביב-יפו": ((32.02, 32.15), (34.74, 34.83))}


def geocode_address(cache, street, number, city):
    """(street, number, city) -> (lat, lon, street_used) or None. Tries street spelling variants and, for
    hyphenated city names, the short form too ("תל אביב-יפו" then "תל אביב")."""
    box = CITY_BOX.get(city)
    cities = list(dict.fromkeys([city, city.split("-")[0].strip()]))
    for v in street_variants(street):
        for c in cities:
            q = f"{v} {number}, {c}" if number else f"{v}, {c}"
            hit = resolve(cache, q)
            if hit and in_israel(*hit) and (not box or (box[0][0] <= hit[0] <= box[0][1] and box[1][0] <= hit[1] <= box[1][1])):
                return hit[0], hit[1], v
    return None


def city_exists(cache, city):
    """True when the geocoder knows `city` as a place in Israel (validates LLM-proposed cities)."""
    hit = resolve(cache, f"{city}, ישראל")
    return bool(hit and in_israel(*hit))
