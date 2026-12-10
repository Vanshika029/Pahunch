import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend import main
from backend import scheme_source_monitor


class PahunchApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.database_url = main.DATABASE_URL
        main.DATABASE_URL = ""
        main.DB_PATH = Path(cls.temp_dir.name) / "test.db"
        main._scheme_cache.clear()
        main._request_counts.clear()
        main.initialize_database()
        cls.client_context = TestClient(main.app)
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)
        cls.temp_dir.cleanup()
        main.DATABASE_URL = cls.database_url

    def setUp(self):
        main._request_counts.clear()
        main._translate_cached.cache_clear()
        with main.connect_db() as db:
            db.execute("UPDATE users SET role = 'citizen' WHERE email = ?", ("demo@pahunch.in",))
            db.execute("UPDATE schemes SET status = 'published' WHERE is_sample_data = 1")
            db.execute("DELETE FROM scheme_source_checks")
            db.execute("DELETE FROM scheme_discovery_feeds")
            db.execute("DELETE FROM schemes WHERE catalog_source IN ('official_feed', 'web_scrape')")
        response = self.client.post(
            "/api/v1/auth/login",
            json={"email": "demo@pahunch.in", "password": "Pahunch123!"},
        )
        self.assertEqual(response.status_code, 200)
        self.headers = {"Authorization": f"Bearer {response.json()['access_token']}"}

    def register_user(self, email, password, full_name):
        return self.client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password, "full_name": full_name},
        )

    def test_dataset_import_adds_drafts_for_admin_review(self):
        with main.connect_db() as db:
            db.execute("UPDATE users SET role = 'admin' WHERE email = ?", ("demo@pahunch.in",))
        login = self.client.post(
            "/api/v1/auth/login",
            json={"email": "demo@pahunch.in", "password": "Pahunch123!"},
        )
        admin_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        schemes = [
            {
                "id": "dataset-test-one",
                "name": "Dataset Test Scheme One",
                "department": "Test Department",
                "category": "Education",
                "summary": "A test dataset scheme for admin review.",
                "benefit": "Education support",
                "documents": ["Student ID"],
                "source_url": "https://example.gov.in/test-one",
                "last_verified_at": "2026-11-25",
            },
            {
                "id": "dataset-test-two",
                "name": "Dataset Test Scheme Two",
                "department": "Test Department",
                "category": "Housing",
                "summary": "Another test dataset scheme for admin review.",
                "benefit": "Housing support",
                "documents": ["Address proof"],
                "source_url": "https://example.gov.in/test-two",
            },
        ]
        try:
            imported = self.client.post(
                "/api/v1/admin/schemes/import",
                headers=admin_headers,
                json={"items": schemes},
            )
            self.assertEqual(imported.status_code, 201)
            self.assertEqual(imported.json()["imported"], 2)
            self.assertTrue(all(item["status"] == "draft" for item in imported.json()["items"]))
            self.assertTrue(all(item["catalog_source"] == "dataset_import" for item in imported.json()["items"]))
            self.assertTrue(all(item["last_verified_at"] == "" for item in imported.json()["items"]))
            public = self.client.get("/api/v1/schemes?page_size=50", headers=admin_headers)
            self.assertTrue(
                {"dataset-test-one", "dataset-test-two"}.isdisjoint(
                    {item["id"] for item in public.json()["items"]}
                )
            )
            duplicate = self.client.post(
                "/api/v1/admin/schemes/import",
                headers=admin_headers,
                json={"items": schemes},
            )
            self.assertEqual(duplicate.status_code, 201)
            self.assertEqual(duplicate.json()["imported"], 0)
            self.assertEqual(duplicate.json()["skipped"], 2)
            partial_sync = self.client.post(
                "/api/v1/admin/schemes/import",
                headers=admin_headers,
                json={
                    "items": schemes + [{
                        **schemes[0],
                        "id": "dataset-test-three",
                        "name": "Dataset Test Scheme Three",
                    }]
                },
            )
            self.assertEqual(partial_sync.status_code, 201)
            self.assertEqual(partial_sync.json()["imported"], 1)
            self.assertEqual(partial_sync.json()["skipped"], 2)
            invalid = self.client.post(
                "/api/v1/admin/schemes/import",
                headers=admin_headers,
                json={"items": [{**schemes[0], "id": "dataset-invalid-url", "source_url": "http://example.gov.in"}]},
            )
            self.assertEqual(invalid.status_code, 422)
        finally:
            with main.connect_db() as db:
                db.execute(
                    "DELETE FROM schemes WHERE id IN (?, ?, ?)",
                    ("dataset-test-one", "dataset-test-two", "dataset-test-three"),
                )
                db.execute("UPDATE users SET role = 'citizen' WHERE email = ?", ("demo@pahunch.in",))
            main._scheme_cache.clear()

    def test_scheme_source_monitor_flags_changes_for_admin_review(self):
        blocked_host = scheme_source_monitor._fetch_source("https://example.com")
        self.assertIn("not approved", blocked_host.error)
        with patch.dict("os.environ", {"PAHUNCH_MYSCHEME_AUTHORIZED": ""}):
            with self.assertRaisesRegex(ValueError, "written authorization"):
                scheme_source_monitor._validate_source_url(
                    "https://www.myscheme.gov.in/schemes"
                )
        with patch(
            "backend.scheme_source_monitor.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("127.0.0.1", 443))],
        ):
            blocked_address = scheme_source_monitor._fetch_source("https://pmkisan.gov.in")
        self.assertIn("non-public", blocked_address.error)

        forbidden = self.client.post(
            "/api/v1/admin/schemes/check-sources",
            headers=self.headers,
        )
        self.assertEqual(forbidden.status_code, 403)

        with main.connect_db() as db:
            db.execute("UPDATE users SET role = 'admin' WHERE email = ?", ("demo@pahunch.in",))
        login = self.client.post(
            "/api/v1/auth/login",
            json={"email": "demo@pahunch.in", "password": "Pahunch123!"},
        )
        admin_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        def wait_for_scan(started):
            run_id = started.json()["id"]
            for _ in range(100):
                result = self.client.get(
                    f"/api/v1/admin/schemes/check-sources/{run_id}",
                    headers=admin_headers,
                )
                self.assertEqual(result.status_code, 200)
                if result.json()["status"] != "running":
                    return result.json()
                time.sleep(0.01)
            self.fail("Background source scan did not finish")

        with patch(
            "backend.scheme_source_monitor._fetch_source",
            return_value=scheme_source_monitor.FetchResult("initial-hash", 200, ""),
        ):
            initial = scheme_source_monitor.check_sources()
        self.assertGreater(initial["checked"], 0)
        self.assertEqual(initial["changed"], 0)

        with patch(
            "backend.scheme_source_monitor._fetch_source",
            return_value=scheme_source_monitor.FetchResult("updated-hash", 200, ""),
        ):
            changed = scheme_source_monitor.check_sources()
        self.assertGreater(changed["changed"], 0)
        source_checks = self.client.get(
            "/api/v1/admin/schemes/source-checks",
            headers=admin_headers,
        )
        pm_kisan = next(
            item for item in source_checks.json()["items"]
            if item["scheme_id"] == "pm-kisan"
        )
        self.assertTrue(pm_kisan["changed"])

        scan_started = threading.Event()
        finish_scan = threading.Event()

        def delayed_scan(*, force):
            scan_started.set()
            if not finish_scan.wait(5):
                raise TimeoutError("Test scan release timed out")
            return {"checked": 2, "candidates": 1, "errors": 1, "items": []}

        with patch(
            "backend.scheme_source_monitor.scan_registered_sources",
            side_effect=delayed_scan,
        ):
            try:
                request_started_at = time.monotonic()
                started = self.client.post(
                    "/api/v1/admin/schemes/check-sources",
                    headers=admin_headers,
                )
                self.assertEqual(started.status_code, 200)
                self.assertLess(time.monotonic() - request_started_at, 2)
                self.assertTrue(scan_started.wait(1))
                running = self.client.get(
                    f"/api/v1/admin/schemes/check-sources/{started.json()['id']}",
                    headers=admin_headers,
                )
                self.assertEqual(running.json()["status"], "running")
                finish_scan.set()
                scan_result = wait_for_scan(started)
            finally:
                finish_scan.set()
        self.assertEqual(scan_result["status"], "completed")
        self.assertEqual(scan_result["checked"], 2)
        self.assertEqual(scan_result["candidates"], 1)
        self.assertEqual(scan_result["errors"], 1)

        approved = self.client.post(
            "/api/v1/admin/schemes/pm-kisan/review",
            headers=admin_headers,
            json={"action": "publish", "notes": "Official source reviewed"},
        )
        self.assertEqual(approved.status_code, 200)
        refreshed_checks = self.client.get(
            "/api/v1/admin/schemes/source-checks",
            headers=admin_headers,
        )
        pm_kisan = next(
            item for item in refreshed_checks.json()["items"]
            if item["scheme_id"] == "pm-kisan"
        )
        self.assertFalse(pm_kisan["changed"])

    def test_scheme_source_monitor_follows_safe_redirects_and_rejects_unapproved_hosts(self):
        requested_paths = []

        def responder(request):
            requested_paths.append(request.url.path)
            if request.url.path == "/robots.txt":
                return httpx.Response(302, headers={"Location": "/crawler-rules.txt"})
            if request.url.path == "/crawler-rules.txt":
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/plain"},
                    text="User-agent: *\nAllow: /\n",
                )
            if request.url.path == "/catalog":
                return httpx.Response(302, headers={"Location": "/scheme-directory"})
            if request.url.path == "/scheme-directory":
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/html"},
                    text="<html><title>Scheme directory</title></html>",
                )
            if request.url.path == "/blocked":
                return httpx.Response(
                    302,
                    headers={"Location": "https://example.com/private"},
                )
            return httpx.Response(404)

        client_class = httpx.Client
        transport = httpx.MockTransport(responder)

        def client_factory(*args, **kwargs):
            kwargs["transport"] = transport
            return client_class(*args, **kwargs)

        with (
            patch(
                "backend.scheme_source_monitor.socket.getaddrinfo",
                return_value=[(2, 1, 6, "", ("8.8.8.8", 443))],
            ),
            patch("backend.scheme_source_monitor._pace_host"),
            patch.dict(scheme_source_monitor._robots_cache, {}, clear=True),
            patch(
                "backend.scheme_source_monitor.httpx.Client",
                side_effect=client_factory,
            ),
        ):
            fetched = scheme_source_monitor._download_source(
                "https://pmkisan.gov.in/catalog"
            )
            blocked_redirect = scheme_source_monitor._download_source(
                "https://pmkisan.gov.in/blocked"
            )

        self.assertEqual(fetched.http_status, 200)
        self.assertEqual(fetched.final_url, "https://pmkisan.gov.in/scheme-directory")
        self.assertEqual(fetched.content_type, "text/html")
        self.assertIn("Source redirect rejected", blocked_redirect.error)
        self.assertNotIn("/private", requested_paths)

    def test_scheme_source_monitor_accepts_empty_successful_robots_response(self):
        def responder(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(204)
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                content=b"<html><title>Scheme directory</title></html>",
            )

        client_class = httpx.Client
        transport = httpx.MockTransport(responder)

        def client_factory(*args, **kwargs):
            kwargs["transport"] = transport
            return client_class(*args, **kwargs)

        with (
            patch(
                "backend.scheme_source_monitor.socket.getaddrinfo",
                return_value=[(2, 1, 6, "", ("8.8.8.8", 443))],
            ),
            patch("backend.scheme_source_monitor._pace_host"),
            patch.dict(scheme_source_monitor._robots_cache, {}, clear=True),
            patch(
                "backend.scheme_source_monitor.httpx.Client",
                side_effect=client_factory,
            ),
        ):
            result = scheme_source_monitor._download_source(
                "https://pmkisan.gov.in/scheme-directory"
            )

        self.assertEqual(result.http_status, 200)
        self.assertEqual(result.error, "")

    def test_structured_scheme_change_is_queued_until_admin_approval(self):
        scheme_id = "pm-kisan"
        with main.connect_db() as db:
            db.execute("UPDATE users SET role = 'admin' WHERE email = ?", ("demo@pahunch.in",))
            original = db.execute(
                "SELECT summary, source_url FROM schemes WHERE id = ?",
                (scheme_id,),
            ).fetchone()
            source = db.execute(
                "SELECT id FROM scheme_sources WHERE source_url = ?",
                (original["source_url"],),
            ).fetchone()
        login = self.client.post(
            "/api/v1/auth/login",
            json={"email": "demo@pahunch.in", "password": "Pahunch123!"},
        )
        admin_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        candidate = None
        revised_summary = "Updated official programme information verified from its source page."
        try:
            document = scheme_source_monitor.SourceDocument(
                original["source_url"],
                "PM-KISAN",
                revised_summary,
            )
            candidate = scheme_source_monitor._persist_discovery_candidate(
                {
                    "id": source["id"],
                    "name": "PM-KISAN official page",
                    "source_type": "webpage",
                    "government_level": "central",
                    "region_code": "IN",
                    "state": "",
                    "district": "",
                },
                document,
                extracted_data={
                    "scheme_name": "PM-KISAN",
                    "description": revised_summary,
                    "source_url": original["source_url"],
                },
                evidence={"quotes": [{"field_name": "description", "quote": revised_summary}]},
                confidence=1.0,
                scheme_values={"summary": revised_summary},
            )
            self.assertIsNotNone(candidate)
            queued = self.client.get(
                "/api/v1/admin/scheme-discovery-candidates",
                headers=admin_headers,
            ).json()["items"]
            change = next(item for item in queued if item["id"] == candidate)
            self.assertEqual(change["candidate_type"], "scheme_update")
            self.assertEqual(change["previous_data"]["summary"], original["summary"])
            self.assertEqual(change["changed_fields"], ["summary"])
            self.assertEqual(
                self.client.get(
                    "/api/v1/schemes/pm-kisan",
                    headers=admin_headers,
                ).json()["summary"],
                original["summary"],
            )

            approved = self.client.post(
                f"/api/v1/admin/scheme-discovery-candidates/{candidate}/review",
                headers=admin_headers,
                json={"action": "approve", "notes": "Confirmed against official source."},
            )
            self.assertEqual(approved.status_code, 200, approved.text)
            with main.connect_db() as db:
                updated = db.execute(
                    "SELECT summary FROM schemes WHERE id = ?",
                    (scheme_id,),
                ).fetchone()
                decision = db.execute(
                    "SELECT decision FROM scheme_change_logs WHERE candidate_id = ?",
                    (candidate,),
                ).fetchone()
            self.assertEqual(updated["summary"], revised_summary)
            self.assertEqual(decision["decision"], "approved")
        finally:
            with main.connect_db() as db:
                if candidate:
                    db.execute("DELETE FROM scheme_approval_history WHERE candidate_id = ?", (candidate,))
                    db.execute("DELETE FROM scheme_change_logs WHERE candidate_id = ?", (candidate,))
                    db.execute("DELETE FROM scheme_discovery_candidates WHERE id = ?", (candidate,))
                db.execute("UPDATE schemes SET summary = ? WHERE id = ?", (original["summary"], scheme_id))
                db.execute("UPDATE users SET role = 'citizen' WHERE email = ?", ("demo@pahunch.in",))
            main._scheme_cache.clear()

    def test_source_registry_is_admin_only_regional_and_soft_deletable(self):
        with main.connect_db() as db:
            seeded_service_portal = db.execute(
                "SELECT source_url FROM scheme_sources WHERE id = ?",
                ("india-services",),
            ).fetchone()
        self.assertIsNotNone(seeded_service_portal)
        self.assertEqual(
            seeded_service_portal["source_url"],
            "https://services.india.gov.in/",
        )
        forbidden = self.client.get("/api/v1/admin/scheme-sources", headers=self.headers)
        self.assertEqual(forbidden.status_code, 403)
        with main.connect_db() as db:
            db.execute("UPDATE users SET role = 'admin' WHERE email = ?", ("demo@pahunch.in",))
        login = self.client.post(
            "/api/v1/auth/login",
            json={"email": "demo@pahunch.in", "password": "Pahunch123!"},
        )
        admin_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        regions = self.client.get("/api/v1/admin/scheme-regions", headers=admin_headers)
        self.assertEqual(regions.status_code, 200)
        self.assertEqual(regions.json()["total"], 36)
        self.assertEqual(
            sum(region["region_type"] == "state" for region in regions.json()["items"]),
            28,
        )
        self.assertEqual(
            sum(region["region_type"] == "ut" for region in regions.json()["items"]),
            8,
        )

        payload = {
            "name": "Punjab department portal",
            "source_url": "https://department.gov.in/schemes",
            "government_level": "state",
            "region_code": "IN-PB",
            "state": "Punjab",
            "district": "",
            "department": "Test department",
            "source_type": "webpage",
            "monitoring_interval_hours": 48,
            "active": True,
        }
        with patch(
            "backend.scheme_source_monitor.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("8.8.8.8", 443))],
        ):
            created = self.client.post(
                "/api/v1/admin/scheme-sources",
                headers=admin_headers,
                json=payload,
            )
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["region_code"], "IN-PB")
        source_id = created.json()["id"]
        duplicate = self.client.post(
            "/api/v1/admin/scheme-sources",
            headers=admin_headers,
            json=payload,
        )
        self.assertEqual(duplicate.status_code, 409)
        changed = self.client.put(
            f"/api/v1/admin/scheme-sources/{source_id}",
            headers=admin_headers,
            json={**payload, "monitoring_interval_hours": 72},
        )
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.json()["monitoring_interval_hours"], 72)
        disabled = self.client.delete(
            f"/api/v1/admin/scheme-sources/{source_id}",
            headers=admin_headers,
        )
        self.assertEqual(disabled.status_code, 200)
        self.assertEqual(disabled.json()["status"], "inactive")
        with main.connect_db() as db:
            stored = db.execute(
                "SELECT active FROM scheme_sources WHERE id = ?",
                (source_id,),
            ).fetchone()
        self.assertEqual(stored["active"], 0)
        listed_sources = self.client.get(
            "/api/v1/admin/scheme-sources",
            headers=admin_headers,
        )
        self.assertNotIn(
            source_id,
            {item["id"] for item in listed_sources.json()["items"]},
        )

        legacy_rss_id = "legacy-rss-source"
        try:
            with main.connect_db() as db:
                db.execute(
                    """INSERT INTO scheme_sources
                    (id, name, source_url, government_level, region_code, source_type,
                     monitoring_interval_hours, active, reliability_status)
                    VALUES (?, ?, ?, 'central', 'IN', 'rss', 168, 1, 'reachable')""",
                    (
                        legacy_rss_id,
                        "Legacy RSS source",
                        "https://pib.gov.in/legacy-rss.xml",
                    ),
                )
            main.initialize_database()
            listed_sources = self.client.get(
                "/api/v1/admin/scheme-sources",
                headers=admin_headers,
            )
            self.assertNotIn(
                legacy_rss_id,
                {item["id"] for item in listed_sources.json()["items"]},
            )
            with main.connect_db() as db:
                legacy_rss = db.execute(
                    "SELECT active FROM scheme_sources WHERE id = ?",
                    (legacy_rss_id,),
                ).fetchone()
            self.assertEqual(legacy_rss["active"], 0)
        finally:
            with main.connect_db() as db:
                db.execute("DELETE FROM scheme_sources WHERE id = ?", (legacy_rss_id,))
        with main.connect_db() as db:
            db.execute("UPDATE users SET role = 'citizen' WHERE email = ?", ("demo@pahunch.in",))

    def test_sukanya_source_migrates_from_india_post_homepage(self):
        old_url = "https://www.indiapost.gov.in/"
        replacement_url = main.SUKANYA_SOURCE_URL
        with main.connect_db() as db:
            source = db.execute(
                """SELECT id FROM scheme_sources
                WHERE name = 'Scheme source: Sukanya Samriddhi Yojana'
                AND source_url = ?""",
                (replacement_url,),
            ).fetchone()
            self.assertIsNotNone(source)
            db.execute(
                """UPDATE scheme_sources SET source_url = ?, last_error = 'oversized'
                WHERE id = ?""",
                (old_url, source["id"]),
            )
            db.execute(
                "UPDATE schemes SET source_url = ? WHERE id = 'sukanya-samriddhi'",
                (old_url,),
            )

        main.initialize_database()

        with main.connect_db() as db:
            scheme = db.execute(
                "SELECT source_url FROM schemes WHERE id = 'sukanya-samriddhi'"
            ).fetchone()
            source = db.execute(
                "SELECT source_url, active, last_error FROM scheme_sources WHERE id = ?",
                (source["id"],),
            ).fetchone()
        self.assertEqual(scheme["source_url"], replacement_url)
        self.assertEqual(source["source_url"], replacement_url)
        self.assertEqual(source["active"], 1)
        self.assertEqual(source["last_error"], "")

    def test_web_scrape_source_is_admin_only_and_restricts_hosts(self):
        forbidden = self.client.post(
            "/api/v1/admin/scheme-sources",
            headers=self.headers,
            json={
                "name": "Test scheme directory",
                "source_url": "http://department.gov.in/schemes",
                "government_level": "central",
                "region_code": "IN",
                "state": "",
                "district": "",
                "department": "Test",
                "source_type": "webpage",
                "monitoring_interval_hours": 168,
                "active": True,
            },
        )
        self.assertEqual(forbidden.status_code, 403)

    def test_admin_can_approve_volunteer_without_email_verification(self):
        with main.connect_db() as db:
            db.execute("UPDATE users SET role = 'admin' WHERE email = ?", ("demo@pahunch.in",))
            inserted = db.execute(
                """INSERT INTO users(email, password_hash, full_name)
                VALUES (?, ?, ?) RETURNING id""",
                ("unverified-volunteer@example.com", main.password_hash("Unverified-Test-123"), "Pending Volunteer"),
            ).fetchone()
            volunteer_user_id = inserted["id"]
            db.execute(
                "INSERT INTO volunteer_applications(user_id, message, status) VALUES (?, ?, 'pending')",
                (volunteer_user_id, "I would like to help."),
            )
        login = self.client.post(
            "/api/v1/auth/login",
            json={"email": "demo@pahunch.in", "password": "Pahunch123!"},
        )
        admin_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        try:
            applications = self.client.get(
                "/api/v1/admin/volunteer-applications",
                headers=admin_headers,
            )
            application = next(
                item for item in applications.json()["items"]
                if item["user_id"] == volunteer_user_id
            )
            self.assertNotIn("email_verified", application)
            approval = self.client.post(
                f"/api/v1/admin/volunteer-applications/{volunteer_user_id}/review",
                headers=admin_headers,
                json={"action": "approve"},
            )
            self.assertEqual(approval.status_code, 200)
            self.assertEqual(approval.json()["status"], "approved")
        finally:
            with main.connect_db() as db:
                db.execute("DELETE FROM volunteer_applications WHERE user_id = ?", (volunteer_user_id,))
                db.execute("DELETE FROM users WHERE id = ?", (volunteer_user_id,))
                db.execute("UPDATE users SET role = 'citizen' WHERE email = ?", ("demo@pahunch.in",))
        with main.connect_db() as db:
            db.execute("UPDATE users SET role = 'citizen' WHERE email = ?", ("demo@pahunch.in",))

    def test_seeded_example_schemes_wait_for_admin_approval(self):
        with main.connect_db() as db:
            db.execute(
                """UPDATE schemes SET status = 'draft', approved_by = NULL,
                approved_at = NULL, last_verified_at = '' WHERE is_sample_data = 1"""
            )
        main.initialize_database()
        with main.connect_db() as db:
            samples = db.execute(
                "SELECT id, status, last_verified_at FROM schemes WHERE is_sample_data = 1"
            ).fetchall()
        self.assertTrue(samples)
        self.assertTrue(all(sample["status"] == "draft" for sample in samples))
        self.assertTrue(all(sample["last_verified_at"] == "" for sample in samples))
        public = self.client.get("/api/v1/schemes?page_size=50", headers=self.headers)
        self.assertTrue(
            {sample["id"] for sample in samples}.isdisjoint(
                {scheme["id"] for scheme in public.json()["items"]}
            )
        )

    def test_protected_routes_require_authentication(self):
        response = self.client.get("/api/v1/schemes")
        self.assertEqual(response.status_code, 401)

    def test_frontend_serves_assets_and_spa_routes_without_shadowing_api(self):
        with tempfile.TemporaryDirectory() as frontend_dir:
            root = Path(frontend_dir)
            (root / "index.html").write_text("<main>Pahunch</main>", encoding="utf-8")
            assets = root / "assets"
            assets.mkdir()
            (assets / "app.js").write_text("console.log('Pahunch')", encoding="utf-8")
            with patch.object(main, "FRONTEND_DIST", root):
                homepage = self.client.get("/")
                route = self.client.get("/schemes")
                asset = self.client.get("/assets/app.js")
                missing_api = self.client.get("/api/v1/not-a-route")

        self.assertEqual(homepage.status_code, 200)
        self.assertEqual(route.text, "<main>Pahunch</main>")
        self.assertEqual(asset.text, "console.log('Pahunch')")
        self.assertEqual(missing_api.status_code, 404)

    def test_registration_works_without_email_verification(self):
        registration = self.client.post(
            "/api/v1/auth/register",
            json={
                "email": "local-signup@example.com",
                "password": "A-secure-demo-pass",
                "full_name": "Local Signup",
            },
        )
        self.assertEqual(registration.status_code, 201)
        self.assertEqual(registration.json()["message"], "Account created. You can sign in now.")
        login = self.client.post(
            "/api/v1/auth/login",
            json={
                "email": "local-signup@example.com",
                "password": "A-secure-demo-pass",
            },
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(
            self.client.post("/api/v1/auth/verify-email", json={"token": "x" * 40}).status_code,
            404,
        )
        with main.connect_db() as db:
            db.execute("DELETE FROM users WHERE email = ?", ("local-signup@example.com",))
        malformed = self.client.post(
            "/api/v1/auth/register",
            json={
                "email": "not-an-email",
                "password": "A-secure-demo-pass",
                "full_name": "Invalid Address",
            },
        )
        self.assertEqual(malformed.status_code, 422)

    def test_live_translation_uses_sarvam_and_rejects_invalid_batches(self):
        main._translate_cached.cache_clear()
        with patch.object(main, "SARVAM_API_KEY", "test-key"), patch(
            "backend.main.sarvam.translate_text",
            side_effect=lambda text, language, _key: f"{language}:{text}",
        ) as translate:
            response = self.client.post(
                "/api/v1/translations/translate",
                json={"language": "hi", "texts": ["Sign in", "Sign in", "Find schemes"]},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["translations"],
            {"Sign in": "hi:Sign in", "Find schemes": "hi:Find schemes"},
        )
        self.assertEqual(translate.call_count, 2)
        self.assertEqual(
            self.client.post(
                "/api/v1/translations/translate",
                json={"language": "him", "texts": ["Overview"]},
            ).status_code,
            422,
        )
        self.assertEqual(
            self.client.post(
                "/api/v1/translations/translate",
                json={"language": "pa", "texts": [""]},
            ).status_code,
            422,
        )
        main._translate_cached.cache_clear()
        with patch.object(main, "SARVAM_API_KEY", ""):
            unavailable = self.client.post(
                "/api/v1/translations/translate",
                json={"language": "pa", "texts": ["Uncached text"]},
            )
        self.assertEqual(unavailable.status_code, 503)

    def test_live_translation_keeps_successes_when_one_text_fails(self):
        main._translate_cached.cache_clear()

        def translate(text, language, _key):
            if text == "Find schemes":
                raise main.sarvam.SarvamServiceError("Provider rejected one text.")
            return f"{language}:{text}"

        with patch.object(main, "SARVAM_API_KEY", "test-key"), patch(
            "backend.main.sarvam.translate_text",
            side_effect=translate,
        ):
            response = self.client.post(
                "/api/v1/translations/translate",
                json={"language": "hi", "texts": ["Sign in", "Find schemes", "Overview"]},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["translations"],
            {"Sign in": "hi:Sign in", "Overview": "hi:Overview"},
        )
        self.assertEqual(response.json()["failed_texts"], ["Find schemes"])
        main._translate_cached.cache_clear()

    def test_schemes_are_searchable_and_eligibility_is_profile_based(self):
        response = self.client.get("/api/v1/schemes?q=health", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 1)
        self.assertEqual(response.json()["items"][0]["id"], "ayushman-bharat")
        self.assertTrue(response.json()["items"][0]["eligible"])

    def test_scheme_catalogue_is_limited_to_profile_state_and_national_schemes(self):
        with main.connect_db() as db:
            previous_profile = main.profile_for(
                db.execute("SELECT id FROM users WHERE email = ?", ("demo@pahunch.in",)).fetchone()["id"],
                db,
            )
            db.execute(
                """INSERT INTO schemes
                (id, name, department, category, summary, benefit, states, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'published')""",
                (
                    "regional-punjab-test",
                    "Regional Filter Test Punjab",
                    "Punjab Test Department",
                    "Social welfare",
                    "A Punjab-only scheme for regional catalogue testing.",
                    "Test support",
                    json.dumps(["PB"]),
                ),
            )
            db.execute(
                """INSERT INTO schemes
                (id, name, department, category, summary, benefit, states, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'published')""",
                (
                    "regional-haryana-test",
                    "Regional Filter Test Haryana",
                    "Haryana Test Department",
                    "Social welfare",
                    "A Haryana-only scheme for regional catalogue testing.",
                    "Test support",
                    json.dumps(["Haryana"]),
                ),
            )
            db.execute(
                "UPDATE profiles SET state = 'Punjab' WHERE user_id = (SELECT id FROM users WHERE email = ?)",
                ("demo@pahunch.in",),
            )
        main._scheme_cache.clear()
        try:
            punjab_results = self.client.get(
                "/api/v1/schemes?q=Regional+Filter+Test&page_size=50",
                headers=self.headers,
            )
            self.assertEqual(
                [item["id"] for item in punjab_results.json()["items"]],
                ["regional-punjab-test"],
            )
            punjab_catalogue = self.client.get(
                "/api/v1/schemes?page_size=50",
                headers=self.headers,
            ).json()["items"]
            self.assertIn("pm-kisan", {item["id"] for item in punjab_catalogue})
            self.assertNotIn("regional-haryana-test", {item["id"] for item in punjab_catalogue})
            self.assertEqual(
                self.client.get("/api/v1/schemes/regional-punjab-test", headers=self.headers).status_code,
                200,
            )
            self.assertEqual(
                self.client.get("/api/v1/schemes/regional-haryana-test", headers=self.headers).status_code,
                404,
            )
            eligibility = self.client.get("/api/v1/eligibility", headers=self.headers).json()
            self.assertIn("regional-punjab-test", {item["id"] for item in eligibility["schemes"]})
            self.assertNotIn("regional-haryana-test", {item["id"] for item in eligibility["schemes"]})
            help_schemes = self.client.get(
                "/api/v1/help-requests/schemes",
                headers=self.headers,
            ).json()["items"]
            self.assertIn("pm-kisan", {item["id"] for item in help_schemes})
            self.assertNotIn("regional-haryana-test", {item["id"] for item in help_schemes})
            wrong_region_request = self.client.post(
                "/api/v1/help-requests",
                headers=self.headers,
                json={
                    "scheme_id": "regional-haryana-test",
                    "help_topic": "scheme_information",
                    "preferred_language": "pa",
                    "message": "Please explain this regional scheme.",
                    "contact_consent": True,
                },
            )
            self.assertEqual(wrong_region_request.status_code, 404)

            with main.connect_db() as db:
                db.execute(
                    "UPDATE profiles SET state = 'Haryana' WHERE user_id = (SELECT id FROM users WHERE email = ?)",
                    ("demo@pahunch.in",),
                )
            haryana_results = self.client.get(
                "/api/v1/schemes?q=Regional+Filter+Test&page_size=50",
                headers=self.headers,
            )
            self.assertEqual(
                [item["id"] for item in haryana_results.json()["items"]],
                ["regional-haryana-test"],
            )
        finally:
            with main.connect_db() as db:
                db.execute(
                    "UPDATE profiles SET state = ? WHERE user_id = (SELECT id FROM users WHERE email = ?)",
                    (previous_profile["state"], "demo@pahunch.in"),
                )
                db.execute(
                    "DELETE FROM schemes WHERE id IN (?, ?)",
                    ("regional-punjab-test", "regional-haryana-test"),
                )
            main._scheme_cache.clear()

    def test_district_scoped_schemes_match_only_the_users_district(self):
        user = self.client.get("/api/v1/auth/me", headers=self.headers).json()
        previous_profile = user["profile"]
        with main.connect_db() as db:
            db.execute(
                """INSERT INTO schemes
                (id, name, department, category, summary, benefit, states, districts,
                 government_level, applicability_scope, region_code, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'district', 'district', 'IN-PB', 'published')""",
                (
                    "ludhiana-district-test",
                    "Ludhiana District Test Scheme",
                    "Punjab Department",
                    "Social welfare",
                    "A district-only scheme used to verify profile regional filtering.",
                    "Local support",
                    json.dumps(["Punjab"]),
                    json.dumps(["Ludhiana"]),
                ),
            )
            db.execute(
                "UPDATE profiles SET state = 'Punjab', district = '' WHERE user_id = ?",
                (user["id"],),
            )
        main._scheme_cache.clear()
        try:
            without_district = self.client.get(
                "/api/v1/schemes?q=Ludhiana+District+Test",
                headers=self.headers,
            )
            self.assertEqual(without_district.status_code, 200)
            self.assertEqual(without_district.json()["items"], [])
            saved = self.client.put(
                "/api/v1/profile",
                headers=self.headers,
                json={
                    "age": 24,
                    "annual_income": 240000,
                    "state": "Punjab",
                    "district": "Ludhiana",
                    "category": "General",
                    "gender": "male",
                },
            )
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.json()["district"], "Ludhiana")
            with_district = self.client.get(
                "/api/v1/schemes?q=Ludhiana+District+Test",
                headers=self.headers,
            )
            self.assertEqual(
                [item["id"] for item in with_district.json()["items"]],
                ["ludhiana-district-test"],
            )
        finally:
            with main.connect_db() as db:
                db.execute(
                    """UPDATE profiles SET state = ?, district = ?, age = ?, annual_income = ?,
                    category = ?, gender = ? WHERE user_id = ?""",
                    (
                        previous_profile["state"],
                        previous_profile.get("district", ""),
                        previous_profile["age"],
                        previous_profile["annual_income"],
                        previous_profile["category"],
                        previous_profile["gender"],
                        user["id"],
                    ),
                )
                db.execute("DELETE FROM schemes WHERE id = ?", ("ludhiana-district-test",))
            main._scheme_cache.clear()

    def test_schemes_without_verified_criteria_are_not_counted_as_matches(self):
        with main.connect_db() as db:
            db.execute(
                """INSERT INTO schemes
                (id, name, department, category, summary, benefit, status)
                VALUES (?, ?, ?, ?, ?, ?, 'published')""",
                (
                    "unverified-match-test",
                    "Unverified Match Fixture",
                    "Test Department",
                    "Education",
                    "Scheme without profile-based eligibility criteria.",
                    "Test benefit",
                ),
            )
        main._scheme_cache.clear()
        try:
            response = self.client.get(
                "/api/v1/schemes?q=Unverified+Match+Fixture",
                headers=self.headers,
            )
            self.assertEqual(response.status_code, 200)
            scheme = response.json()["items"][0]
            self.assertEqual(scheme["eligibility_status"], "possibly_eligible")
            self.assertFalse(scheme["eligible"])
            self.assertFalse(scheme["potential_match"])
            self.assertIn("criteria are not available", scheme["eligibility_reasons"][0])

            eligibility = self.client.get("/api/v1/eligibility", headers=self.headers).json()
            self.assertEqual(
                eligibility["eligible_count"],
                sum(item["eligibility_status"] == "eligible" for item in eligibility["schemes"]),
            )
            self.assertEqual(
                eligibility["potential_match_count"],
                sum(item["potential_match"] for item in eligibility["schemes"]),
            )
        finally:
            with main.connect_db() as db:
                db.execute("DELETE FROM schemes WHERE id = ?", ("unverified-match-test",))
            main._scheme_cache.clear()

    def test_partial_criterion_match_is_a_potential_match_but_conflicts_are_not(self):
        with main.connect_db() as db:
            db.executemany(
                """INSERT INTO schemes
                (id, name, department, category, summary, benefit, min_age, max_income,
                 eligibility_notes, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'published')""",
                [
                    (
                        "partial-match-test",
                        "Partial Match Fixture",
                        "Test Department",
                        "Education",
                        "Matches known profile criteria but has unmodeled requirements.",
                        "Test benefit",
                        18,
                        1000000,
                        "Confirm course-specific conditions.",
                    ),
                    (
                        "conflicting-match-test",
                        "Conflicting Match Fixture",
                        "Test Department",
                        "Education",
                        "Conflicts with the saved household income.",
                        "Test benefit",
                        18,
                        100000,
                        "",
                    ),
                ],
            )
        main._scheme_cache.clear()
        try:
            schemes = self.client.get("/api/v1/eligibility", headers=self.headers).json()["schemes"]
            partial = next(item for item in schemes if item["id"] == "partial-match-test")
            conflicting = next(item for item in schemes if item["id"] == "conflicting-match-test")
            self.assertEqual(partial["eligibility_status"], "possibly_eligible")
            self.assertEqual(partial["eligibility_matches"], ["age", "annual_income"])
            self.assertTrue(partial["potential_match"])
            self.assertFalse(conflicting["potential_match"])
        finally:
            with main.connect_db() as db:
                db.execute(
                    "DELETE FROM schemes WHERE id IN (?, ?)",
                    ("partial-match-test", "conflicting-match-test"),
                )
            main._scheme_cache.clear()

    def test_registered_source_scheduler_uses_source_interval(self):
        class StopAfterCycle:
            def __init__(self):
                self.intervals = []

            def wait(self, interval):
                self.intervals.append(interval)
                return len(self.intervals) > 1

            def is_set(self):
                return False

        source_stop = StopAfterCycle()
        with (
            patch.object(main, "_scheme_monitor_stop", source_stop),
            patch.object(main, "SCHEME_SOURCE_CHECK_INTERVAL_HOURS", 1),
            patch(
                "backend.scheme_source_monitor.check_sources",
                return_value={"checked": 0, "changed": 0, "errors": 0},
            ),
        ):
            main._run_scheme_source_monitor()
        self.assertEqual(source_stop.intervals, [60, 3600])

    def test_national_catalog_is_seeded_idempotently_as_review_drafts(self):
        catalog = json.loads((main.BASE_DIR / "national_schemes.json").read_text(encoding="utf-8"))
        self.assertEqual(len(catalog), 36)
        expected_ids = {scheme["id"] for scheme in catalog}
        with main.connect_db() as db:
            rows = db.execute(
                "SELECT id, status, is_sample_data, application_status, catalog_source, documents, min_age, genders, source_url, last_verified_at FROM schemes WHERE id IN (" +
                ", ".join("?" for _ in expected_ids) + ")",
                tuple(expected_ids),
            ).fetchall()
        self.assertEqual({row["id"] for row in rows}, expected_ids)
        self.assertTrue(all(row["status"] == "draft" for row in rows))
        self.assertTrue(all(not row["is_sample_data"] for row in rows))
        self.assertTrue(all(row["application_status"] != "open" for row in rows))
        self.assertTrue(all(row["catalog_source"] == "national_catalog" for row in rows))
        rows_by_id = {row["id"]: row for row in rows}
        for scheme_id in ("pm-surya-ghar", "pm-ujjwala", "pm-vishwakarma"):
            catalog_entry = next(item for item in catalog if item["id"] == scheme_id)
            self.assertEqual(json.loads(rows_by_id[scheme_id]["documents"]), catalog_entry["documents"])
            self.assertEqual(rows_by_id[scheme_id]["source_url"], catalog_entry["source_url"])
            self.assertEqual(rows_by_id[scheme_id]["last_verified_at"], catalog_entry["last_verified_at"])
        self.assertEqual(rows_by_id["pm-ujjwala"]["min_age"], 18)
        self.assertEqual(json.loads(rows_by_id["pm-ujjwala"]["genders"]), ["female"])
        self.assertEqual(rows_by_id["pm-vishwakarma"]["min_age"], 18)
        self.assertTrue(all(item.startswith("Portal detail:") for item in next(item for item in catalog if item["id"] == "pm-surya-ghar")["documents"]))

        public = self.client.get("/api/v1/schemes?page_size=50", headers=self.headers)
        self.assertEqual(public.status_code, 200)
        self.assertTrue(expected_ids.isdisjoint({scheme["id"] for scheme in public.json()["items"]}))

        main.initialize_database()
        with main.connect_db() as db:
            count = db.execute(
                "SELECT COUNT(*) AS count FROM schemes WHERE id IN (" +
                ", ".join("?" for _ in expected_ids) + ")",
                tuple(expected_ids),
            ).fetchone()["count"]
        self.assertEqual(count, len(expected_ids))

    def test_document_migrations_update_only_known_placeholders(self):
        pmuy_placeholder = ["Confirm current requirements with the official portal or LPG distributor"]
        vishwakarma_placeholder = ["Confirm current requirements on the official portal or authorized registration channel"]
        admin_documents = ["Admin-verified checklist"]
        with main.connect_db() as db:
            db.execute(
                "UPDATE schemes SET documents = ?, source_url = ? WHERE id = ?",
                (json.dumps(pmuy_placeholder), "https://pmuy.gov.in/index.aspx", "pm-ujjwala"),
            )
            db.execute(
                "UPDATE schemes SET documents = ?, source_url = ? WHERE id = ?",
                (json.dumps(vishwakarma_placeholder), "https://pmvishwakarma.gov.in/", "pm-vishwakarma"),
            )
            db.execute(
                "UPDATE schemes SET documents = ? WHERE id = ?",
                (json.dumps(admin_documents), "pm-surya-ghar"),
            )
            main.seed_national_schemes(db)
            rows = db.execute(
                "SELECT id, documents FROM schemes WHERE id IN (?, ?, ?)",
                ("pm-ujjwala", "pm-vishwakarma", "pm-surya-ghar"),
            ).fetchall()

        updated = {row["id"]: json.loads(row["documents"]) for row in rows}
        catalog = json.loads((main.BASE_DIR / "national_schemes.json").read_text(encoding="utf-8"))
        catalog_by_id = {scheme["id"]: scheme for scheme in catalog}
        self.assertEqual(updated["pm-ujjwala"], catalog_by_id["pm-ujjwala"]["documents"])
        self.assertEqual(updated["pm-vishwakarma"], catalog_by_id["pm-vishwakarma"]["documents"])
        self.assertEqual(updated["pm-surya-ghar"], admin_documents)
        with main.connect_db() as db:
            db.execute(
                "UPDATE schemes SET documents = ? WHERE id = ?",
                (json.dumps(catalog_by_id["pm-surya-ghar"]["documents"]), "pm-surya-ghar"),
            )

    def test_expired_application_deadline_closes_window_but_keeps_scheme_published(self):
        with main.connect_db() as db:
            db.execute(
                """INSERT INTO schemes
                (id, name, department, category, summary, benefit, deadline, status, application_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'published', 'open')""",
                (
                    "expired-test-scheme",
                    "Expired Test Scheme",
                    "Test Department",
                    "Education",
                    "Test scheme with an expired application deadline.",
                    "Test benefit",
                    "2000-01-01",
                ),
            )
            db.execute(
                """INSERT INTO schemes
                (id, name, department, category, summary, benefit, scheme_valid_until,
                 status, lifecycle_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'published', 'active')""",
                (
                    "validity-expired-test",
                    "Validity Expired Test",
                    "Test Department",
                    "Education",
                    "Test scheme with an explicitly expired validity end.",
                    "Test benefit",
                    "2000-01-01",
                ),
            )
        try:
            self.assertEqual(main.expire_due_schemes(), 2)
            with main.connect_db() as db:
                application_record = db.execute(
                    "SELECT status, application_status FROM schemes WHERE id = ?",
                    ("expired-test-scheme",),
                ).fetchone()
                validity_record = db.execute(
                    "SELECT status, lifecycle_status FROM schemes WHERE id = ?",
                    ("validity-expired-test",),
                ).fetchone()
            self.assertEqual(application_record["status"], "published")
            self.assertEqual(application_record["application_status"], "closed")
            self.assertEqual(validity_record["status"], "inactive")
            self.assertEqual(validity_record["lifecycle_status"], "expired")
        finally:
            with main.connect_db() as db:
                db.execute(
                    "DELETE FROM schemes WHERE id IN (?, ?)",
                    ("expired-test-scheme", "validity-expired-test"),
                )

    def test_scheme_details_show_checklist_and_official_site_without_submission_routes(self):
        scheme = self.client.get("/api/v1/schemes/pm-kisan", headers=self.headers)
        self.assertEqual(scheme.status_code, 200)
        self.assertEqual(
            scheme.json()["documents"],
            ["Aadhaar card", "Land ownership records", "Bank passbook"],
        )
        self.assertTrue(scheme.json()["source_url"].startswith("https://"))
        self.assertNotIn("applied", scheme.json())

        self.assertEqual(self.client.get("/api/v1/applications", headers=self.headers).status_code, 404)
        self.assertEqual(
            self.client.post("/api/v1/applications", headers=self.headers, json={"scheme_id": "pm-kisan"}).status_code,
            404,
        )
        self.assertEqual(
            self.client.get("/api/v1/applications/1/documents/1", headers=self.headers).status_code,
            404,
        )
        with main.connect_db() as db:
            tables = {
                row["name"]
                for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
            }
        self.assertTrue(tables.isdisjoint({"applications", "application_events", "application_documents"}))

    def test_registration_and_profile_update(self):
        registration = self.client.post(
            "/api/v1/auth/register",
            json={
                "email": "new-citizen@example.com",
                "password": "A-secure-demo-pass",
                "full_name": "New Citizen",
            },
        )
        self.assertEqual(registration.status_code, 201)
        self.assertEqual(registration.json()["message"], "Account created. You can sign in now.")
        login = self.client.post(
            "/api/v1/auth/login",
            json={"email": "new-citizen@example.com", "password": "A-secure-demo-pass"},
        )
        self.assertEqual(login.status_code, 200)
        response = login
        new_headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
        help_schemes = self.client.get("/api/v1/help-requests/schemes", headers=new_headers)
        self.assertEqual(help_schemes.status_code, 200)
        self.assertIn("pm-kisan", {scheme["id"] for scheme in help_schemes.json()["items"]})
        invalid_help_request = self.client.post(
            "/api/v1/help-requests",
            headers=new_headers,
            json={
                "scheme_id": "pm-kisan",
                "help_topic": "unrecognized-topic",
                "preferred_language": "fr",
                "message": "Please explain the official application steps.",
                "contact_consent": True,
            },
        )
        self.assertEqual(invalid_help_request.status_code, 422)
        help_request = self.client.post(
            "/api/v1/help-requests",
            headers=new_headers,
            json={
                "scheme_id": "pm-kisan",
                "help_topic": "portal_navigation",
                "preferred_language": "hi",
                "message": "Please explain the official application steps.",
                "contact_consent": True,
            },
        )
        self.assertEqual(help_request.status_code, 201)
        self.assertEqual(help_request.json()["help_topic"], "portal_navigation")
        self.assertEqual(help_request.json()["preferred_language"], "hi")
        blocked = self.client.get("/api/v1/schemes", headers=new_headers)
        self.assertEqual(blocked.status_code, 409)
        self.assertTrue(blocked.json()["detail"]["profile_required"])
        profile = self.client.put(
            "/api/v1/profile",
            headers=new_headers,
            json={
                "age": 28,
                "annual_income": 150000,
                "state": "Uttar Pradesh",
                "category": "General",
                "gender": "female",
            },
        )
        self.assertEqual(profile.status_code, 200)
        self.assertEqual(profile.json()["age"], 28)
        self.assertEqual(self.client.get("/api/v1/schemes", headers=new_headers).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/applications", headers=new_headers).status_code, 404)

    def test_admin_can_manage_schemes_and_review_profiles(self):
        with main.connect_db() as db:
            db.execute("UPDATE users SET role = 'admin' WHERE email = ?", ("demo@pahunch.in",))
        try:
            login = self.client.post(
                "/api/v1/auth/login",
                json={"email": "demo@pahunch.in", "password": "Pahunch123!"},
            )
            admin_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            profiles = self.client.get("/api/v1/admin/profiles", headers=admin_headers)
            self.assertEqual(profiles.status_code, 200)
            self.assertTrue(any(profile["email"] == "demo@pahunch.in" for profile in profiles.json()["items"]))

            created = self.client.post(
                "/api/v1/admin/schemes",
                headers=admin_headers,
                json={
                    "name": "Test Student Grant",
                    "department": "Test Ministry",
                    "category": "Education",
                    "summary": "A sample education grant added by an administrator.",
                    "benefit": "Sample grant",
                    "min_age": 18,
                    "max_age": 30,
                    "documents": ["Student ID"],
                    "source_url": "https://example.gov.in/scheme",
                    "application_status": "seasonal",
                    "window_notes": "Check the current official notice.",
                    "eligibility_notes": "Verify course-specific conditions.",
                },
            )
            self.assertEqual(created.status_code, 201)
            self.assertEqual(created.json()["documents"], ["Student ID"])
            self.assertEqual(created.json()["application_status"], "seasonal")
            self.assertEqual(created.json()["eligibility_notes"], "Verify course-specific conditions.")
            self.assertEqual(created.json()["catalog_source"], "manual")
            approved = self.client.post(
                f"/api/v1/admin/schemes/{created.json()['id']}/review",
                headers=admin_headers,
                json={"action": "publish", "notes": ""},
            )
            self.assertEqual(approved.status_code, 200)
            self.assertEqual(approved.json()["status"], "published")
            public_schemes = self.client.get("/api/v1/schemes", headers=admin_headers)
            self.assertEqual(public_schemes.status_code, 200)
            self.assertIn(
                created.json()["id"],
                {scheme["id"] for scheme in public_schemes.json()["items"]},
            )
            help_request = self.client.post(
                "/api/v1/help-requests",
                headers=self.headers,
                json={
                    "scheme_id": created.json()["id"],
                    "help_topic": "documents",
                    "preferred_language": "pa",
                    "message": "Please help me understand how to prepare my application.",
                    "contact_consent": True,
                },
            )
            self.assertEqual(help_request.status_code, 201)
            self.assertEqual(help_request.json()["status"], "open")
            self.assertEqual(help_request.json()["help_topic"], "documents")
            self.assertEqual(help_request.json()["preferred_language"], "pa")
            self.assertEqual(
                self.client.get(
                    f"/api/v1/help-requests/{help_request.json()['id']}/messages",
                    headers=self.headers,
                ).status_code,
                409,
            )

            volunteer_email = "approved-volunteer@example.com"
            volunteer_registration = self.register_user(
                volunteer_email, "Volunteer-Access-Test-1", "Approved Volunteer"
            )
            self.assertEqual(volunteer_registration.status_code, 201)
            volunteer_login = self.client.post(
                "/api/v1/auth/login",
                json={"email": volunteer_email, "password": "Volunteer-Access-Test-1"},
            )
            self.assertEqual(volunteer_login.status_code, 200)
            volunteer_registration = volunteer_login
            volunteer_headers = {"Authorization": f"Bearer {volunteer_registration.json()['access_token']}"}
            self.assertEqual(
                self.client.get("/api/v1/volunteer/help-requests", headers=volunteer_headers).status_code,
                403,
            )
            volunteer_application = self.client.post(
                "/api/v1/volunteer/applications",
                headers=volunteer_headers,
                json={"message": "I can help people navigate application websites."},
            )
            self.assertEqual(volunteer_application.status_code, 201)
            self.assertEqual(volunteer_application.json()["status"], "pending")
            duplicate_application = self.client.post(
                "/api/v1/volunteer/applications",
                headers=volunteer_headers,
                json={"message": "Submitting a duplicate should not create another pending application."},
            )
            self.assertEqual(duplicate_application.status_code, 409)
            reviewed_volunteer = self.client.post(
                f"/api/v1/admin/volunteer-applications/{volunteer_login.json()['user']['id']}/review",
                headers=admin_headers,
                json={"action": "approve"},
            )
            self.assertEqual(reviewed_volunteer.status_code, 200)
            self.assertEqual(reviewed_volunteer.json()["status"], "approved")
            self.assertEqual(
                self.client.get("/api/v1/auth/me", headers=volunteer_headers).json()["volunteer_status"],
                "approved",
            )
            assigned_existing = self.client.get(
                "/api/v1/help-requests", headers=self.headers
            )
            first_request = next(
                item for item in assigned_existing.json()["items"]
                if item["id"] == help_request.json()["id"]
            )
            self.assertEqual(first_request["status"], "claimed")
            self.assertEqual(first_request["volunteer_name"], "Approved Volunteer")

            second_volunteer_email = "second-approved-volunteer@example.com"
            second_registration = self.register_user(
                second_volunteer_email, "Second-Volunteer-Test-1", "Second Volunteer"
            )
            self.assertEqual(second_registration.status_code, 201)
            second_login = self.client.post(
                "/api/v1/auth/login",
                json={"email": second_volunteer_email, "password": "Second-Volunteer-Test-1"},
            )
            second_headers = {
                "Authorization": f"Bearer {second_login.json()['access_token']}"
            }
            self.assertEqual(
                self.client.post(
                    "/api/v1/volunteer/applications",
                    headers=second_headers,
                    json={"message": "I can help with public scheme applications."},
                ).status_code,
                201,
            )
            second_volunteer_id = second_login.json()["user"]["id"]
            self.assertEqual(
                self.client.post(
                    f"/api/v1/admin/volunteer-applications/{second_volunteer_id}/review",
                    headers=admin_headers,
                    json={"action": "approve"},
                ).status_code,
                200,
            )

            balanced_assignments = []
            for index in range(6):
                balanced_request = self.client.post(
                    "/api/v1/help-requests",
                    headers=self.headers,
                    json={
                        "scheme_id": created.json()["id"],
                        "help_topic": "scheme_information",
                        "preferred_language": "en",
                        "message": f"Please explain this scheme to me, request {index}.",
                        "contact_consent": True,
                    },
                )
                self.assertEqual(balanced_request.status_code, 201)
                self.assertEqual(balanced_request.json()["status"], "claimed")
                balanced_assignments.append(balanced_request.json()["claimed_by"])
            first_volunteer_id = volunteer_login.json()["user"]["id"]
            self.assertEqual(balanced_assignments.count(first_volunteer_id), 3)
            self.assertEqual(balanced_assignments.count(second_volunteer_id), 3)

            with main.connect_db() as db:
                citizen_user_id = db.execute(
                    "SELECT id FROM users WHERE email = ?",
                    ("demo@pahunch.in",),
                ).fetchone()["id"]
                queued_request_ids = [
                    db.execute(
                        """INSERT INTO help_requests(
                            citizen_user_id, scheme_id, message, contact_consent, status
                        ) VALUES (?, ?, ?, 1, 'open') RETURNING id""",
                        (
                            citizen_user_id,
                            created.json()["id"],
                            f"Queued request for balancing test {index}.",
                        ),
                    ).fetchone()["id"]
                    for index in range(6)
                ]
            self.client.get("/api/v1/volunteer/help-requests", headers=volunteer_headers)
            with main.connect_db() as db:
                queued_assignments = db.execute(
                    f"""SELECT claimed_by, COUNT(*) AS total FROM help_requests
                    WHERE id IN ({','.join('?' for _ in queued_request_ids)})
                    GROUP BY claimed_by""",
                    tuple(queued_request_ids),
                ).fetchall()
            self.assertEqual(
                {row["claimed_by"]: row["total"] for row in queued_assignments},
                {first_volunteer_id: 3, second_volunteer_id: 3},
            )

            auto_assigned_request = self.client.post(
                "/api/v1/help-requests",
                headers=self.headers,
                json={
                    "scheme_id": created.json()["id"],
                    "help_topic": "portal_navigation",
                    "preferred_language": "en",
                    "message": "Please connect me with someone who can guide my application.",
                    "contact_consent": True,
                },
            )
            self.assertEqual(auto_assigned_request.status_code, 201)
            self.assertEqual(auto_assigned_request.json()["status"], "claimed")
            assigned_volunteer_id = auto_assigned_request.json()["claimed_by"]
            assigned_volunteer_headers = (
                volunteer_headers if assigned_volunteer_id == first_volunteer_id else second_headers
            )
            assigned_volunteer_name = (
                "Approved Volunteer" if assigned_volunteer_id == first_volunteer_id else "Second Volunteer"
            )
            self.assertEqual(auto_assigned_request.json()["volunteer_name"], assigned_volunteer_name)
            self.assertEqual(auto_assigned_request.json()["help_topic"], "portal_navigation")
            self.assertEqual(auto_assigned_request.json()["preferred_language"], "en")
            chat_url = f"/api/v1/help-requests/{auto_assigned_request.json()['id']}/messages"
            self.assertEqual(
                self.client.get(chat_url, headers=self.headers).json()["items"],
                [],
            )
            chat_socket_url = f"/api/v1/help-requests/{auto_assigned_request.json()['id']}/chat"
            with self.client.websocket_connect(chat_socket_url) as unauthenticated_socket:
                unauthenticated_socket.send_json({"token": "invalid"})
                with self.assertRaises(WebSocketDisconnect):
                    unauthenticated_socket.receive_json()
            with self.client.websocket_connect(chat_socket_url) as chat_socket:
                chat_socket.send_json({"token": self.headers["Authorization"][7:]})
                ready_event = chat_socket.receive_json()
                self.assertEqual(ready_event["type"], "ready")
                self.assertEqual(ready_event["items"], [])
                citizen_message = self.client.post(
                    chat_url,
                    headers=self.headers,
                    json={"message": "Could you explain the first step?"},
                )
                self.assertEqual(citizen_message.status_code, 201)
                live_event = chat_socket.receive_json()
                self.assertEqual(live_event["type"], "message")
                self.assertEqual(live_event["item"]["id"], citizen_message.json()["id"])
                self.assertEqual(live_event["item"]["message"], "Could you explain the first step?")
            self.assertTrue(citizen_message.json()["created_at"].endswith("Z"))
            volunteer_chat = self.client.get(chat_url, headers=assigned_volunteer_headers)
            self.assertEqual(volunteer_chat.status_code, 200)
            self.assertEqual(volunteer_chat.json()["items"][0]["message"], "Could you explain the first step?")
            self.assertTrue(volunteer_chat.json()["items"][0]["created_at"].endswith("Z"))
            volunteer_message = self.client.post(
                chat_url,
                headers=assigned_volunteer_headers,
                json={"message": "Start by checking the official scheme portal."},
            )
            self.assertEqual(volunteer_message.status_code, 201)
            with main.connect_db() as db:
                db.execute(
                    "UPDATE help_requests SET status = 'open', claimed_by = NULL WHERE id = ?",
                    (help_request.json()["id"],),
                )
            queue = self.client.get("/api/v1/volunteer/help-requests", headers=volunteer_headers)
            self.assertEqual(queue.status_code, 200)
            assigned_queue = self.client.get(
                "/api/v1/volunteer/help-requests",
                headers=assigned_volunteer_headers,
            )
            assigned_task = next(
                item for item in assigned_queue.json()["items"]
                if item["id"] == auto_assigned_request.json()["id"]
            )
            self.assertEqual(assigned_task["status"], "claimed")
            self.assertEqual(assigned_task["help_topic"], "portal_navigation")
            self.assertEqual(assigned_task["preferred_language"], "en")
            self.assertEqual(assigned_task["citizen_email"], "demo@pahunch.in")
            self.assertTrue(assigned_task["citizen_name"])
            self.assertEqual(assigned_task["scheme_name"], created.json()["name"])
            self.assertEqual(assigned_task["message"], auto_assigned_request.json()["message"])
            outsider_registration = self.register_user(
                "request-outsider@example.com", "Request-Outsider-Test-1", "Request Outsider"
            )
            self.assertEqual(outsider_registration.status_code, 201)
            outsider_login = self.client.post(
                "/api/v1/auth/login",
                json={"email": "request-outsider@example.com", "password": "Request-Outsider-Test-1"},
            )
            self.assertEqual(outsider_login.status_code, 200)
            outsider_headers = {
                "Authorization": f"Bearer {outsider_login.json()['access_token']}"
            }
            self.assertEqual(self.client.get(chat_url, headers=outsider_headers).status_code, 404)
            feedback_url = f"/api/v1/help-requests/{auto_assigned_request.json()['id']}/feedback"
            self.assertEqual(
                self.client.post(
                    feedback_url,
                    headers=self.headers,
                    json={"rating": 5},
                ).status_code,
                409,
            )
            self.assertEqual(
                self.client.post(
                    f"/api/v1/volunteer/help-requests/{auto_assigned_request.json()['id']}/complete",
                    headers=assigned_volunteer_headers,
                ).json()["status"],
                "completed",
            )
            self.assertEqual(
                self.client.post(
                    feedback_url,
                    headers=outsider_headers,
                    json={"rating": 5, "comment": "Helpful guidance."},
                ).status_code,
                404,
            )
            feedback = self.client.post(
                feedback_url,
                headers=self.headers,
                json={"rating": 5, "comment": "Helpful guidance."},
            )
            self.assertEqual(feedback.status_code, 201)
            self.assertEqual(feedback.json()["feedback_rating"], 5)
            self.assertEqual(feedback.json()["feedback_comment"], "Helpful guidance.")
            self.assertEqual(
                self.client.post(
                    feedback_url,
                    headers=self.headers,
                    json={"rating": 4},
                ).status_code,
                409,
            )
            invalid_rating = self.client.post(
                f"/api/v1/help-requests/{help_request.json()['id']}/feedback",
                headers=self.headers,
                json={"rating": 6},
            )
            self.assertEqual(invalid_rating.status_code, 422)
            citizen_requests = self.client.get("/api/v1/help-requests", headers=self.headers)
            stored_request = next(
                item for item in citizen_requests.json()["items"]
                if item["id"] == auto_assigned_request.json()["id"]
            )
            self.assertEqual(stored_request["feedback_rating"], 5)
            self.assertEqual(self.client.get(chat_url, headers=self.headers).status_code, 200)
            self.assertEqual(
                self.client.post(
                    chat_url,
                    headers=self.headers,
                    json={"message": "This request should be read-only now."},
                ).status_code,
                409,
            )
            forbidden_delete = self.client.delete(
                f"/api/v1/help-requests/{auto_assigned_request.json()['id']}",
                headers=outsider_headers,
            )
            self.assertEqual(forbidden_delete.status_code, 404)
            deleted_request = self.client.delete(
                f"/api/v1/help-requests/{auto_assigned_request.json()['id']}",
                headers=self.headers,
            )
            self.assertEqual(deleted_request.status_code, 200)
            self.assertEqual(deleted_request.json()["status"], "deleted")
            remaining_requests = self.client.get("/api/v1/help-requests", headers=self.headers)
            self.assertNotIn(
                auto_assigned_request.json()["id"],
                {item["id"] for item in remaining_requests.json()["items"]},
            )
            volunteer_queue_after_delete = self.client.get(
                "/api/v1/volunteer/help-requests", headers=volunteer_headers
            )
            self.assertNotIn(
                auto_assigned_request.json()["id"],
                {item["id"] for item in volunteer_queue_after_delete.json()["items"]},
            )
            open_task = next(item for item in queue.json()["items"] if item["id"] == help_request.json()["id"])
            self.assertEqual(open_task["status"], "claimed")
            self.assertEqual(open_task["citizen_email"], "demo@pahunch.in")
            self.assertEqual(
                self.client.post(
                    f"/api/v1/volunteer/help-requests/{help_request.json()['id']}/complete",
                    headers=volunteer_headers,
                ).json()["status"],
                "completed",
            )
            removed = self.client.delete(
                f"/api/v1/admin/schemes/{created.json()['id']}",
                headers=admin_headers,
            )
            self.assertEqual(removed.status_code, 200)
            self.assertEqual(removed.json()["status"], "inactive")
            self.assertIn("message", removed.json())
            public_after_remove = self.client.get("/api/v1/schemes", headers=admin_headers)
            self.assertNotIn(created.json()["id"], {scheme["id"] for scheme in public_after_remove.json()["items"]})
            admin_after_remove = self.client.get("/api/v1/admin/schemes", headers=admin_headers)
            self.assertNotIn(created.json()["id"], {scheme["id"] for scheme in admin_after_remove.json()["items"]})
            inactive_schemes = self.client.get(
                "/api/v1/admin/schemes?status=inactive", headers=admin_headers
            )
            self.assertIn(created.json()["id"], {scheme["id"] for scheme in inactive_schemes.json()["items"]})

            national_approval = self.client.post(
                "/api/v1/admin/schemes/pmay-gramin/review",
                headers=admin_headers,
                json={"action": "approve", "notes": "Verified in test."},
            )
            self.assertEqual(national_approval.status_code, 200)
            self.assertEqual(national_approval.json()["catalog_source"], "national_catalog")
            disposable = self.client.post(
                "/api/v1/admin/schemes",
                headers=admin_headers,
                json={
                    "name": "Disposable Published Scheme",
                    "department": "Test Ministry",
                    "category": "Education",
                    "summary": "A separate test scheme with no historical references.",
                    "benefit": "Test benefit",
                    "documents": ["Student ID"],
                    "source_url": "https://example.gov.in/disposable",
                },
            )
            self.assertEqual(disposable.status_code, 201)
            self.client.post(
                f"/api/v1/admin/schemes/{disposable.json()['id']}/review",
                headers=admin_headers,
                json={"action": "publish", "notes": ""},
            )
            deleted = self.client.delete(
                f"/api/v1/admin/schemes/{disposable.json()['id']}", headers=admin_headers
            )
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(deleted.json()["status"], "inactive")
            admin_after_delete = self.client.get("/api/v1/admin/schemes", headers=admin_headers)
            self.assertNotIn(disposable.json()["id"], {scheme["id"] for scheme in admin_after_delete.json()["items"]})
            with main.connect_db() as db:
                db.execute("UPDATE users SET role = 'citizen' WHERE email = ?", ("demo@pahunch.in",))
            self.assertEqual(
                self.client.get("/api/v1/admin/profiles", headers=self.headers).status_code,
                403,
            )
        finally:
            with main.connect_db() as db:
                db.execute("UPDATE users SET role = 'citizen' WHERE email = ?", ("demo@pahunch.in",))
                db.execute(
                    "UPDATE schemes SET status = 'draft', approval_notes = 'Imported from official-source review; requires administrator approval before publication.' WHERE id = ?",
                    ("pmay-gramin",),
                )
            main._scheme_cache.clear()

    def test_admin_can_open_review_tools_without_a_complete_citizen_profile(self):
        email = "admin-without-profile@example.com"
        registered = self.register_user(
            email, "Admin-Profile-Test-1", "Review Admin"
        )
        self.assertEqual(registered.status_code, 201)
        with main.connect_db() as db:
            db.execute("UPDATE users SET role = 'admin' WHERE email = ?", (email,))
        try:
            login = self.client.post(
                "/api/v1/auth/login",
                json={"email": email, "password": "Admin-Profile-Test-1"},
            )
            self.assertEqual(login.status_code, 200)
            admin_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            me = self.client.get("/api/v1/auth/me", headers=admin_headers)
            self.assertEqual(me.json()["role"], "admin")
            self.assertIsNone(me.json()["profile"]["age"])
            self.assertEqual(self.client.get("/api/v1/admin/schemes", headers=admin_headers).status_code, 200)
        finally:
            with main.connect_db() as db:
                db.execute("DELETE FROM users WHERE email = ?", (email,))

    def test_scheme_edits_require_review_and_unverified_entries_stay_unverified(self):
        with main.connect_db() as db:
            db.execute("UPDATE users SET role = 'admin' WHERE email = ?", ("demo@pahunch.in",))
            original_sample_status = db.execute(
                "SELECT status FROM schemes WHERE id = 'pm-kisan'"
            ).fetchone()["status"]
        login = self.client.post(
            "/api/v1/auth/login",
            json={"email": "demo@pahunch.in", "password": "Pahunch123!"},
        )
        admin_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        payload = {
            "name": "Review Required Benefit",
            "department": "Test Department",
            "category": "Education",
            "summary": "A test entry requiring fresh review after edits.",
            "benefit": "Education assistance",
            "min_age": 18,
            "max_age": 30,
            "documents": ["Student ID"],
            "source_url": "https://example.gov.in/benefit",
            "eligibility_notes": "Confirm course-specific requirements.",
        }
        created_id = None
        try:
            invalid_source = self.client.post(
                "/api/v1/admin/schemes",
                headers=admin_headers,
                json={**payload, "source_url": "https://user:pass@example.gov.in/benefit"},
            )
            self.assertEqual(invalid_source.status_code, 422)
            invalid_date = self.client.post(
                "/api/v1/admin/schemes",
                headers=admin_headers,
                json={**payload, "deadline": "2026-99-99"},
            )
            self.assertEqual(invalid_date.status_code, 422)

            created = self.client.post(
                "/api/v1/admin/schemes", headers=admin_headers, json=payload
            )
            self.assertEqual(created.status_code, 201)
            created_id = created.json()["id"]
            self.assertEqual(created.json()["last_verified_at"], "")
            published = self.client.post(
                f"/api/v1/admin/schemes/{created_id}/review",
                headers=admin_headers,
                json={"action": "approve", "notes": "Checked official criteria."},
            )
            self.assertEqual(published.json()["status"], "published")
            self.assertEqual(
                published.json()["last_verified_at"],
                main.datetime.now(main.timezone.utc).date().isoformat(),
            )
            public = self.client.get("/api/v1/schemes?page_size=50", headers=admin_headers)
            scheme = next(item for item in public.json()["items"] if item["id"] == created_id)
            self.assertFalse(scheme["eligible"])
            self.assertEqual(scheme["eligibility_status"], "possibly_eligible")
            self.assertIn("Confirm course-specific requirements.", scheme["eligibility_reasons"])

            edited = self.client.put(
                f"/api/v1/admin/schemes/{created_id}",
                headers=admin_headers,
                json={**payload, "summary": "Updated criteria that must be reviewed again."},
            )
            self.assertEqual(edited.status_code, 200)
            self.assertEqual(edited.json()["status"], "draft")
            self.assertEqual(edited.json()["last_verified_at"], "")
            self.assertIsNone(edited.json()["approved_by"])
            public_after_edit = self.client.get(
                "/api/v1/schemes?page_size=50", headers=admin_headers
            )
            self.assertNotIn(
                created_id,
                {item["id"] for item in public_after_edit.json()["items"]},
            )

            with main.connect_db() as db:
                db.execute("UPDATE schemes SET status = 'draft' WHERE id = 'pm-kisan'")
            main.initialize_database()
            with main.connect_db() as db:
                persisted_sample_status = db.execute(
                    "SELECT status FROM schemes WHERE id = 'pm-kisan'"
                ).fetchone()["status"]
            self.assertEqual(persisted_sample_status, "draft")
        finally:
            with main.connect_db() as db:
                if created_id:
                    db.execute(
                        "DELETE FROM scheme_versions WHERE scheme_id = ?",
                        (created_id,),
                    )
                    db.execute(
                        "DELETE FROM scheme_approval_history WHERE scheme_id = ?",
                        (created_id,),
                    )
                    db.execute("DELETE FROM schemes WHERE id = ?", (created_id,))
                db.execute("UPDATE schemes SET status = ? WHERE id = 'pm-kisan'", (original_sample_status,))
                db.execute("UPDATE users SET role = 'citizen' WHERE email = ?", ("demo@pahunch.in",))
            main._scheme_cache.clear()

    def test_assistant_requires_consent_and_returns_confirmable_profile_updates(self):
        without_consent = self.client.post(
            "/api/v1/assistant/chat",
            headers=self.headers,
            json={"message": "My name is Viha and I am 31."},
        )
        self.assertEqual(without_consent.status_code, 428)

        model_reply = json.dumps({
            "reply": "I heard your name and age. Would you like volunteer help with a scheme form?",
            "profile_updates": {"full_name": "Viha", "age": 31},
            "offer_volunteer_help": True,
        })
        with patch.object(main, "SARVAM_API_KEY", "test-key"), patch(
            "backend.main.sarvam.chat_completion",
            return_value=model_reply,
        ) as chat_completion:
            response = self.client.post(
                "/api/v1/assistant/chat",
                headers=self.headers,
                json={
                    "message": "My name is Viha and I am 31.",
                    "language": "pa",
                    "conversation": [{"role": "user", "text": "I need help with a form."}],
                    "cloud_processing_consent": True,
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["profile_updates"], {"full_name": "Viha", "age": 31})
        self.assertTrue(response.json()["offer_volunteer_help"])
        self.assertEqual(response.json()["assistant_mode"], "Sarvam AI")
        self.assertEqual(chat_completion.call_args.args[0][-1]["content"], "My name is Viha and I am 31.")

        empty_updates_reply = json.dumps({
            "reply": "Hello! I can help you.",
            "profile_updates": [],
            "offer_volunteer_help": False,
        })
        with patch.object(main, "SARVAM_API_KEY", "test-key"), patch(
            "backend.main.sarvam.chat_completion",
            return_value=empty_updates_reply,
        ):
            empty_updates = self.client.post(
                "/api/v1/assistant/chat",
                headers=self.headers,
                json={
                    "message": "Hello",
                    "language": "en",
                    "cloud_processing_consent": True,
                },
            )
        self.assertEqual(empty_updates.status_code, 200)
        self.assertIsNone(empty_updates.json()["profile_updates"])

        with patch.object(main, "SARVAM_API_KEY", "test-key"), patch(
            "backend.main.sarvam.chat_completion",
            return_value="I can help you find a scheme.",
        ):
            plain_text_reply = self.client.post(
                "/api/v1/assistant/chat",
                headers=self.headers,
                json={
                    "message": "Hello",
                    "language": "en",
                    "cloud_processing_consent": True,
                },
            )
        self.assertEqual(plain_text_reply.status_code, 200)
        self.assertEqual(plain_text_reply.json()["reply"], "I can help you find a scheme.")
        self.assertIsNone(plain_text_reply.json()["profile_updates"])

        unsupported = self.client.post(
            "/api/v1/assistant/chat",
            headers=self.headers,
            json={"message": "Hello", "language": "fr", "cloud_processing_consent": True},
        )
        self.assertEqual(unsupported.status_code, 422)

    def test_profile_patch_saves_only_explicitly_confirmed_fields(self):
        registration = self.register_user(
            "voice-profile@example.com",
            "Voice-Profile-Test-1",
            "Original Name",
        )
        self.assertEqual(registration.status_code, 201)
        login = self.client.post(
            "/api/v1/auth/login",
            json={"email": "voice-profile@example.com", "password": "Voice-Profile-Test-1"},
        )
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        try:
            patched = self.client.patch(
                "/api/v1/profile",
                headers=headers,
                json={"full_name": "Viha", "age": 31},
            )
            self.assertEqual(patched.status_code, 200)
            self.assertEqual(patched.json()["full_name"], "Viha")
            self.assertEqual(patched.json()["profile"]["age"], 31)
            self.assertEqual(patched.json()["profile"]["state"], "")
            self.assertEqual(
                self.client.patch(
                    "/api/v1/profile",
                    headers=headers,
                    json={"age": 150},
                ).status_code,
                422,
            )
        finally:
            with main.connect_db() as db:
                db.execute("DELETE FROM users WHERE email = ?", ("voice-profile@example.com",))

    def test_speech_transcription_requires_consent_and_does_not_store_audio(self):
        no_consent = self.client.post(
            "/api/v1/assistant/transcribe?language=hi",
            headers={**self.headers, "Content-Type": "audio/webm"},
            content=b"fake audio",
        )
        self.assertEqual(no_consent.status_code, 428)
        with patch.object(main, "SARVAM_API_KEY", "test-key"), patch(
            "backend.main.sarvam.transcribe_audio",
            return_value="मेरा नाम विहा है और मेरी उम्र 31 साल है।",
        ) as transcribe_audio:
            response = self.client.post(
                "/api/v1/assistant/transcribe?language=hi&consent=true",
                headers={**self.headers, "Content-Type": "audio/webm;codecs=opus"},
                content=b"short recording",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["transcript"], "मेरा नाम विहा है और मेरी उम्र 31 साल है।")
        transcribe_audio.assert_called_once()

    def test_postgres_adapter_uses_postgres_placeholders_and_case_insensitive_search(self):
        class RecordingConnection:
            def execute(self, statement, parameters):
                return statement, parameters

        connection = main.DatabaseConnection(RecordingConnection(), postgres=True)
        statement, parameters = connection.execute(
            "SELECT * FROM schemes WHERE name LIKE ? AND category = ?",
            ("%health%", "Healthcare"),
        )
        self.assertEqual(statement, "SELECT * FROM schemes WHERE name ILIKE %s AND category = %s")
        self.assertEqual(parameters, ("%health%", "Healthcare"))

    def test_hosted_database_refuses_development_jwt_secret(self):
        database_url, jwt_secret = main.DATABASE_URL, main.JWT_SECRET
        try:
            main.DATABASE_URL = "postgresql://unreachable/test"
            main.JWT_SECRET = "development-only-change-me"
            with self.assertRaisesRegex(RuntimeError, "PAHUNCH_JWT_SECRET"):
                main.initialize_database()
        finally:
            main.DATABASE_URL, main.JWT_SECRET = database_url, jwt_secret


if __name__ == "__main__":
    unittest.main()
