import io
import unittest

import cv

JOB = """Backend Engineer
Come join our team. We are a fast growing company with many happy customers around the world.
Minimum Qualifications
4+ years of backend engineering in Java, C# or Golang.
Experience with cloud platforms (e.g., AWS, GCP, Azure).
Preferred Qualifications
Experience with microservices, databases and message queue technologies.
Experience with continuous integration and deployment (CI/CD).
Familiarity with Docker and Kubernetes.
Responsibilities
Developing and maintaining large-scale distributed backend components, including code review and testing.
We're looking for people who ship. Docker and Kubernetes are used every day. You'll work with Golang services.
By submitting your application you accept our privacy policy and wiz-like boilerplate.
"""

# What pypdf produces for a letter-spaced, hard-wrapped, bullet-style CV.
PDF_CV = """R O N I  R O I T B O R D
D A T A  E N G I N E E R
www.linkedin.com/in/roni/    me@example.com    0541234567
Software and Data Engineer with 8 years of experience building scalable
data systems and maintaining high-volume environments using mainly Python.
E X P E R I E N C E
Acme – Data Engineer (11/2025-Now)
• Delivered enterprise projects for organizations including TAU, Mifal
HaPais, Ministry of Education and additional large-scale customers.
• Built Kafka pipelines moving data between internal services.
Globex – DevOps Engineer (8/2022-9/2025)
• Wrote Python tools to find bottlenecks in large Linux clusters.
• Maintained Jenkins pipelines and Docker images on AWS.
Initech – Developer (2/2018-3/2022)
• Managed the data warehouse for all customers.
T E C H N I C A L  S K I L L S
• Languages: Java, Bash, C#, Python.
• DevOps: Git, Linux, Docker, AWS, Prometheus.
E D U C A T I O N
BSc Computer Science – Technion
• Minor in Machine Learning
"""


class CleanTextTests(unittest.TestCase):
    def test_letter_spaced_headings_become_words(self):
        out = cv.clean_text("T E C H N I C A L  S K I L L S\nR O N I  R O I T B O R D\nA B")
        self.assertEqual(out.split("\n"), ["TECHNICAL SKILLS", "RONI ROITBORD", "A B"])

    def test_pdf_cv_is_split_into_sections_and_roles(self):
        secs = {s["kind"]: s for s in cv.parse_cv(PDF_CV)}
        self.assertEqual(list(secs), ["header", "summary", "experience", "skills", "education"])
        self.assertEqual([len(e) for e in secs["experience"]["entries"]], [3, 3, 2])  # the wrapped bullet is one line
        self.assertIn("Mifal HaPais", "\n".join(secs["experience"]["entries"][0]))
        self.assertEqual(secs["summary"]["title"], "")

    def test_wrapped_bullet_is_joined(self):
        raw = ["• Delivered projects for Mifal", "HaPais and others.", "• Next bullet."]
        self.assertEqual(cv.unwrap(raw), ["• Delivered projects for Mifal HaPais and others.", "• Next bullet."])

    def test_date_range_needs_a_range(self):
        self.assertTrue(cv.DATE_RANGE.search("Acme – Engineer (11/2025-Now)"))
        self.assertTrue(cv.DATE_RANGE.search("2019 - 2022"))
        self.assertFalse(cv.DATE_RANGE.search("windsurfing team in 2024 won medals"))


class KeywordTests(unittest.TestCase):
    def setUp(self):
        self.kw = cv.job_keywords(JOB, "Backend Engineer | Wiz Careers")

    def test_no_company_contraction_or_boilerplate_noise(self):
        for junk in ("wiz", "re", "ll", "careers", "privacy", "boilerplate", "e.g"):
            self.assertNotIn(junk, self.kw)
        for good in ("backend", "golang", "docker", "kubernetes", "ci/cd"):
            self.assertIn(good, self.kw)

    def test_synonyms_cover_related_tools(self):
        self.assertTrue(cv.term_regex("ci/cd").search("Maintained Jenkins pipelines"))
        self.assertTrue(cv.term_regex("message queue").search("Built Kafka pipelines"))
        self.assertFalse(cv.term_regex("kubernetes").search("Docker images"))


class TailorTests(unittest.TestCase):
    def test_relevant_bullets_move_up_within_their_role_only(self):
        r = cv.tailor(PDF_CV, JOB, "Backend Engineer | Wiz Careers")
        exp = next(s for s in r["sections"] if s["kind"] == "experience")
        self.assertEqual([b[0]["t"].split(" –")[0] for b in exp["blocks"]], ["Acme", "Globex", "Initech"])  # role order kept
        globex = [x["t"] for x in exp["blocks"][1]]
        self.assertEqual(globex[0], "Globex – DevOps Engineer (8/2022-9/2025)")
        self.assertIn("Jenkins", globex[1])  # the CI/CD bullet now leads
        self.assertTrue(all(len(b) == n for b, n in zip(exp["blocks"], (3, 3, 2))))  # nothing lost or moved across roles

    def test_skills_keep_trailing_period_and_move_relevant_first(self):
        r = cv.tailor(PDF_CV, JOB, "Backend Engineer | Wiz Careers")
        skills = [x["t"] for x in next(s for s in r["sections"] if s["kind"] == "skills")["blocks"][0]]
        self.assertTrue(skills[0].startswith("• DevOps:"))
        self.assertTrue(all(l.endswith(".") for l in skills))

    def test_text_output_has_single_bullets(self):
        txt = cv.to_text(cv.tailor(PDF_CV, JOB)["sections"])
        self.assertNotIn("• •", txt)
        self.assertNotIn("\n \n", txt)


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.r = cv.tailor(PDF_CV, JOB, "Backend Engineer | Wiz Careers")

    def test_evidence_names_the_tool_that_satisfies_a_requirement(self):
        self.assertIn("Jenkins", self.r["evidence"]["ci/cd"])
        self.assertIn("Kafka", self.r["evidence"]["message queue"])
        self.assertIn("ci/cd", self.r["matched"])
        self.assertIn("kubernetes", self.r["missing"])

    def test_lines_carry_their_matches_and_the_strongest_are_listed(self):
        top = self.r["strongest"][0]
        self.assertTrue(top["m"] and top["terms"])
        self.assertEqual({h["s"] for h in top["m"]} & {"Jenkins", "Docker", "AWS"}, {h["s"] for h in top["m"]} & {"Jenkins", "Docker", "AWS"})
        jenkins = next(x for s in self.r["sections"] for b in s["blocks"] for x in b if "Jenkins pipelines" in x["t"])
        self.assertEqual({h["t"] for h in jenkins["m"]} >= {"ci/cd", "docker"}, True)
        self.assertEqual(self.r["score"], cv.coverage(self.r["weights"], self.r["sections"])["score"])


class RewriteGuardTests(unittest.TestCase):
    words = cv._words("Developed ETL pipelines using SSIS, C# and Python")

    def test_dropping_a_tool_name_is_rejected(self):
        ok, _ = cv.accept_rewrite("Developed ETL pipelines using SSIS, C# and Python",
                                  "Developed ETL pipelines using C# and Python", self.words, ["pipeline"])
        self.assertFalse(ok)

    def test_adding_the_job_term_next_to_the_tool_is_accepted(self):
        ok, fresh = cv.accept_rewrite("Built Kafka pipelines between services",
                                      "Built Kafka (message queue) pipelines between services", cv._words("Kafka"), ["message queue"])
        self.assertTrue(ok)

    def test_swapping_an_acronym_is_rejected(self):
        ok, _ = cv.accept_rewrite("Built pipelines for enterprise-scale RT analytical workloads.",
                                  "Built pipelines for enterprise-scale backend analytical workloads.", set(), ["backend"])
        self.assertFalse(ok)

    def test_changing_the_candidates_title_is_rejected(self):
        ok, _ = cv.accept_rewrite("AI-oriented Software and Data Engineer with 8 years of experience in Python.",
                                  "Backend Engineer with 8 years of experience in Python.", set(), ["backend"])
        self.assertFalse(ok)

    def test_cosmetic_edit_is_rejected(self):
        ok, _ = cv.accept_rewrite("Delivered ETLs for customers including TAU and FOX.",
                                  "Delivered ETLs for customers, including TAU and FOX.", set(), ["backend", "docker"])
        self.assertFalse(ok)

    def test_invented_number_and_language_switch_rejected(self):
        self.assertFalse(cv.accept_rewrite("Led a team", "Led a team of 12", set(), ["team"])[0])
        self.assertFalse(cv.accept_rewrite("ניהלתי צוות פיתוח", "Led a dev team", set(), ["team"])[0])

    def test_hebrew_rewrite_in_hebrew_is_accepted(self):
        self.assertTrue(cv.accept_rewrite("ניהלתי צוות פיתוח", "ניהלתי צוות פיתוח backend", set(), ["backend"])[0])


class RewordTests(unittest.TestCase):
    def setUp(self):
        self.r = cv.tailor(PDF_CV, JOB, "Backend Engineer | Wiz Careers")

    def _ask_for(self, edits):
        """A fake model: replaces the first line containing the key with the given text."""
        def ask(payload):
            lines = []
            for key, text in edits.items():
                for l in payload["cv_lines"]:
                    if key in l["text"]:
                        lines.append({"id": l["id"], "text": text})
            return {"lines": lines, "summary": "I changed everything, trust me."}
        return ask

    def test_good_edit_is_applied_and_unsafe_ones_are_dropped_with_an_honest_note(self):
        ask = self._ask_for({
            "Built Kafka pipelines": "Built Kafka (message queue) pipelines moving data between internal services.",
            "Python tools": "Wrote Python tools to find bottlenecks in large Linux clusters at Google.",  # ok words but adds nothing job-related
            "Jenkins pipelines": "Maintained pipelines and Docker images on AWS.",  # drops Jenkins
        })
        out, note, n = cv.reword(self.r["sections"], JOB, "Backend Engineer | Wiz Careers", self.r["keywords"], ask=ask)
        texts = [x["t"] for s in out for b in s["blocks"] for x in b]
        self.assertEqual(n, 1)
        self.assertTrue(any("Kafka (message queue)" in t for t in texts))
        self.assertTrue(any("Jenkins pipelines" in t for t in texts))  # unsafe rewrite refused
        self.assertIn("2 of Claude's 3", note)
        self.assertNotIn("trust me", note)  # the model's own claims are never shown

    def test_only_summary_experience_and_project_lines_are_sent(self):
        sent = []
        cv.reword(self.r["sections"], JOB, "t", self.r["keywords"], ask=lambda p: sent.append(p) or {"lines": [], "summary": ""})
        text = "\n".join(l["text"] for p in sent for l in p["cv_lines"])
        self.assertNotIn("me@example.com", text)       # contact details
        self.assertNotIn("Technion", text)             # education
        self.assertNotIn("Languages: Java", text)      # skills
        self.assertIn("Kafka pipelines", text)


class AskClaudeTests(unittest.TestCase):
    def _reply(self, **kw):
        from claude_cli import Reply
        return Reply(**{"text": "", "data": None, "tokens": 0, "cost": 0, **kw})

    def test_structured_answer_is_used_and_schema_is_requested(self):
        from unittest import mock
        reply = self._reply(data={"lines": [{"id": 0, "text": "y"}], "summary": ""})
        with mock.patch.object(cv.claude_cli, "ask", return_value=reply) as ask:
            self.assertEqual(cv._ask_claude({"cv_lines": []})["lines"][0]["text"], "y")
        self.assertIs(ask.call_args.kwargs["schema"], cv.REWORD_SCHEMA)
        self.assertEqual(ask.call_args.args[0], cv.REWORD_SYSTEM)

    def test_falls_back_to_text_and_tolerates_garbage(self):
        from unittest import mock
        with mock.patch.object(cv.claude_cli, "ask", return_value=self._reply(text='{"lines": [], "summary": "s"}')):
            self.assertEqual(cv._ask_claude({})["summary"], "s")
        with mock.patch.object(cv.claude_cli, "ask", return_value=self._reply(text="no json here")):
            self.assertEqual(cv._ask_claude({}), {"lines": [], "summary": ""})

    def test_claude_problems_become_a_message_for_the_page(self):
        from unittest import mock
        with mock.patch.object(cv.claude_cli, "ask", side_effect=cv.claude_cli.ClaudeUnavailable("not signed in")):
            with self.assertRaisesRegex(cv.AIUnavailable, "not signed in"):
                cv._ask_claude({})


class DocxTests(unittest.TestCase):
    def test_docx_list_paragraphs_keep_their_bullets(self):
        import docx
        d = docx.Document()
        d.add_paragraph("EXPERIENCE")
        d.add_paragraph("Acme – Engineer (2020-2022)")
        d.add_paragraph("Built things", style="List Bullet")
        buf = io.BytesIO()
        d.save(buf)
        text = cv.extract_text("cv.docx", buf.getvalue())
        self.assertIn("• Built things", text)


if __name__ == "__main__":
    unittest.main()
