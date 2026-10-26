import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import main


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
        response = self.client.post(
            "/api/v1/auth/login",
            json={"email": "demo@pahunch.in", "password": "Pahunch123!"},
        )
        self.assertEqual(response.status_code, 200)
        self.headers = {"Authorization": f"Bearer {response.json()['access_token']}"}

    def test_protected_routes_require_authentication(self):
        response = self.client.get("/api/v1/schemes")
        self.assertEqual(response.status_code, 401)

    def register_unverified(self, email, password, full_name):
        sent = {}
        with (
            patch.object(main, "SMTP_EMAIL", "pahunch-test@gmail.com"),
            patch.object(main, "SMTP_APP_PASSWORD", "test-app-password"),
            patch.object(
                main,
                "send_verification_email",
                side_effect=lambda _email, _name, token: sent.update(token=token),
            ),
        ):
            response = self.client.post(
                "/api/v1/auth/register",
                json={"email": email, "password": password, "full_name": full_name},
            )
        return response, sent.get("token")

    def test_registration_requires_configured_email_and_valid_address(self):
        with patch.object(main, "SMTP_EMAIL", ""), patch.object(main, "SMTP_APP_PASSWORD", ""):
            unavailable = self.client.post(
                "/api/v1/auth/register",
                json={
                    "email": "valid@example.com",
                    "password": "A-secure-demo-pass",
                    "full_name": "Valid Address",
                },
            )
        self.assertEqual(unavailable.status_code, 503)
        malformed = self.client.post(
            "/api/v1/auth/register",
            json={
                "email": "not-an-email",
                "password": "A-secure-demo-pass",
                "full_name": "Invalid Address",
            },
        )
        self.assertEqual(malformed.status_code, 422)

    def test_translation_api_serves_supported_catalogs_and_rejects_unknown_languages(self):
        hindi = self.client.get("/api/v1/translations/hi")
        self.assertEqual(hindi.status_code, 200)
        self.assertEqual(hindi.json()["ui"]["Sign in"], "साइन इन")
        self.assertEqual(hindi.json()["ui"]["Seasonal; check official site"], "मौसमी; आधिकारिक वेबसाइट देखें")
        self.assertIn("pm-kisan", hindi.json()["schemes"])

        punjabi = self.client.get("/api/v1/translations/pa")
        self.assertEqual(punjabi.status_code, 200)
        self.assertEqual(punjabi.json()["ui"]["Overview"], "ਸੰਖੇਪ")
        self.assertEqual(punjabi.json()["ui"]["Application window"], "ਅਰਜ਼ੀ ਦੀ ਮਿਆਦ")
        self.assertEqual(punjabi.json()["ui"]["Sign out"], "ਸਾਈਨ ਆਉਟ")

        himachali = self.client.get("/api/v1/translations/him")
        self.assertEqual(himachali.status_code, 200)
        self.assertEqual(himachali.json()["ui"]["Overview"], "अवलोकन")
        self.assertEqual(himachali.json()["ui"]["Open now"], "अभी आवेदन खुले हैं")

        self.assertEqual(self.client.get("/api/v1/translations/unknown").status_code, 404)

    def test_schemes_are_searchable_and_eligibility_is_profile_based(self):
        response = self.client.get("/api/v1/schemes?q=health", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 1)
        self.assertEqual(response.json()["items"][0]["id"], "ayushman-bharat")
        self.assertTrue(response.json()["items"][0]["eligible"])

    def test_national_catalog_is_seeded_idempotently_as_review_drafts(self):
        catalog = json.loads((main.BASE_DIR / "national_schemes.json").read_text(encoding="utf-8"))
        expected_ids = {scheme["id"] for scheme in catalog}
        with main.connect_db() as db:
            rows = db.execute(
                "SELECT id, status, is_sample_data, application_status, catalog_source FROM schemes WHERE id IN (" +
                ", ".join("?" for _ in expected_ids) + ")",
                tuple(expected_ids),
            ).fetchall()
        self.assertEqual({row["id"] for row in rows}, expected_ids)
        self.assertTrue(all(row["status"] == "draft" for row in rows))
        self.assertTrue(all(not row["is_sample_data"] for row in rows))
        self.assertTrue(all(row["application_status"] != "open" for row in rows))
        self.assertTrue(all(row["catalog_source"] == "national_catalog" for row in rows))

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
        response, verification_token = self.register_unverified(
            "new-citizen@example.com", "A-secure-demo-pass", "New Citizen"
        )
        self.assertEqual(response.status_code, 201)
        self.assertIn("verify your address", response.json()["message"])
        denied = self.client.post(
            "/api/v1/auth/login",
            json={"email": "new-citizen@example.com", "password": "A-secure-demo-pass"},
        )
        self.assertEqual(denied.status_code, 403)
        verified = self.client.post(
            "/api/v1/auth/verify-email", json={"token": verification_token}
        )
        self.assertEqual(verified.status_code, 200)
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
        help_request = self.client.post(
            "/api/v1/help-requests",
            headers=new_headers,
            json={
                "scheme_id": "pm-kisan",
                "message": "Please explain the official application steps.",
                "contact_consent": True,
            },
        )
        self.assertEqual(help_request.status_code, 201)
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

    def test_email_verification_rejects_invalid_and_expired_tokens(self):
        response, verification_token = self.register_unverified(
            "expired-citizen@example.com", "A-secure-demo-pass", "Expired Citizen"
        )
        self.assertEqual(response.status_code, 201)
        invalid = self.client.post(
            "/api/v1/auth/verify-email", json={"token": "x" * 40}
        )
        self.assertEqual(invalid.status_code, 400)
        token_hash = main.hashlib.sha256(verification_token.encode()).hexdigest()
        with main.connect_db() as db:
            db.execute(
                "UPDATE email_verification_tokens SET expires_at = ? WHERE token_hash = ?",
                ("2000-01-01T00:00:00", token_hash),
            )
        expired = self.client.post(
            "/api/v1/auth/verify-email", json={"token": verification_token}
        )
        self.assertEqual(expired.status_code, 400)
        denied = self.client.post(
            "/api/v1/auth/login",
            json={"email": "expired-citizen@example.com", "password": "A-secure-demo-pass"},
        )
        self.assertEqual(denied.status_code, 403)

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
                    "message": "Please help me understand how to prepare my application.",
                    "contact_consent": True,
                },
            )
            self.assertEqual(help_request.status_code, 201)
            self.assertEqual(help_request.json()["status"], "open")

            volunteer_email = "approved-volunteer@example.com"
            volunteer_registration, volunteer_token = self.register_unverified(
                volunteer_email, "Volunteer-Access-Test-1", "Approved Volunteer"
            )
            self.assertEqual(volunteer_registration.status_code, 201)
            self.assertEqual(
                self.client.post("/api/v1/auth/verify-email", json={"token": volunteer_token}).status_code,
                200,
            )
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
            auto_assigned_request = self.client.post(
                "/api/v1/help-requests",
                headers=self.headers,
                json={
                    "scheme_id": created.json()["id"],
                    "message": "Please connect me with someone who can guide my application.",
                    "contact_consent": True,
                },
            )
            self.assertEqual(auto_assigned_request.status_code, 201)
            self.assertEqual(auto_assigned_request.json()["status"], "claimed")
            self.assertEqual(auto_assigned_request.json()["volunteer_name"], "Approved Volunteer")
            self.assertEqual(
                self.client.get(
                    f"/api/v1/help-requests/{auto_assigned_request.json()['id']}/messages",
                    headers=self.headers,
                ).status_code,
                404,
            )
            with main.connect_db() as db:
                db.execute(
                    "UPDATE help_requests SET status = 'open', claimed_by = NULL WHERE id = ?",
                    (help_request.json()["id"],),
                )
            queue = self.client.get("/api/v1/volunteer/help-requests", headers=volunteer_headers)
            self.assertEqual(queue.status_code, 200)
            assigned_task = next(
                item for item in queue.json()["items"]
                if item["id"] == auto_assigned_request.json()["id"]
            )
            self.assertEqual(assigned_task["status"], "claimed")
            self.assertEqual(assigned_task["citizen_email"], "demo@pahunch.in")
            self.assertTrue(assigned_task["citizen_name"])
            self.assertEqual(assigned_task["scheme_name"], created.json()["name"])
            self.assertEqual(assigned_task["message"], auto_assigned_request.json()["message"])
            outsider_registration, outsider_token = self.register_unverified(
                "request-outsider@example.com", "Request-Outsider-Test-1", "Request Outsider"
            )
            self.assertEqual(outsider_registration.status_code, 201)
            self.assertEqual(
                self.client.post(
                    "/api/v1/auth/verify-email", json={"token": outsider_token}
                ).status_code,
                200,
            )
            outsider_login = self.client.post(
                "/api/v1/auth/login",
                json={"email": "request-outsider@example.com", "password": "Request-Outsider-Test-1"},
            )
            self.assertEqual(outsider_login.status_code, 200)
            outsider_headers = {
                "Authorization": f"Bearer {outsider_login.json()['access_token']}"
            }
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
        registered, verification_token = self.register_unverified(
            email, "Admin-Profile-Test-1", "Review Admin"
        )
        self.assertEqual(registered.status_code, 201)
        self.assertEqual(
            self.client.post("/api/v1/auth/verify-email", json={"token": verification_token}).status_code,
            200,
        )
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

    def test_assistant_returns_transparent_guidance(self):
        response = self.client.post(
            "/api/v1/assistant/chat",
            headers=self.headers,
            json={"message": "Which schemes might I be eligible for?"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["assistant_mode"], "rules-based demo")
        self.assertTrue(response.json()["scheme_ids"])
        scheme_guidance = self.client.post(
            "/api/v1/assistant/chat",
            headers=self.headers,
            json={"message": "Tell me about PM-KISAN"},
        )
        self.assertEqual(scheme_guidance.status_code, 200)
        self.assertIn("https://pmkisan.gov.in/", scheme_guidance.json()["reply"])

        punjabi = self.client.post(
            "/api/v1/assistant/chat",
            headers=self.headers,
            json={"message": "ਮੇਰੇ ਲਈ ਯੋਗ ਯੋਜਨਾਵਾਂ ਕਿਹੜੀਆਂ ਹਨ?", "language": "pa"},
        )
        self.assertEqual(punjabi.status_code, 200)
        self.assertIn("ਤੁਹਾਡੀ ਪ੍ਰੋਫਾਈਲ", punjabi.json()["reply"])

        himachali = self.client.post(
            "/api/v1/assistant/chat",
            headers=self.headers,
            json={"message": "मेरे लिए पात्र योजनाएँ कौन सी हैं?", "language": "him"},
        )
        self.assertEqual(himachali.status_code, 200)
        self.assertIn("आपकी जानकारी के हिसाब से", himachali.json()["reply"])

        unsupported = self.client.post(
            "/api/v1/assistant/chat",
            headers=self.headers,
            json={"message": "Hello", "language": "fr"},
        )
        self.assertEqual(unsupported.status_code, 422)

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
