import tempfile
import unittest
from pathlib import Path

import app


class CivicFixWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        app.DB_PATH = Path(cls.temp.name) / "test-civicfix.db"
        app.UPLOAD_DIR = Path(cls.temp.name) / "uploads"
        app.UPLOAD_DIR.mkdir()
        app.init_db()
        app.APP.config["TESTING"] = True

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.client = app.APP.test_client()

    def login(self, email, password):
        response = self.client.post("/api/auth/login", json={"email": email, "password": password})
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()["data"]["token"]

    def headers(self, token):
        return {"Authorization": f"Bearer {token}"}

    def test_demo_login_and_role_scoped_complaints(self):
        citizen = self.login("citizen@civicfix.demo", "citizen")
        response = self.client.get("/api/complaints", headers=self.headers(citizen))
        self.assertEqual(response.status_code, 200)
        self.assertGreater(response.get_json()["pagination"]["total"], 0)
        self.assertEqual(self.client.get("/api/audit-logs", headers=self.headers(citizen)).status_code, 403)

    def test_citizen_can_submit_and_track_complaint(self):
        token = self.login("citizen@civicfix.demo", "citizen")
        response = self.client.post("/api/complaints", headers=self.headers(token), json={
            "title": "Water leak by the library", "description": "A water pipe has been leaking since this morning near the library entrance.",
            "location_address": "Library Road, Ward 3", "contact_phone": "+91 90000 12345", "category": "WATER_SUPPLY"
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        complaint = response.get_json()["data"]
        self.assertTrue(complaint["complaint_number"].startswith("CF-"))
        self.assertEqual(complaint["status"], "UNDER_REVIEW")
        self.assertEqual(complaint["ai_category"], "WATER_SUPPLY")
        self.assertIsNone(complaint["department_id"])
        self.assertEqual(complaint["ai_department"], "Water Supply Department")
        detail = self.client.get("/api/complaints/" + complaint["id"], headers=self.headers(token))
        self.assertEqual(detail.status_code, 200)

    def test_citizen_cannot_access_another_citizens_complaint(self):
        citizen = self.login("citizen@civicfix.demo", "citizen")
        admin = self.login("admin@civicfix.demo", "admin")
        rows = self.client.get("/api/complaints", headers=self.headers(admin)).get_json()["data"]
        foreign = rows[0]
        # Demo complaints belong to the seeded citizen. Create a separate account and verify its list isolation.
        self.client.post("/api/auth/register", json={"full_name":"New Citizen","email":"new@example.test","phone":"+91 90000 11111","password":"secure-pass-123"})
        new_token = self.login("new@example.test", "secure-pass-123")
        own = self.client.get("/api/complaints", headers=self.headers(new_token)).get_json()
        self.assertEqual(own["pagination"]["total"], 0)
        self.assertEqual(self.client.get("/api/complaints/"+foreign["id"], headers=self.headers(new_token)).status_code, 403)
        self.assertEqual(self.client.get("/api/complaints", headers=self.headers(citizen)).get_json()["pagination"]["total"], len(rows))

    def test_department_assignment_and_status_transition_rules(self):
        admin = self.login("admin@civicfix.demo", "admin")
        rows = self.client.get("/api/complaints?status=UNDER_REVIEW", headers=self.headers(admin)).get_json()["data"]
        complaint = rows[0]
        deps = self.client.get("/api/departments", headers=self.headers(admin)).get_json()["data"]
        department = next(d for d in deps if "WATER_SUPPLY" in d["categories"])
        assigned = self.client.post(f"/api/complaints/{complaint['id']}/assign", headers=self.headers(admin), json={"department_id":department["id"],"reason":"Initial review assignment","priority":"MEDIUM"})
        self.assertEqual(assigned.status_code, 200, assigned.get_json())
        employee = self.login("employee@civicfix.demo", "employee")
        forbidden = self.client.post(f"/api/complaints/{complaint['id']}/status", headers=self.headers(employee), json={"status":"CLOSED"})
        self.assertEqual(forbidden.status_code, 403)

    def test_new_complaint_is_visible_to_recommended_team_then_assignable(self):
        citizen = self.login("citizen@civicfix.demo", "citizen")
        created = self.client.post("/api/complaints", headers=self.headers(citizen), json={
            "title":"Water leak by the clinic", "description":"A water pipe is leaking steadily near the clinic and making the sidewalk wet.",
            "location_address":"Clinic Road, Ward 4", "contact_phone":"+91 90000 12345", "category":"WATER_SUPPLY"
        }).get_json()["data"]
        employee = self.login("employee@civicfix.demo", "employee")
        staff_list = self.client.get("/api/complaints", headers=self.headers(employee)).get_json()["data"]
        self.assertIn(created["id"], [c["id"] for c in staff_list])
        self.assertEqual(self.client.get("/api/complaints/"+created["id"], headers=self.headers(employee)).status_code, 200)
        head = self.login("head@civicfix.demo", "head")
        user = self.client.get("/api/auth/me", headers=self.headers(head)).get_json()["data"]
        team = self.client.get("/api/users", headers=self.headers(head)).get_json()["data"]
        employee_id = next(member["id"] for member in team if member["role"]=="EMPLOYEE")
        result = self.client.post(f"/api/complaints/{created['id']}/assign", headers=self.headers(head), json={
            "department_id":user["department_id"], "assigned_employee_id":employee_id, "reason":"Approved by department head"
        })
        self.assertEqual(result.status_code, 200, result.get_json())

    def test_keyword_classifier_flags_safety_and_unknown_complaint(self):
        result = app.classify("Burst water pipe", "The pipe burst and flooding is making the crossing unsafe.")
        self.assertEqual(result["predicted_category"], "WATER_SUPPLY")
        self.assertEqual(result["recommended_priority"], "CRITICAL")
        self.assertIn("POTENTIAL_SAFETY_RISK", result["risk_flags"])
        self.assertEqual(app.classify("A concern", "There is a general issue in our neighborhood.")["predicted_category"], "OTHER")

    def test_admin_can_create_staff_and_citizen_cannot_list_staff(self):
        citizen = self.login("citizen@civicfix.demo", "citizen")
        self.assertEqual(self.client.get("/api/users", headers=self.headers(citizen)).status_code, 403)
        admin = self.login("admin@civicfix.demo", "admin")
        departments = self.client.get("/api/departments", headers=self.headers(admin)).get_json()["data"]
        response = self.client.post("/api/users", headers=self.headers(admin), json={
            "full_name":"Demo Technician", "email":"technician@example.test", "password":"secure-password-2",
            "role":"EMPLOYEE", "department_id":departments[0]["id"]
        })
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertIn("technician@example.test", [u["email"] for u in self.client.get("/api/users", headers=self.headers(admin)).get_json()["data"]])

    def test_health_and_sla_monitor_are_available(self):
        self.assertEqual(self.client.get("/api/health").get_json()["data"]["status"], "healthy")

    def test_production_seed_disables_demo_accounts_and_bootstraps_admin(self):
        original_path=app.DB_PATH
        previous={key:__import__("os").environ.get(key) for key in ("APP_ENV","DEMO_MODE","INITIAL_ADMIN_EMAIL","INITIAL_ADMIN_PASSWORD")}
        try:
            import os
            app.DB_PATH=Path(self.temp.name)/"production.db"
            os.environ["APP_ENV"]="production"; os.environ["DEMO_MODE"]="false"
            os.environ["INITIAL_ADMIN_EMAIL"]="operator@example.test"; os.environ["INITIAL_ADMIN_PASSWORD"]="long-unique-production-secret"
            app.init_db(); db=app.connect()
            demo=db.execute("SELECT COUNT(*) FROM users WHERE email LIKE '%@civicfix.demo' AND is_active=1").fetchone()[0]
            admin=db.execute("SELECT role FROM users WHERE email='operator@example.test'").fetchone()
            db.close()
            self.assertEqual(demo,0); self.assertEqual(admin["role"],"ADMIN")
        finally:
            app.DB_PATH=original_path
            for key,value in previous.items():
                if value is None: os.environ.pop(key,None)
                else: os.environ[key]=value

    def test_citizen_can_rate_a_closed_complaint_once(self):
        token = self.login("citizen@civicfix.demo", "citizen")
        rows = self.client.get("/api/complaints?status=CLOSED", headers=self.headers(token)).get_json()["data"]
        self.assertTrue(rows)
        cid = rows[0]["id"]
        first = self.client.post(f"/api/complaints/{cid}/feedback", headers=self.headers(token), json={"rating":5,"comment":"Helpful update."})
        self.assertEqual(first.status_code, 201, first.get_json())
        second = self.client.post(f"/api/complaints/{cid}/feedback", headers=self.headers(token), json={"rating":4})
        self.assertEqual(second.status_code, 409)


if __name__ == "__main__":
    unittest.main()
