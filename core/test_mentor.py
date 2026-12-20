"""Run from core/: python -m unittest -v test_mentor (temporary SQLite only)."""
import atexit
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from unittest.mock import patch

# Configure before importing app/db/security; never connect to a deployment database.
_IMPORT_DB = tempfile.TemporaryDirectory(prefix="jalurbelajar-core-import-")
atexit.register(_IMPORT_DB.cleanup)
os.environ["DATABASE_URL"] = f"sqlite:///{_IMPORT_DB.name}/import.sqlite"
os.environ["JWT_SECRET"] = "isolated-mentor-tests-secret-not-for-deployment"
os.environ["ROOT_PATH"] = ""

import jwt
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app import main, models
from app.db import get_db
from app.security import JWT_ALGORITHM, JWT_SECRET


class MentorTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(tempfile.TemporaryDirectory(prefix="jalurbelajar-core-test-"))
        self.engine = create_engine(f"sqlite:///{directory}/test.sqlite", connect_args={"check_same_thread": False})
        self.stack.callback(self.engine.dispose)
        self.sessions = sessionmaker(bind=self.engine, autoflush=False)
        self.stack.enter_context(patch.object(main, "engine", self.engine))
        self.stack.enter_context(patch.object(main, "SessionLocal", self.sessions))

        def test_db():
            with self.sessions() as db:
                yield db

        main.app.dependency_overrides[get_db] = test_db
        self.stack.callback(main.app.dependency_overrides.pop, get_db, None)
        self.client_stack = self.stack.enter_context(ExitStack())
        self.client = self.client_stack.enter_context(TestClient(main.app))

    def register(self, name="Mentor One", email="mentor1@example.com", mentor=True):
        path = "/auth/mentor/register" if mentor else "/auth/register"
        response = self.client.post(path, json={"name": name, "email": email, "password": "correct-password"})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def login(self, email="mentor1@example.com", mentor=True):
        path = "/auth/mentor/login" if mentor else "/auth/login"
        response = self.client.post(path, json={"email": email, "password": "correct-password"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def mentor(self, email="mentor1@example.com", name="Mentor One"):
        self.register(name=name, email=email)
        token = self.login(email)["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def payload(self, **changes):
        return {"name": "Ruang Belajar", "address": "Jalan Belajar 12", "latitude": -6.9,
                "longitude": 107.6, **changes}

    def create(self, headers, **changes):
        response = self.client.post("/mentor/locations", headers=headers, json=self.payload(**changes))
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_registration_login_and_existing_student_auth(self):
        mentor = self.register(name="  Mentor One  ", email="  MENTOR1@EXAMPLE.COM  ")
        self.assertEqual((mentor["name"], mentor["email"], mentor["role"]),
                         ("Mentor One", "mentor1@example.com", "mentor"))
        token = self.login()["access_token"]
        claims = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        self.assertNotIn("role", claims)
        self.assertEqual(self.client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).json(), mentor)
        self.assertEqual(self.login(mentor=False)["user"]["role"], "mentor")
        student = self.register(name="Student", email="student@example.com", mentor=False)
        self.assertEqual(student["role"], "student")
        self.assertEqual(self.login("student@example.com", mentor=False)["user"], student)
        self.assertEqual(self.client.post("/auth/mentor/login", json={"email": student["email"], "password": "correct-password"}).status_code, 403)
        for path in ("/auth/login", "/auth/mentor/login"):
            self.assertEqual(self.client.post(path, json={"email": mentor["email"], "password": "wrong"}).status_code, 401)
        with self.sessions() as db:
            user = db.get(models.User, mentor["id"])
            self.assertTrue(user.password_hash.startswith("scrypt$"))
            self.assertNotIn("correct-password", user.password_hash)

    def test_role_inputs_and_signed_role_claim_cannot_promote_student(self):
        for path in ("/auth/register", "/auth/mentor/register"):
            self.assertEqual(self.client.post(path, json={"name": "Student", "email": "role@example.com", "password": "password", "role": "mentor"}).status_code, 422)
        student = self.register(email="student@example.com", mentor=False)
        for path in ("/auth/login", "/auth/mentor/login"):
            self.assertEqual(self.client.post(path, json={"email": student["email"], "password": "correct-password", "role": "mentor"}).status_code, 422)
        token = jwt.encode({"sub": str(student["id"]), "role": "mentor"}, JWT_SECRET, algorithm=JWT_ALGORITHM)
        headers = {"Authorization": f"Bearer {token}"}
        self.assertEqual(self.client.get("/auth/me", headers=headers).json()["role"], "student")
        self.assertEqual(self.client.post("/mentor/locations", headers=headers, json=self.payload()).status_code, 403)

    def test_duplicate_email_is_atomic_and_never_promotes_existing_user(self):
        student = self.register(email="student@example.com", mentor=False)
        for path in ("/auth/mentor/register", "/auth/register"):
            self.assertEqual(self.client.post(path, json={"name": "Other", "email": " STUDENT@EXAMPLE.COM ", "password": "password"}).status_code, 409)
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(models.User)), 1)
            self.assertEqual(db.scalar(select(func.count()).select_from(models.MentorProfile)), 0)
        self.assertEqual(self.login(student["email"], mentor=False)["user"]["role"], "student")
        mentor = self.register()
        self.assertEqual(self.client.post("/auth/mentor/register", json={"name": "Again", "email": mentor["email"], "password": "password"}).status_code, 409)
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(models.User)), 2)
            self.assertEqual(db.scalar(select(func.count()).select_from(models.MentorProfile)), 1)

    def test_mentor_endpoints_reject_anonymous_student_and_api_key(self):
        mentor = self.mentor()
        location = self.create(mentor)
        self.register(email="student@example.com", mentor=False)
        student = {"Authorization": "Bearer " + self.login("student@example.com", mentor=False)["access_token"]}
        methods = (("get", "/mentor/locations", None), ("post", "/mentor/locations", self.payload()),
                   ("put", f"/mentor/locations/{location['id']}", self.payload()),
                   ("delete", f"/mentor/locations/{location['id']}", None))
        for headers, status in (({}, 401), (student, 403), ({"X-Gateway-Auth": "key"}, 403),
                                ({"X-API-Key": "untrusted"}, 401), ({"Authorization": "Bearer invalid"}, 401)):
            for method, path, body in methods:
                with self.subTest(headers=headers, method=method):
                    response = self.client.request(method, path, headers=headers, **({"json": body} if body else {}))
                    self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(self.client.get("/auth/me", headers={"X-Gateway-Auth": "key"}).status_code, 403)

    def test_two_mentors_cannot_edit_delete_or_list_each_others_locations(self):
        first = self.mentor()
        second = self.mentor("mentor2@example.com", "Mentor Two")
        a = self.create(first)
        b = self.create(second)
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(a["mentor_name"], "Mentor One")
        self.assertEqual(b["mentor_name"], "Mentor Two")
        for owner, other in ((first, b), (second, a)):
            self.assertEqual(self.client.put(f"/mentor/locations/{other['id']}", headers=owner, json=self.payload(name="Hijacked", published=True)).status_code, 404)
            self.assertEqual(self.client.delete(f"/mentor/locations/{other['id']}", headers=owner).status_code, 404)
        self.assertEqual(self.client.get("/mentor/locations", headers=first).json()["items"], [a])
        self.assertEqual(self.client.get("/mentor/locations", headers=second).json()["items"], [b])

    def test_publish_unpublish_delete_and_public_privacy(self):
        headers = self.mentor()
        location = self.create(headers)
        location_id = location["id"]
        self.assertGreaterEqual(location_id, 1_000_000)
        self.assertEqual(location["branch_id"], location_id)
        self.assertEqual(location["place_id"], f"jalurbelajar-branch-{location_id}")
        self.assertFalse(location["published"])
        self.assertFalse(location["booking_available"])
        self.assertEqual(location["description"], "")
        self.assertEqual(self.client.get("/mentor-locations").json(), {"items": [], "total": 0})
        self.assertEqual(self.client.get(f"/mentor-locations/{location_id}").status_code, 404)
        published = self.client.put(f"/mentor/locations/{location_id}", headers=headers,
                                    json=self.payload(published=True, description="Belajar bersama")).json()
        self.assertEqual(self.client.get("/mentor-locations").json(), {"items": [published], "total": 1})
        public = self.client.get(f"/mentor-locations/{location_id}").json()
        self.assertEqual(public, published)
        self.assertEqual(public["data_source"], "mentor")
        self.assertFalse(public["demo_data"])
        self.assertTrue(public["booking_available"])
        self.assertIn("belum diverifikasi", public["note"])
        for private in ("email", "password", "password_hash", "mentor_id", "user_id"):
            self.assertNotIn(private, public)
        self.assertEqual(self.client.put(f"/mentor/locations/{location_id}", headers=headers, json=self.payload()).status_code, 200)
        self.assertEqual(self.client.get(f"/mentor-locations/{location_id}").status_code, 404)
        self.client.put(f"/mentor/locations/{location_id}", headers=headers, json=self.payload(published=True))
        deleted = self.client.delete(f"/mentor/locations/{location_id}", headers=headers)
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(deleted.content, b"")
        self.assertEqual(self.client.get(f"/mentor-locations/{location_id}").status_code, 404)
        self.assertEqual(self.client.get("/mentor-locations").json()["items"], [])
        self.assertEqual(self.client.get("/mentor/locations", headers=headers).json()["total"], 0)

    def test_coordinate_boundaries_stripping_and_invalid_location_inputs(self):
        headers = self.mentor()
        for latitude, longitude in ((-90, -180), (90, 180), (0, 0)):
            location = self.create(headers, name="  Ruang  ", address="  Jalan  ", latitude=latitude, longitude=longitude)
            self.assertEqual((location["name"], location["address"]), ("Ruang", "Jalan"))
        invalid = ({"name": " \t\n"}, {"address": "  "}, {"name": "x" * 121}, {"address": "x" * 501},
                   {"description": "x" * 2001}, {"latitude": 90.001}, {"latitude": -90.001},
                   {"longitude": 180.001}, {"longitude": -180.001}, {"published": "true"},
                   {"mentor_name": "Impersonated"}, {"mentor_id": 99}, {"owner": 99}, {"id": 1},
                   {"role": "mentor"}, {"data_source": "demo"})
        location_id = self.client.get("/mentor/locations", headers=headers).json()["items"][0]["id"]
        for changes in invalid:
            for method, path in (("post", "/mentor/locations"), ("put", f"/mentor/locations/{location_id}")):
                with self.subTest(changes=changes, method=method):
                    self.assertEqual(self.client.request(method, path, headers=headers, json=self.payload(**changes)).status_code, 422)
        for field in ("latitude", "longitude"):
            for value in (float("nan"), float("inf"), float("-inf"), "NaN", "Infinity", "-Infinity"):
                with self.subTest(field=field, value=value):
                    response = self.client.post("/mentor/locations", headers={**headers, "Content-Type": "application/json"},
                                                content=json.dumps(self.payload(**{field: value})))
                    self.assertEqual(response.status_code, 422, response.text)

    def test_registration_name_is_nonblank_and_bounded(self):
        for path in ("/auth/register", "/auth/mentor/register"):
            for name in ("", " \t\n", "x" * 61):
                self.assertEqual(self.client.post(path, json={"name": name, "email": "bad@example.com", "password": "password"}).status_code, 422)

    def test_reopen_preserves_users_locations_quizzes_and_deletions(self):
        headers = self.mentor()
        saved = self.create(headers, published=True)
        deleted = self.create(headers, published=True)
        self.client.delete(f"/mentor/locations/{deleted['id']}", headers=headers)
        self.client_stack.close()
        self.engine.dispose()
        with TestClient(main.app) as reopened:
            self.assertEqual(reopened.get(f"/mentor-locations/{saved['id']}").json(), saved)
            self.assertEqual(reopened.get(f"/mentor-locations/{deleted['id']}").status_code, 404)
            self.assertEqual(reopened.get("/auth/me", headers=headers).json()["role"], "mentor")
            self.assertEqual(reopened.get("/modules", headers=headers).status_code, 200)
            created = reopened.post("/mentor/locations", headers=headers, json=self.payload()).json()
            self.assertNotEqual(created["id"], deleted["id"])

    def test_existing_module_quiz_progress_and_api_key_contract(self):
        self.register(email="student@example.com", mentor=False)
        headers = {"Authorization": "Bearer " + self.login("student@example.com", mentor=False)["access_token"]}
        self.assertEqual(self.client.get("/modules").status_code, 401)
        modules = self.client.get("/modules?topic=python", headers=headers).json()
        self.assertTrue(any(module["title"] == "Variabel dan Tipe Data" for module in modules))
        quiz = self.client.get(f"/modules/{modules[0]['id']}/quiz", headers=headers).json()
        self.assertNotIn("answer_index", quiz["questions"][0])
        answers = [{"question_id": q["id"], "answer_index": answer} for q, answer in zip(quiz["questions"], (1, 0, 2))]
        result = self.client.post(f"/quizzes/{quiz['id']}/submit", headers=headers, json={"answers": answers})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual((result.json()["score"], result.json()["percentage"], result.json()["passed"]), (3, 100, True))
        progress = self.client.get("/students/me/progress", headers=headers).json()
        self.assertIn(modules[0]["id"], progress["completed_modules"])
        self.assertEqual(self.client.get("/students/someone-else/progress", headers=headers).status_code, 403)
        self.assertEqual(self.client.post(f"/quizzes/{quiz['id']}/submit", headers=headers, json={"student_id": "someone-else", "answers": answers}).status_code, 403)
        recommendations = self.client.get("/recommendations?topic=python", headers=headers).json()
        self.assertNotIn(modules[0]["id"], [item["module"]["id"] for item in recommendations])
        key = {"X-Gateway-Auth": "key"}
        self.assertEqual(self.client.get("/modules", headers=key).status_code, 200)
        self.assertEqual(self.client.post(f"/quizzes/{quiz['id']}/submit", headers=key, json={"answers": answers}).status_code, 422)
        response = self.client.post(f"/quizzes/{quiz['id']}/submit", headers=key, json={"student_id": "legacy-student", "answers": answers})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["student_id"], "legacy-student")


if __name__ == "__main__":
    unittest.main()
