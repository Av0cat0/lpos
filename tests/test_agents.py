"""Code-only tests: python -m pytest tests  (or python -m unittest). No network, no LLM."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agents import geo, llm, search, spec, store, web
from agents.base import BaseAgent, Ctx, Result, confident
from agents.llm import _parse_json
from agents.orchestrator import MAX_CASES, draw_cases
from db import connect


def make_db():
    con = connect(Path(tempfile.mkdtemp()) / "t.db")
    with con:
        con.execute("INSERT INTO dim_source (source_name, city) VALUES ('gs', 'תל אביב-יפו')")
        guid = con.execute("SELECT source_guid FROM dim_source").fetchone()[0]
        for i in range(300):
            con.execute("INSERT INTO dim_company (company_key, name, source_guids) VALUES (?, ?, ?)", (f"k{i}", f"co{i}", json.dumps([guid])))
            con.execute("""INSERT INTO dim_company_location (location_key, company_id, is_address_ok, address_issue)
                           VALUES (?, ?, 0, 'no city or street address in source')""", (f"l{i}", i + 1))
    return con


class Tests(unittest.TestCase):
    def test_street_variants(self):
        v = geo.street_variants("רחוב הרצל")
        self.assertIn("הרצל", v)
        self.assertEqual(len(v), len(set(v)))

    def test_find_address_marked_hebrew(self):
        html = "<p>משרדינו בתל אביב-יפו, ברחוב אלוף מגן קלמן 3 קומה 2</p>"
        self.assertEqual(web.find_address([html], "תל אביב-יפו"), ("אלוף מגן קלמן", "3"))

    def test_find_address_needs_city(self):
        self.assertIsNone(web.find_address(["<p>רחוב הרצל 5</p>"], "חיפה"))

    def test_find_address_known_street(self):
        self.assertEqual(web.find_address(["<p>הרצל 12, חיפה</p>"], "חיפה", street="הרצל"), ("הרצל", "12"))

    def test_json_ld(self):
        html = '<script type="application/ld+json">{"address": {"streetAddress": "הרצל 7", "addressLocality": "חיפה"}}</script>'
        self.assertEqual(web.find_address([html], "חיפה"), ("הרצל", "7"))

    def test_linkedin(self):
        self.assertEqual(web.find_linkedin(['<a href="https://il.linkedin.com/company/acme-ltd/">x</a>']), "https://www.linkedin.com/company/acme-ltd")

    def test_validation_gate(self):
        self.assertFalse(confident({"found": True, "confidence": 0.9, "source_urls": []}))
        self.assertFalse(confident({"found": True, "confidence": 0.3, "source_urls": ["u"]}))
        self.assertTrue(confident({"found": True, "confidence": 0.8, "source_urls": ["u"]}))
        ev = search.Evidence([{"url": "https://a.co/x", "title": "", "snippet": "", "text": ""}])
        self.assertTrue(confident({"found": True, "confidence": 0.8, "source_urls": ["https://a.co/x"]}, ev))
        self.assertFalse(confident({"found": True, "confidence": 0.8, "source_urls": ["https://invented.co"]}, ev))

    def test_definitions_load(self):
        for name in ("city", "partial_address", "city_only", "links"):
            s = spec.load(name)
            self.assertEqual(s.name, name)
            self.assertTrue(s.description and s.system and s.queries({"wanted": ["website", "linkedin"]}))
            self.assertNotIn("{{", s.task({"name": "x"}))

    def test_spec_render_and_tags(self):
        s = spec.load("links")
        v = {"name": "Acme", "wanted": ["linkedin"], "want": "linkedin"}
        self.assertEqual(s.queries(v), ["site:linkedin.com/company Acme"])  # [website] lines skipped
        self.assertIn("Missing: linkedin", s.task(v))
        self.assertIn("Acme", spec.load("city").queries({"name": "Acme", "website_host": "acme.io"})[1])

    def test_grounded_address(self):
        ev = search.Evidence([{"url": "u", "title": "", "snippet": "המשרד שלנו: ברחוב הרצל 12, חיפה", "text": ""}])
        self.assertTrue(search.grounded_address(ev, "הרצל", "12"))
        self.assertTrue(search.grounded_address(ev, "רחוב הרצל", "12"))
        self.assertFalse(search.grounded_address(ev, "הרצל", "21"))  # invented number
        self.assertFalse(search.grounded_address(ev, "הרצל", "1"))   # prefix of 12 must not match

    def test_grounded_city_and_url(self):
        ev = search.Evidence([{"url": "https://acme.io/contact", "title": "Acme Ltd", "snippet": "Acme משרדים בחיפה", "text": ""}])
        self.assertTrue(search.grounded_city(ev, "חיפה", "Acme Ltd"))
        self.assertFalse(search.grounded_city(ev, "אילת", "Acme Ltd"))
        self.assertTrue(search.grounded_url(ev, "https://www.acme.io"))
        self.assertFalse(search.grounded_url(ev, "https://other.io"))

    def test_llm_ask_parses_json_and_counts_tokens_and_cost(self):
        reply = llm.claude_cli.Reply('Sure: {"found": false}', None, 8, 0.02)
        with mock.patch("agents.llm.claude_cli.ask", return_value=reply) as ask:
            m = llm.LLM("haiku")
            ans, tokens = m.ask("sys", "user")
        self.assertEqual((ans, tokens), ({"found": False}, 8))
        self.assertEqual((m.calls, m.tokens, m.cost), (1, 8, 0.02))
        self.assertEqual(ask.call_args.kwargs["model"], "haiku")

    def test_llm_slow_call_is_not_found_but_dead_claude_raises(self):
        m = llm.LLM("haiku")
        with mock.patch("agents.llm.claude_cli.ask", side_effect=llm.ClaudeTimeout("slow")):
            self.assertEqual(m.ask("s", "u"), (None, 0))
        with mock.patch("agents.llm.claude_cli.ask", side_effect=llm.ClaudeUnavailable("not signed in")):
            with self.assertRaises(llm.ClaudeUnavailable):
                m.ask("s", "u")

    def test_llm_available_reports_the_reason_when_not(self):
        with mock.patch("agents.llm.claude_cli.ask", return_value=llm.claude_cli.Reply('{"ok": true}', None, 5, 0)):
            self.assertTrue(llm.LLM.available("haiku")[0])
        with mock.patch("agents.llm.claude_cli.ask", side_effect=llm.ClaudeUnavailable("Claude returned an error: Not logged in.")):
            ok, msg = llm.LLM.available("haiku")
        self.assertFalse(ok)
        self.assertIn("Not logged in", msg)

    def test_a_dead_claude_stops_the_run_and_records_no_failure(self):
        class A(BaseAgent):
            name = "city_only"
            def try_llm(self, ctx, row): raise llm.ClaudeUnavailable("quota reached")
            def load(self, con, tid): return {"company_id": 1, "location_id": 2}
        ctx = Ctx(mock.Mock(), 0, object(), {})
        with self.assertRaises(llm.ClaudeUnavailable):
            A().run_case(ctx, 2)

    def test_research_uses_search_then_model(self):
        class A(BaseAgent):
            name = "city_only"
        fake_llm = mock.Mock(**{"ask.return_value": ({"found": True}, 7)})
        results = [{"href": "https://acme.io", "title": "Acme", "body": "Acme הרצל 12 חיפה"}]
        with mock.patch("agents.search._search", return_value=results), mock.patch("agents.search.web.fetch", return_value=None):
            ans, ev, tokens = A().research(Ctx(None, 0, fake_llm, {}), {"name": "Acme", "city": "חיפה"})
        self.assertEqual((ans, tokens, len(ev.sources)), ({"found": True}, 7, 1))
        self.assertIn("[1] https://acme.io", fake_llm.ask.call_args.args[1])

    def test_venue_sources_rejected_unless_own(self):
        shop = {"url": "https://www.sneakervista.com/en/store/9/foot-locker/", "title": "Foot Locker", "snippet": "", "text": ""}
        resto = {"url": "https://ontopo.com/he/il/page/1", "title": "Acme", "snippet": "", "text": ""}
        reg = {"url": "https://www.checkid.co.il/company/acme", "title": "Acme בע״מ", "snippet": "", "text": ""}
        self.assertTrue(search.is_venue(shop) and search.is_venue(resto))
        self.assertFalse(search.is_venue(reg))
        self.assertFalse(search.is_venue({"url": "https://acme.io/menu", "title": "Acme", "snippet": "", "text": ""}, "acme.io"))

    def test_address_page_must_name_company(self):
        def ev(url, title, text):
            return search.Evidence([{"url": url, "title": title, "snippet": "", "text": text}])
        addr = "הרצל 12, חיפה"
        self.assertTrue(search.grounded_address(ev("https://r.co/1", "Acme Ltd", addr), "הרצל", "12", "Acme"))
        self.assertTrue(search.grounded_address(ev("https://r.co/acme-ltd/", "company", addr), "הרצל", "12", "Acme"))
        self.assertTrue(search.grounded_address(ev("https://r.co/1", "list", "Acme " + addr), "הרצל", "12", "Acme"))
        self.assertFalse(search.grounded_address(ev("https://r.co/1", "Colmobil", addr), "הרצל", "12", "HydRoad"))
        self.assertFalse(search.grounded_address(ev("https://r.co/1", "list", "Acme " + "x " * 600 + addr), "הרצל", "12", "Acme"))
        self.assertTrue(search.grounded_address(ev("https://acme.io/c", "contact", addr), "הרצל", "12", "Acme", "acme.io"))

    def test_directory_is_not_a_website(self):
        self.assertTrue(web.is_directory("https://startupim.com/company/x"))
        self.assertTrue(web.is_directory("https://www.checkid.co.il/company/x"))
        self.assertFalse(web.is_directory("https://acme.io"))

    def test_parse_json(self):
        self.assertEqual(_parse_json('Here you go:\n```json\n{"found": false}\n```'), {"found": False})
        self.assertIsNone(_parse_json("no json"))

    def test_israel_bbox(self):
        self.assertTrue(geo.in_israel(32.08, 34.78))
        self.assertFalse(geo.in_israel(48.8, 2.3))

    def test_cap_is_200_and_seeded(self):
        con = make_db()
        a = draw_cases(con, None, 1000, seed=1)
        self.assertEqual(len(a), MAX_CASES)
        self.assertEqual(a, draw_cases(con, None, 1000, seed=1))

    def test_store_ok_and_problematic(self):
        con = make_db()
        cid = store.city_id_for(con, "חיפה")
        with con:
            store.set_location_ok(con, 1, cid, "חיפה", "הרצל", "5", 32.8, 35.0)
            store.add_problematic(con, 2, 2, "city_only", "x", [{"method": "code"}])
        r = con.execute("SELECT is_address_ok, address_issue, address_text FROM dim_company_location WHERE location_id = 1").fetchone()
        self.assertEqual((r[0], r[1], r[2]), (1, None, "הרצל 5, חיפה"))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM fact_problematic_location").fetchone()[0], 1)

    def test_failed_case_goes_to_problematic_and_unresolved(self):
        class Failing(BaseAgent):
            name = "city_only"
            def load(self, con, i): return store.load_location(con, i)
            def missing(self, row): return ["street_address"]
            def try_code(self, ctx, row): return Result("fail", "nope")
            def try_llm(self, ctx, row): return Result("fail", "still nope")

        con = make_db()
        run = con.execute("INSERT INTO fact_etl_run (run_type, started_at, run_status) VALUES ('t', 'x', 'running')").lastrowid
        res = Failing().run_case(Ctx(con, run, object(), {}), 1)
        self.assertEqual(res.status, "fail")
        self.assertEqual(con.execute("SELECT COUNT(*) FROM fact_problematic_location").fetchone()[0], 1)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM fact_unresolved_item").fetchone()[0], 1)
        self.assertEqual(con.execute("SELECT is_address_ok FROM dim_company_location WHERE location_id = 1").fetchone()[0], 0)
        self.assertIn(1, store.recently_attempted(con, "city_only", "location"))

    def test_search_outage_is_skip_not_problematic(self):
        class NoSearch(BaseAgent):
            name = "city_only"
            def load(self, con, i): return store.load_location(con, i)
            def missing(self, row): return ["street_address"]
            def try_code(self, ctx, row): return Result("fail", "nope")
            def try_llm(self, ctx, row): return Result("skip", "web search returned nothing")

        con = make_db()
        run = con.execute("INSERT INTO fact_etl_run (run_type, started_at, run_status) VALUES ('t', 'x', 'running')").lastrowid
        res = NoSearch().run_case(Ctx(con, run, object(), {}), 1)
        self.assertEqual(res.status, "skip")
        self.assertEqual(con.execute("SELECT COUNT(*) FROM fact_problematic_location").fetchone()[0], 0)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM fact_unresolved_item").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
