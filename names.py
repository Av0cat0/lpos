"""Name and street normalisation across Hebrew and English (pure functions, no I/O).

Three keys are derived from a company name, from strict to loose:

  name_key      same language, cleaned: lower-cased, quotes/dashes/punctuation folded, legal suffix removed
                ('Wix.com Ltd.' and 'WIX LTD' -> 'wix';  'וויקס בע"מ' and 'וויקס בע~מ' -> 'וויקס')
  core_key      name_key without generic words ('technologies', 'labs', 'israel', 'טכנולוגיות', 'לאבס' ...)
                ('Acme Technologies Israel' -> 'acme')
  skeleton_key  a rough consonant skeleton that is the SAME for a Hebrew name and its English spelling:
                'וויקס' / 'Wix' -> 'bks',  'ואיאר' / 'Vayyar' -> 'br'.  Used only to propose candidates:
                different words can share a skeleton, so a match is a lead for a human, never a merge.

Streets get the same treatment (street_key_he / street_key_en / street_skeleton) so 'Lipsky', 'Lipski' and
'ליפסקי' land on one key.
"""
import re
import unicodedata

HEB = re.compile(r"[\u0590-\u05ff]")
LAT = re.compile(r"[A-Za-z]")
NIQQUD = re.compile(r"[\u0591-\u05c7]")
QUOTES = re.compile(r"[\"'`´’‘“”„״׳~]")
FINALS = str.maketrans("ךםןףץ", "כמנפצ")

LEGAL_EN = {"ltd", "limited", "inc", "incorporated", "llc", "llp", "lp", "corp", "corporation", "co", "company", "gmbh", "ag", "bv",
            "sa", "plc", "pty", "pvt", "ltda", "srl", "oy", "ab", "as", "nv", "bhd"}
LEGAL_HE_PHRASES = ["חברה ממשלתית עירונית", "חברה ממשלתית", "חברה לתועלת הציבור", "חל צ", "בע מ", "בעמ", "שותפות מוגבלת", "ש מ", "חברה פרטית", "חברה ציבורית"]
TLD_EN = {"com", "io", "ai", "net", "org", "app", "co", "il", "dev", "tech"}
GENERIC_EN = {"technologies", "technology", "tech", "labs", "lab", "laboratories", "systems", "system", "solutions", "software", "group",
              "holdings", "holding", "international", "intl", "global", "israel", "il", "digital", "ventures", "networks", "network",
              "industries", "services", "the", "and", "of"}
GENERIC_HE = {"טכנולוגיות", "טכנולוגיה", "מערכות", "פתרונות", "תוכנה", "קבוצת", "קבוצה", "אחזקות", "בינלאומי", "ישראל", "דיגיטל", "שרותי",
              "שירותי", "תעשיות", "ניהול", "פיתוח", "ופיתוח", "מחקר",
              # Hebrew spellings of the English generics (ריזון לאבס = Reason Labs)
              "לאבס", "לאב", "טק", "טקנולוגיז", "טכנולוגיז", "סיסטמס", "סיסטם", "סולושנס", "סופטוור", "גרופ", "הולדינגס", "נטוורקס",
              "ונצרס", "אינטרנשיונל", "גלובל", "אינדסטריז", "סרוויסס"}
_GENERIC_HE_FOLDED = {w.translate(FINALS) for w in GENERIC_HE}


def script(s):
    """'he' | 'en' | 'other' - by which alphabet dominates."""
    h, l = len(HEB.findall(s or "")), len(LAT.findall(s or ""))
    return "he" if h > l else "en" if l else "other"


def _prep(name):
    """Split camelCase ('ReasonLabs' -> 'Reason Labs') before lower-casing."""
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name or "")


def _base(s):
    s = unicodedata.normalize("NFKC", s or "")
    s = NIQQUD.sub("", s).lower()
    s = QUOTES.sub("", s)
    s = re.sub(r"\(.*?\)", " ", s)           # '(2014)', '(israel)', '(חל"צ)'
    s = re.sub(r"[\-–—_/.,:;|&+!?*#@\\]", " ", s)
    return s.translate(FINALS)


def name_key(name):
    lang = script(name)
    s = _base(_prep(name))
    if lang == "he":
        for ph in LEGAL_HE_PHRASES:
            s = re.sub(rf"(?:^|\s){ph}(?:\s|$)", " ", s)
    else:
        words = [w for w in s.split() if w not in LEGAL_EN]
        while len(words) > 1 and words[-1] in TLD_EN:   # 'wix.com' -> 'wix'
            words.pop()
        s = " ".join(words)
    return " ".join(s.split())


def core_key(name):
    words = name_key(name).split()
    generic = _GENERIC_HE_FOLDED if script(name) == "he" else GENERIC_EN
    core = [w for w in words if w not in generic]
    return " ".join(core or words)


# ------------------------------------------------------------------ phonetic skeleton
# One class per sound family, shared by both alphabets: b/v/w/ב, s/z/ס/ז/ש, k/c/q/ק/כ, p/f/פ, t/ט/ת, ts/tz/צ -> c.
# Silent or ambiguous letters are dropped on both sides: vowels, h, and Hebrew א ה ע ח (so 'ch'/'kh' vanish too).

_HE = {"ב": "b", "ג": "g", "ד": "d", "ז": "s", "ט": "t", "כ": "k", "ל": "l", "מ": "m", "נ": "n", "ס": "s",
       "פ": "p", "צ": "c", "ק": "k", "ר": "r", "ש": "s", "ת": "t"}


def _skel_he(word):
    out, i = [], 0
    while i < len(word):
        ch = word[i]
        nxt = word[i + 1] if i + 1 < len(word) else ""
        if nxt in ("'", "׳") and ch in "גזצ":          # geresh letters: ג' ז' = j, צ' = ch (dropped like h)
            out.append("j" if ch in "גז" else "")
            i += 2
            continue
        if ch == "ו":
            c = "b" if i == 0 or word[i - 1] == "ו" else ""   # 'ו' opens a word as v/w; inside a word it is a vowel (o/u)
        elif ch == "י":
            c = "j" if i == 0 else ""
        elif ch in "אהעח'׳":
            c = ""
        else:
            c = _HE.get(ch, ch if ch.isdigit() else "")
        out.append(c)
        i += 1
    return "".join(out)


_EN_DIGRAPHS = [("tsch", "C"), ("sch", "s"), ("tch", "C"), ("tz", "C"), ("ts", "C"), ("sh", "s"), ("ch", ""), ("kh", ""), ("ph", "p"),
                ("th", "t"), ("ck", "k"), ("qu", "kb"), ("gh", ""), ("ee", "i"), ("oo", "u")]


def _skel_en(word):
    w = re.sub(r"[^a-z0-9]", "", word)
    for a, b in _EN_DIGRAPHS:
        w = w.replace(a, b)
    w = w.replace("x", "ks")
    out = []
    for i, ch in enumerate(w):
        if ch == "c":
            c = "s" if i + 1 < len(w) and w[i + 1] in "eiy" else "k"   # 'c' before e/i/y is /s/, otherwise /k/
        elif ch == "C":
            c = "c"                                                      # from ts / tz / tch
        elif ch in "qk":
            c = "k"
        elif ch in "wvb":
            c = "b"
        elif ch in "zs":
            c = "s"
        elif ch in "fp":
            c = "p"
        elif ch == "y":
            c = "j" if i == 0 else ""
        elif ch in "aeiouh":
            c = ""
        else:
            c = ch
        out.append(c)
    return "".join(out)


def _he_words(s):
    """Hebrew text -> words with punctuation folded but geresh kept (needed by _skel_he)."""
    s = NIQQUD.sub("", unicodedata.normalize("NFKC", s or "")).translate(FINALS)
    s = re.sub(r"[\-–—_/.,:;|&+!?*#@\\\"״~()]", " ", s)
    return s.split()


def _squash(s):
    return re.sub(r"(.)\1+", r"\1", s)


def skeleton_key(name):
    """Language-independent consonant skeleton of a name (legal suffix and generic words removed)."""
    if script(name) == "he":
        name = re.sub(r"בע\s*[\"״”~']?\s*מ(?![א-ת])", " ", name)
        words = [w for w in _he_words(name) if w not in _GENERIC_HE_FOLDED]
        if not words:
            words = _he_words(name)
        return _squash("".join(_skel_he(w) for w in words))
    return _squash("".join(_skel_en(w) for w in core_key(name).split()))


# ------------------------------------------------------------------ streets

ABBREV_HE = [(r"\bתא\b", "תל אביב"), (r"\bפת\b", "פתח תקווה"), (r"\bרג\b", "רמת גן"), (r"\bבש\b", "באר שבע"), (r"\bרל\b", "ראשון לציון")]
STREET_WORDS_HE = r"(?:דרך|שדרות|רחוב|סמטת|סמטה|כיכר|שכונת|שכונה|מעלה|גשר)"
STREET_WORDS_EN = {"street", "st", "road", "rd", "boulevard", "blvd", "avenue", "ave", "derech", "derekh", "sderot", "rehov", "rechov",
                   "alley", "square", "way"}


def clean_street_he(s):
    """Hebrew street text with abbreviations expanded and floor/suite details removed:
    "שד' רוטשילד קומה 3" -> "שדרות רוטשילד"."""
    s = (s or "").strip()
    s = re.sub(r"(?:קומה|ק['׳])\s*\d+.*$", "", s)
    s = re.sub(r"\bשד['׳]", "שדרות", s)
    s = re.sub(r"\bרח['׳]", "רחוב", s)
    for pat, rep in ABBREV_HE:
        s = re.sub(pat, rep, s)
    return " ".join(s.split())


def street_key_he(s):
    """Comparable Hebrew street key: prefix word and punctuation dropped, words sorted (order differs between sources)."""
    s = re.sub(rf"^{STREET_WORDS_HE}\s+", "", clean_street_he(s))
    s = NIQQUD.sub("", QUOTES.sub("", s)).translate(FINALS)
    s = re.sub(r"[\-–—.,]", " ", s)
    return " ".join(sorted(s.split()))


def street_key_en(s):
    s = re.sub(r"[^a-z0-9 ]", " ", QUOTES.sub("", (s or "").lower()))
    return " ".join(sorted(w for w in s.split() if w not in STREET_WORDS_EN))


def street_skeleton(s):
    """Phonetic key of a street name in either language; the same street gets the same key whatever the English
    spelling ('Lipsky' / 'Lipski' / 'Haercavi' / 'Harkavi') and whichever word order."""
    if script(s) == "he":
        s = re.sub(rf"^{STREET_WORDS_HE}\s+", "", clean_street_he(s))
        words = [_skel_he(w) for w in _he_words(s)]
    else:
        words = [_skel_en(w) for w in street_key_en(s).split()]
    return _squash("".join(sorted(w for w in words if w)))
