
import json
import os
import re
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import requests
from bs4 import BeautifulSoup

from agent.ats_scoring import Requirement, evaluate_eligibility, evidence_for, rubric, score, semantic_review
from agent.cloud_digest import build_message, prepare
from agent.delivery import deliver_pending, resolve_delivery
from agent.discovery import Posting, canonical, employer_feeds, ingest, inspect
from agent.settings import Settings
from agent.service import Service
from agent.web import handler_for

DESCRIPTION = """
What you'll do
Develop distributed systems and Kubernetes workloads

Required Qualifications
Currently enrolled as a student
Experience with WebRTC
Experience building real-time audio systems

Preferred Qualifications
Production Kubernetes experience
"""


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)
        self.settings = Settings(self.path, "127.0.0.1", 8765, "http://localhost:8765", "", "",
                                 "manual", "19:15", "Asia/Kolkata")
        self.generated = []

        def render(private, job):
            self.generated.append(job["id"])
            draft = private / "drafts" / job["id"]
            draft.mkdir(parents=True)
            for filename in ("resume.pdf", "resume.tex", "ats-report.md"):
                (draft / filename).write_text("test content", encoding="utf-8")
            return {"pdf": {"status": "pass"}}

        self.service = Service(self.settings, generate_resume=render,
                               check_posting=lambda post: self.opening(source_id=post.source_id))
        self.store = self.service.store

    def opening(self, source_id="public:123", query="", req="voice-2026"):
        return Posting(source_id, "https://example.com/jobs/voice" + query, "Voice AI Intern",
                       "Sample Employer", "India", DESCRIPTION, req, "open")

    def test_dedupe_cross_source_and_at_most_one_digest_for_concurrent_runs(self):
        self.assertIsNone(ingest(self.store, []))
        with ThreadPoolExecutor() as pool:
            digests = list(pool.map(lambda post: ingest(self.store, [post]),
                                    [self.opening(), self.opening("other:42", "?utm_source=job-board")]))
        self.assertEqual(sum(bool(digest) for digest in digests), 1)
        self.assertEqual(len(self.store.list_openings()), 1)
        self.store.decide(self.store.list_openings()[0]["id"], "skip")
        self.assertIsNone(ingest(self.store, [self.opening("third:22")]))
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM delivery").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM resume_jobs").fetchone()[0], 0)

    def test_legacy_alias_is_carried_to_original_url(self):
        legacy = self.path / "history.json"
        legacy.write_text(json.dumps(["board:previously-seen"]), encoding="utf-8")
        with self.store.connect(write=True) as db:
            db.execute("DELETE FROM metadata WHERE key='legacy_import'")
        self.store.import_legacy(legacy)
        self.assertIsNone(ingest(self.store, [self.opening("board:previously-seen")]))
        self.assertIsNone(ingest(self.store, [self.opening("employer:duplicate")]))
        self.assertEqual(self.store.list_openings(), [])

    def test_links_require_user_confirmation_and_only_pursued_role_is_rendered(self):
        ingest(self.store, [self.opening()])
        opening = self.store.list_openings()[0]
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self.service))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        path = "/choose/" + opening["token"]
        parsed = BeautifulSoup(requests.get(base + path + "?choice=pursue", timeout=3).text, "html.parser")
        self.assertEqual(self.store.opening(opening_id=opening["id"])["decision"], "undecided")
        self.assertEqual(requests.post(base + path, data={"choice": "pursue"}, timeout=3).status_code, 403)
        form = {field["name"]: field["value"] for field in parsed.select("input")}
        for _ in range(2):
            self.assertEqual(requests.post(base + path, data=form, allow_redirects=False, timeout=3).status_code, 303)
        self.assertTrue(self.service.work_one())
        self.assertFalse(self.service.work_one())
        self.assertEqual(self.generated, [opening["id"]])
        self.assertEqual(requests.get(base + f"/draft/{opening['id']}/resume.pdf", timeout=3).status_code, 200)
        with patch.dict(os.environ, {"AGENT_PREVIEW_ONLY": "1"}):
            deliver_pending(self.store, self.settings)
        previews = list(self.path.joinpath("outbox").glob("*.eml"))
        self.assertEqual(len(previews), 2)
        mails = [BytesParser(policy=policy.default).parsebytes(path.read_bytes()) for path in previews]
        attachments = [part.get_filename() for mail in mails for part in mail.iter_attachments()]
        self.assertEqual(attachments, ["resume.pdf", "resume.tex", "ats-report.md"])
        self.assertTrue(any("?choice=pursue" in mail.get_body(preferencelist=("plain",)).get_content()
                            for mail in mails))

    def test_cloud_digest_persists_reservations_without_email_content(self):
        history = self.path / "history.json"
        payload = self.path / "private" / "digest.json"
        history.write_text('["board:legacy"]', encoding="utf-8")
        prepare([self.opening(), self.opening("second:alias", "?utm_source=news")], history, payload)
        self.assertTrue(payload.is_file())
        with patch.dict(os.environ, {"SMTP_USER": "sender@example.com", "EMAIL_TO": "user@example.com", "AGENT_EMAIL_DASHBOARD_URL": ""}):
            message = build_message(json.loads(payload.read_text(encoding="utf-8")))
        body = message.get_body(preferencelist=("plain",)).get_content()
        self.assertNotIn("localhost", body)
        self.assertNotIn("choice=pursue", body)
        with patch.dict(os.environ, {"SMTP_USER": "sender@example.com", "EMAIL_TO": "user@example.com", "AGENT_EMAIL_DASHBOARD_URL": "https://internships.example.com"}):
            hosted = build_message(json.loads(payload.read_text(encoding="utf-8")))
        self.assertIn("https://internships.example.com/import?", hosted.get_body(preferencelist=("plain",)).get_content())
        self.assertIn("choice=pursue", hosted.get_body(preferencelist=("plain",)).get_content())
        identities = history.read_text(encoding="utf-8")
        self.assertIn("public:123", identities)
        self.assertNotIn("user@example.com", identities)
        self.assertNotIn("Voice AI Intern", identities)
        prepare([self.opening("third:alias")], history, payload)
        self.assertFalse(payload.exists())

    def test_uncertain_smtp_is_not_retried_automatically(self):
        digest = ingest(self.store, [self.opening()])
        attempts = []

        def send(message):
            attempts.append(message["Message-ID"])
            if len(attempts) == 1:
                raise TimeoutError

        with patch.dict(os.environ, {"SMTP_USER": "agent@example.com", "SMTP_PASS": "test",
                                     "EMAIL_TO": "user@example.com", "AGENT_PREVIEW_ONLY": "0"}):
            deliver_pending(self.store, self.settings, send)
            deliver_pending(self.store, self.settings, send)
            self.assertEqual(len(attempts), 1)
            resolve_delivery(self.store, digest, "pending")
            deliver_pending(self.store, self.settings, send)
        self.assertEqual(attempts[0], attempts[1])
        with self.store.connect() as db:
            result = db.execute("SELECT state FROM delivery WHERE id=?", (digest,)).fetchone()[0]
        self.assertEqual(result, "accepted")

    def test_ashby_uses_listed_jobs_and_checks_the_exact_opening(self):
        job_id = "93ff65d2-f0cd-4fd1-b76f-b2e350f2d6c8"
        role = {
            "id": job_id, "title": "AI Engineer Intern", "isListed": True, "location": "Remote",
            "secondaryLocations": [{"location": "Bengaluru"}], "descriptionPlain": "Develop Python software",
            "jobUrl": "https://jobs.ashbyhq.com/sample/" + job_id,
            "applyUrl": "https://jobs.ashbyhq.com/sample/" + job_id + "/application",
        }

        def serve(rows):
            def fetch(url, **kwargs):
                self.assertTrue(url.startswith("https://api.ashbyhq.com/posting-api/job-board/sample"))
                return url, 200, json.dumps({"jobs": rows})
            return fetch

        env = {"AGENT_USE_DEFAULT_EMPLOYERS": "0", "AGENT_LOCATIONS": "India",
               "AGENT_ROLE_KEYWORDS": "software", "AGENT_EMPLOYERS": json.dumps([
                   {"type": "ashby", "board": "sample", "company": "Employer", "india_only": True,
                    "technical_only": True}
               ])}
        with patch.dict(os.environ, env):
            matches = list(employer_feeds(serve([role, {**role, "isListed": False},
                {**role, "title": "Product Ops Intern"}, {**role, "secondaryLocations": []}])))
        self.assertEqual(len(matches), 1)
        self.assertIn("url:" + role["applyUrl"], matches[0].keys())
        link = Posting("selection", role["applyUrl"], role["title"], "Employer")
        self.assertEqual(inspect(link, serve([role])).status, "open")
        self.assertEqual(inspect(link, serve([])).status, "closed")
        self.assertEqual(inspect(link, serve([{**role, "isListed": False}])).status, "closed")

    def test_greenhouse_company_career_link_rechecks_the_exact_job(self):
        original = "https://www.rubrik.com/company/careers/departments/job.123?gh_jid=123"
        post = Posting("selection", original, "Software Engineer Intern", "Rubrik")
        job = {"id": 123, "absolute_url": original, "title": post.title,
               "location": {"name": "Bangalore"}, "content": "<p>Develop Python software</p>"}

        def fetch(url, **kwargs):
            self.assertEqual(url, "https://boards-api.greenhouse.io/v1/boards/rubrik/jobs/123")
            return url, 200, json.dumps(job)

        self.assertEqual(inspect(post, fetch).url, original)
        self.assertEqual(inspect(post, fetch).status, "open")
        job["application_deadline"] = "2001-01-01"
        self.assertEqual(inspect(post, fetch).status, "closed")

    def test_posting_inspection_blocks_expired_and_unknown_pages(self):
        def mock_page(html):
            return lambda url: (url, 200, html)
        self.assertEqual(inspect(self.opening(), mock_page("<main>Jobs at company</main>")).status, "unknown")
        expired = '<script type="application/ld+json">{"@type":"JobPosting","validThrough":"2001-04-22"}</script>'
        self.assertEqual(inspect(self.opening(), mock_page(expired)).status, "closed")
        opened = ('<script type="application/ld+json">{"@type":"JobPosting","directApply":true,'
                  '"description":"Basic Qualifications: Python"}</script>')
        self.assertEqual(inspect(self.opening(), mock_page(opened)).status, "open")
        self.assertEqual(canonical("https://example.com/job?team=voice&utm_campaign=abc"), "https://example.com/job?team=voice")


class ScoringTest(unittest.TestCase):
    def test_thresholds_and_scope(self):
        with patch.dict(os.environ, {"AGENT_MODEL": ""}):
            requirements, _ = rubric(DESCRIPTION)
        self.assertEqual([req.kind for req in requirements], ["eligibility", "required", "required", "preferred"])
        snippets = [("Implemented a WebRTC pipeline for streaming microphone audio in real time.", "project"),
                    ("Kubernetes Kubernetes Kubernetes", "skill")]
        report = score(requirements, snippets, {}, {"status": "pass"})
        self.assertEqual(report["eligibility"], "needs confirmation")
        self.assertEqual(report["coverage"]["required"]["score"], 100)
        self.assertEqual(report["coverage"]["preferred"]["score"], 0)
        self.assertIsNone(score(requirements, snippets, {}, {"status": "needs correction"})["coverage"]["required"]["score"])
        result = evaluate_eligibility("Graduating between June 2027 and June 2028", {"graduation": "2029-05"})
        self.assertEqual(result[0], "unmet")

    def test_no_automatic_credit_for_negative_or_keyword_only_or_an_unverified_alternative(self):
        req = Requirement("required", "Experience with Python and C++", "")
        self.assertEqual(evidence_for(req, [("Implemented Python scripts.", "project")])[0], "partial")
        self.assertEqual(evidence_for(req, [("Python C++ Python", "skill")])[0], "partial")
        self.assertEqual(evidence_for(req, [("Planned to use Python and C++.", "project")])[0], "missing")
        req = Requirement("required", "Experience with Python or C++", "")
        self.assertEqual(evidence_for(req, [("Implemented Python scripts.", "project")])[0], "demonstrated")

    def test_semantic_suggestions_require_exact_quotes(self):
        rows = [{"kind": "required", "status": "missing", "requirement": "troubleshoot services"}]
        evidence = [("Investigated failures in scheduled jobs.", "project")]
        fake = {"suggestions": [{"criterion_id": 0, "evidence_id": 0, "quote": "fabricated quote from a service", "reason": "test"}]}
        with patch.dict(os.environ, {"AGENT_MODEL": "mock"}), patch("agent.ats_scoring.model_json", return_value=fake):
            semantic_review(rows, evidence)
            self.assertNotIn("semantic_review", rows[0])
            fake["suggestions"][0]["quote"] = evidence[0][0]
            semantic_review(rows, evidence)
            self.assertEqual(rows[0]["semantic_review"]["quote"], evidence[0][0])
            self.assertEqual(rows[0]["status"], "missing")


if __name__ == "__main__":
    unittest.main()
