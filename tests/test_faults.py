"""Fault injection: every outside source fails in many ways, and JobRadar must degrade instead of crashing or learning
something false. Nothing here touches the network, the database or the real `claude` command.

The sources: Nominatim (build_data.geocode/resolve), pages we fetch (agents.web.fetch, cv.fetch_job), the web search
(agents.search), and the local `claude` CLI (claude_cli.ask). A NEW outside source gets added to this file too.
Never inject faults into the live service.
"""
import json
import subprocess
import unittest
from unittest import mock

import requests

import build_data
import claude_cli
import cv
from agents import search, web


class Resp:
    """A stand-in for requests.Response that can be broken in the ways real servers break."""

    def __init__(self, status=200, text="", content_type="text/html", data=None, json_broken=False):
        self.status_code, self.text, self.data, self.json_broken = status, text, data, json_broken
        self.headers = {"content-type": content_type}
        self.is_redirect = False
        self.ok = status < 400

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error", response=self)

    def json(self):
        if self.json_broken:
            raise requests.exceptions.JSONDecodeError("Expecting value", self.text, 0)
        return self.data

    def close(self):
        pass


def _raise(exc):
    def f(*a, **k):
        raise exc
    return f


# name -> what requests.get does. Twelve ways a web server lets us down.
HTTP_FAULTS = {
    "timeout": _raise(requests.Timeout("slow")),
    "connection_refused": _raise(requests.ConnectionError("refused")),
    "dns_failure": _raise(requests.ConnectionError("Name or service not known")),
    "http_403": lambda *a, **k: Resp(403, "Forbidden"),
    "http_429": lambda *a, **k: Resp(429, "Too many requests"),
    "http_500": lambda *a, **k: Resp(500, "oops"),
    "empty_200": lambda *a, **k: Resp(200, "", data=None, json_broken=True),
    "html_instead_of_json": lambda *a, **k: Resp(200, "<html><body>blocked</body></html>", json_broken=True),
    "truncated_json": lambda *a, **k: Resp(200, '[{"lat": "32.0", "lo', json_broken=True),
    "wrong_shape_object": lambda *a, **k: Resp(200, '{"error": "rate limited"}', data={"error": "rate limited"}),
    "wrong_shape_items": lambda *a, **k: Resp(200, "[{}]", data=[{"unexpected": 1}]),
    "binary_content": lambda *a, **k: Resp(200, "%PDF-1.4 \x00\x01", content_type="application/pdf", json_broken=True),
}


class NominatimFaults(unittest.TestCase):
    """The geocoder must never crash a build or an agent run, and a bad answer must never be remembered."""

    def test_every_fault_gives_none_and_leaves_the_cache_alone(self):
        for name, fault in HTTP_FAULTS.items():
            with self.subTest(fault=name), mock.patch.object(build_data.requests, "get", fault), mock.patch.object(build_data.time, "sleep"):
                cache = {}
                self.assertIsNone(build_data.resolve(cache, "הרצל 1, חיפה"))
                self.assertEqual(cache, {}, "a failed lookup must not be cached (not even as a 'miss')")

    def test_a_real_answer_is_still_cached(self):
        ok = lambda *a, **k: Resp(200, "[]", data=[{"lat": "32.08", "lon": "34.78"}])  # noqa: E731
        with mock.patch.object(build_data.requests, "get", ok), mock.patch.object(build_data.time, "sleep"):
            cache = {}
            self.assertEqual(build_data.resolve(cache, "x"), (32.08, 34.78))
            self.assertEqual(cache["x"], {"lat": 32.08, "lon": 34.78})

    def test_an_honest_empty_answer_is_a_cached_miss(self):
        with mock.patch.object(build_data.requests, "get", lambda *a, **k: Resp(200, "[]", data=[])), mock.patch.object(build_data.time, "sleep"):
            cache = {}
            self.assertIsNone(build_data.resolve(cache, "nowhere"))
            self.assertIn("miss_at", cache["nowhere"])


class PageFetchFaults(unittest.TestCase):
    def test_web_fetch_returns_none_on_every_fault(self):
        for name, fault in HTTP_FAULTS.items():
            if name in ("wrong_shape_object", "wrong_shape_items", "truncated_json", "html_instead_of_json", "empty_200"):
                continue  # those are JSON faults; a 200 page with any body is a page
            with self.subTest(fault=name), mock.patch.object(web.requests, "get", fault):
                self.assertIsNone(web.fetch("https://acme.io"))

    def test_url_alive_is_false_on_every_failing_fault(self):
        for name in ("timeout", "connection_refused", "dns_failure", "http_403", "http_429", "http_500"):
            with self.subTest(fault=name), mock.patch.object(web.requests, "get", HTTP_FAULTS[name]):
                self.assertFalse(web.url_alive("https://acme.io"))


class SearchFaults(unittest.TestCase):
    SEARCH_ERRORS = [RuntimeError("rate limited"), ConnectionError("offline"), TimeoutError("slow"), ValueError("bad"),
                     KeyError("results"), Exception("DDGSException: no results")]

    def _ddgs(self, behaviour):
        class FakeDDGS:
            def text(self, q, max_results=5):
                if isinstance(behaviour, Exception):
                    raise behaviour
                return behaviour
        return FakeDDGS

    def test_search_failures_give_no_results_not_a_crash(self):
        for err in self.SEARCH_ERRORS:
            with self.subTest(error=type(err).__name__), mock.patch("ddgs.DDGS", self._ddgs(err)), mock.patch.object(search.time, "sleep"):
                self.assertEqual(search._search("acme", 3), [])

    def test_odd_search_answers_give_no_results(self):
        for odd in (None, []):
            with self.subTest(answer=odd), mock.patch("ddgs.DDGS", self._ddgs(odd)), mock.patch.object(search.time, "sleep"):
                self.assertEqual(search._search("acme", 3), [])

    def test_gather_survives_results_whose_pages_all_fail(self):
        hits = [{"href": "https://acme.io/contact", "title": "Acme", "body": "Acme Ltd, Herzl 1, Haifa"}, {"title": "no url"}]
        for name, fault in HTTP_FAULTS.items():
            with self.subTest(fault=name), mock.patch.object(search, "_search", return_value=hits), mock.patch.object(web.requests, "get", fault):
                ev = search.gather(["acme"], own_host=None)
                self.assertEqual(len(ev.sources), 1)  # the snippet is still evidence, the page text just stays empty
                self.assertEqual(ev.sources[0]["url"], "https://acme.io/contact")

    def test_gather_with_no_results_has_no_sources(self):
        with mock.patch.object(search, "_search", return_value=[]):
            self.assertEqual(search.gather(["acme"]).sources, [])


JOB_URL = "https://jobs.example.com/backend-engineer"


class JobPageFaults(unittest.TestCase):
    """The job link is typed by a person. Whatever it returns, the page must answer with a readable message, not a 500."""

    @classmethod
    def setUpClass(cls):
        import app as A
        cls.client = A.app.test_client()

    def _post(self, fault):
        with mock.patch.object(cv.requests, "get", fault), mock.patch.object(cv, "_public_host", return_value=True):
            return self.client.post("/api/cv/tailor", data={"cv": (_cv_file(), "cv.txt"), "job_url": JOB_URL}, content_type="multipart/form-data")

    def test_every_fault_is_a_clear_error_and_never_a_crash(self):
        for name, fault in HTTP_FAULTS.items():
            with self.subTest(fault=name):
                r = self._post(fault)
                self.assertIn(r.status_code, (422, 502), name)
                body = r.get_json()
                self.assertTrue(body and body.get("error"), name)

    def test_a_job_page_that_loops_forever_is_refused(self):
        def loop(url, **k):
            x = Resp(302)
            x.is_redirect = True
            x.headers["location"] = url + "x"
            return x
        r = self._post(loop)
        self.assertEqual(r.status_code, 422)
        self.assertIn("redirects", r.get_json()["error"])

    def test_a_private_address_is_never_fetched(self):
        with mock.patch.object(cv.requests, "get") as get, mock.patch.object(cv, "_public_host", return_value=False):
            r = self.client.post("/api/cv/tailor", data={"cv": (_cv_file(), "cv.txt"), "job_url": "http://192.168.1.1/admin"}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 422)
        get.assert_not_called()

    def test_a_huge_page_is_cut_not_choked_on(self):
        page = "<html><title>Backend Engineer</title><body>" + "We need Python, Docker and AWS experience. " * 200_000 + "</body></html>"
        r = self._post(lambda *a, **k: Resp(200, page))
        self.assertEqual(r.status_code, 200)


def _cv_file():
    import io
    return io.BytesIO("Jane Doe\nSKILLS\nPython, Docker, AWS\nEXPERIENCE\nAcme - Engineer (2020-2023)\n- Built Python services on AWS.\n".encode())


# --------------------------------------------------------------------------------------------- the claude CLI

GOOD_ANSWER = {"is_error": False, "result": "{}", "structured_output": {"lines": [], "summary": ""}, "usage": {"input_tokens": 1, "output_tokens": 1}}


def _run_returning(stdout="", code=0, stderr=""):
    return lambda cmd, **k: subprocess.CompletedProcess(cmd, code, stdout=stdout, stderr=stderr)


CLI_FAULTS = {
    "timeout": _raise(subprocess.TimeoutExpired("claude", 1)),
    "cannot_start": _raise(OSError("access denied")),
    "binary_vanished": _raise(FileNotFoundError("claude")),
    "exit_code_1_no_output": _run_returning("", 1, "boom"),
    "empty_output": _run_returning(""),
    "not_json": _run_returning("Welcome to Claude Code!"),
    "json_list_not_object": _run_returning("[1, 2, 3]"),
    "is_error_not_logged_in": _run_returning(json.dumps({"is_error": True, "result": "Not logged in"}), 1),
    "is_error_usage_limit": _run_returning(json.dumps({"is_error": True, "result": "Claude usage limit reached"})),
    "usage_wrong_type": _run_returning(json.dumps({**GOOD_ANSWER, "usage": "lots"})),
    "tokens_not_numbers": _run_returning(json.dumps({**GOOD_ANSWER, "usage": {"input_tokens": "many"}, "total_cost_usd": "free"})),
    "tokens_infinite": _run_returning('{"is_error": false, "result": "{}", "usage": {"input_tokens": Infinity}, "total_cost_usd": -Infinity}'),
    "structured_output_wrong_type": _run_returning(json.dumps({**GOOD_ANSWER, "structured_output": "text"})),
}
# Faults that are a "problem with Claude" (raise ClaudeUnavailable) versus answers we can still use (a Reply).
CLI_USABLE = {"usage_wrong_type", "tokens_not_numbers", "tokens_infinite", "structured_output_wrong_type"}


class ClaudeCliFaults(unittest.TestCase):
    def _ask(self, fault):
        with mock.patch.object(claude_cli.shutil, "which", return_value="claude"), mock.patch.object(claude_cli.subprocess, "run", fault), \
                mock.patch.object(claude_cli, "load_env"):
            return claude_cli.ask("system", "user")

    def test_every_fault_is_a_clear_unavailable_or_a_usable_reply(self):
        for name, fault in CLI_FAULTS.items():
            with self.subTest(fault=name):
                if name in CLI_USABLE:
                    reply = self._ask(fault)
                    self.assertIsInstance(reply.tokens, int)
                    self.assertIsInstance(reply.cost, float)
                    self.assertTrue(reply.tokens >= 0 and 0 <= reply.cost < float("inf"), "bookkeeping numbers stay finite and non-negative")
                else:
                    with self.assertRaises(claude_cli.ClaudeUnavailable) as cm:
                        self._ask(fault)
                    self.assertTrue(str(cm.exception))

    def test_only_a_slow_answer_is_a_timeout(self):
        for name, fault in CLI_FAULTS.items():
            if name in CLI_USABLE:
                continue
            with self.subTest(fault=name), self.assertRaises(claude_cli.ClaudeUnavailable) as cm:
                self._ask(fault)
            self.assertEqual(isinstance(cm.exception, claude_cli.ClaudeTimeout), name == "timeout")

    def test_the_cv_page_keeps_the_rearranged_cv_when_claude_fails(self):
        import app as A
        client = A.app.test_client()
        job = "Backend Engineer. " + "We use Python, Docker and AWS every day. " * 20
        for name, fault in CLI_FAULTS.items():
            with self.subTest(fault=name), mock.patch.object(claude_cli.shutil, "which", return_value="claude"), \
                    mock.patch.object(claude_cli.subprocess, "run", fault), mock.patch.object(claude_cli, "load_env"):
                r = client.post("/api/cv/tailor", data={"cv": (_cv_file(), "cv.txt"), "job_text": job, "mode": "reword"}, content_type="multipart/form-data")
                self.assertEqual(r.status_code, 200)
                body = r.get_json()
                self.assertTrue(body["sections"], "the plain rearranged CV is still delivered")
                if name not in CLI_USABLE:
                    self.assertTrue(body.get("ai_error"), "and the page says why the AI step did not run")


if __name__ == "__main__":
    unittest.main()
