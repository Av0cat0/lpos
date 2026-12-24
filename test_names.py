"""Regression tests for names.py. Run:  python test_names.py   (no test framework needed)"""
import names as N

COMPANY_PAIRS = [  # (English, Hebrew) that must share a skeleton
    ("Wix", "וויקס"), ("Wix.com Ltd.", 'וויקס בע"מ'), ("Vayyar", "ואיאר"), ("Muzli", "מוזלי"), ("Tagado", "טאגדו"),
    ("Lumiweave", "לומיוויב"), ("Momentum Labs", "מומנטום לאבס"), ("Enquantum", "אנקוונטום"), ("Eta-Bar", "אטא-בר"),
    ("Cyber Advisory Excellence", "סייבר אדבייזורי אקסלנס"), ("Blue Tree Technologies", "בלו-טרי טכנולוגיות"),
    ("ReasonLabs", "ריזון לאבס"), ("Hello Heart", "הלו הארט"), ("Check Point", "צ'ק פוינט"), ("Mobileye", "מובילאיי"), ("Gett", 'גט בע"מ'),
]
STREET_PAIRS = [
    ("Lipsky", "ליפסקי"), ("Lipski", "ליפסקי"), ("Derech Namir", "דרך נמיר"), ("Derekh Namir", "דרך נמיר"), ("Harkavi", "הרכבי"),
    ("Haercavi", "הרכבי"), ("Yigal Alon St", "יגאל אלון"), ("Yigal Alon", "אלון יגאל"), ("Menachem Begin Road", "מנחם בגין"),
    ("HaArbaa", "הארבעה"), ("HaArba'a St", "הארבעה"), ("Sderot Rothschild", "שדרות רוטשילד"), ("Rothschild Blvd", "שדרות רוטשילד"),
    ("Ibn Gabirol", "אבן גבירול"), ("Jabotinsky", "ז'בוטינסקי"), ("Ahad Ha'am", "אחד העם"), ("Raoul Wallenberg", "ראול ולנברג"),
    ("HaHashmonaim", "החשמונאים"), ("Totzeret HaAretz", "תוצרת הארץ"),
]
DISTINCT = [("Wix", "Monday"), ("Vayyar", "Gett"), ("Muzli", "Mobileye"), ("Lipsky", "Rothschild"), ("Harkavi", "Namir")]


def test_same_language_keys():
    assert N.name_key("Wix.com Ltd.") == N.name_key("WIX LTD") == "wix"
    assert N.name_key('וויקס בע"מ') == N.name_key("וויקס בע~מ") == "וויקס"
    assert N.name_key("ReasonLabs") == N.name_key("Reason Labs Ltd") == "reason labs"
    assert N.core_key("Acme Technologies Israel Ltd") == "acme"
    assert N.core_key('אקמה טכנולוגיות ישראל בע"מ') == "אקמה"


def test_company_names_match_across_languages():
    bad = [(e, h) for e, h in COMPANY_PAIRS if N.skeleton_key(e) != N.skeleton_key(h)]
    assert not bad, bad


def test_streets_match_across_languages_and_word_order():
    bad = [(e, h) for e, h in STREET_PAIRS if N.street_skeleton(e) != N.street_skeleton(h)]
    assert not bad, bad


def test_different_names_do_not_collide():
    clash = [(a, b) for a, b in DISTINCT if N.skeleton_key(a) == N.skeleton_key(b) or N.street_skeleton(a) == N.street_skeleton(b)]
    assert not clash, clash


def test_street_cleaning():
    assert N.clean_street_he("שד' רוטשילד קומה 3") == "שדרות רוטשילד"
    assert N.street_key_he("שדרות רוטשילד") == N.street_key_he("שד' רוטשילד")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print("ok  ", t.__name__)
    print(f"{len(tests)} passed")
