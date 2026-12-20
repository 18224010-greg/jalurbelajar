"""Run from core/: python -m unittest -v test_mentor test_registrations (temporary SQLite only)."""
import unittest

import test_mentor as fixture
from sqlalchemy import func, select

from app import main, models


class RegistrationTests(unittest.TestCase):
    setUp = fixture.MentorTests.setUp
    register = fixture.MentorTests.register
    login = fixture.MentorTests.login
    mentor = fixture.MentorTests.mentor
    payload = fixture.MentorTests.payload
    create = fixture.MentorTests.create

    def student(self, email="student@example.com", name="Siswa Satu"):
        self.register(name=name, email=email, mentor=False)
        token = self.login(email=email, mentor=False)["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def published(self, mentor=None, **changes):
        mentor = mentor or self.mentor()
        return mentor, self.create(mentor, published=True, **changes)

    def signup(self, location, student, note=None, expected=201):
        body = {} if note is None else {"note": note}
        response = self.client.post(f"/locations/{location['id']}/registrations", headers=student, json=body)
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def act(self, action, registration, headers, expected=200):
        response = self.client.post(f"/mentor/registrations/{registration['id']}/{action}", headers=headers)
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def test_offset_matches_main(self):
        self.assertEqual(models.LOCATION_ID_OFFSET, main.LOCATION_ID_OFFSET)

    def test_student_registers_and_mentor_sees_it(self):
        mentor, location = self.published(name="Ruang Python")
        student = self.student(name="  Siswa Satu  ")
        created = self.signup(location, student, note="  Saya pemula  ")
        self.assertEqual(set(created), {"id", "location_id", "location_name", "mentor_name", "student_name",
                                        "note", "status", "created_at", "decided_at"})
        self.assertEqual((created["status"], created["note"], created["location_id"], created["location_name"],
                          created["mentor_name"], created["student_name"], created["decided_at"]),
                         ("menunggu", "Saya pemula", location["id"], "Ruang Python", "Mentor One", "Siswa Satu", None))
        mine = self.client.get("/students/me/registrations", headers=student).json()
        self.assertEqual((mine["total"], mine["items"][0]["id"]), (1, created["id"]))
        listed = self.client.get("/mentor/registrations", headers=mentor).json()
        self.assertEqual((listed["total"], listed["items"][0]["student_name"]), (1, "Siswa Satu"))
        # Privasi: mentor tidak menerima email siswa.
        self.assertNotIn("email", listed["items"][0])
        self.assertNotIn("student@example.com", self.client.get("/mentor/registrations", headers=mentor).text)

    def test_note_is_optional_and_validated(self):
        _, location = self.published()
        student = self.student()
        self.assertEqual(self.signup(location, student)["note"], "")
        self.client.post(f"/registrations/{self.history(student)[0]['id']}/cancel", headers=student)
        path = f"/locations/{location['id']}/registrations"
        for body in ({"note": "x" * 501}, {"note": 5}, {"note": "ok", "status": "diterima"}, {"unknown": 1}):
            with self.subTest(body=body):
                self.assertEqual(self.client.post(path, headers=student, json=body).status_code, 422)
        self.assertEqual(self.client.post(path, headers=student, json={"note": "x" * 500}).status_code, 201)

    def history(self, student):
        return self.client.get("/students/me/registrations", headers=student).json()["items"]

    def test_only_published_existing_locations_accept_registrations(self):
        mentor = self.mentor()
        draft = self.create(mentor, published=False)
        student = self.student()
        self.signup(draft, student, expected=404)
        self.assertEqual(self.client.post("/locations/999999999/registrations", headers=student, json={}).status_code, 404)
        self.assertEqual(self.client.post("/locations/5/registrations", headers=student, json={}).status_code, 404)
        self.assertEqual(self.client.post("/locations/-5/registrations", headers=student, json={}).status_code, 404)
        self.client.put(f"/mentor/locations/{draft['id']}", headers=mentor, json=self.payload(published=True))
        self.signup(draft, student)
        # Menarik publikasi menutup pendaftaran baru, riwayat lama tetap ada.
        self.client.put(f"/mentor/locations/{draft['id']}", headers=mentor, json=self.payload(published=False))
        self.signup(draft, self.student("lain@example.com", "Lain"), expected=404)
        self.assertEqual(len(self.history(student)), 1)

    def test_permissions_for_every_route(self):
        mentor, location = self.published()
        student = self.student()
        registration = self.signup(location, student)
        student_routes = (("post", f"/locations/{location['id']}/registrations", {}),
                          ("get", "/students/me/registrations", None),
                          ("post", f"/registrations/{registration['id']}/cancel", None))
        mentor_routes = (("get", "/mentor/registrations", None),
                         ("post", f"/mentor/registrations/{registration['id']}/accept", None),
                         ("post", f"/mentor/registrations/{registration['id']}/reject", None))
        for routes, wrong_role in ((student_routes, mentor), (mentor_routes, student)):
            for headers, expected in (({}, 401), ({"Authorization": "Bearer invalid"}, 401),
                                      ({"X-API-Key": "untrusted"}, 401), ({"X-Gateway-Auth": "key"}, 403),
                                      (wrong_role, 403)):
                for method, path, body in routes:
                    with self.subTest(method=method, path=path, headers=headers):
                        response = self.client.request(method, path, headers=headers, **({"json": body} if body is not None else {}))
                        self.assertEqual(response.status_code, expected, response.text)
        self.assertEqual(self.history(student)[0]["status"], "menunggu")

    def test_duplicates_are_blocked_but_reapplying_after_a_decision_is_allowed(self):
        mentor, location = self.published()
        student = self.student()
        first = self.signup(location, student)
        self.signup(location, student, expected=409)
        self.act("reject", first, mentor)
        second = self.signup(location, student)
        self.act("accept", second, mentor)
        self.signup(location, student, expected=409)
        self.assertEqual(self.client.post(f"/registrations/{second['id']}/cancel", headers=student).status_code, 200)
        third = self.signup(location, student)
        self.assertEqual([r["status"] for r in self.history(student)], ["menunggu", "dibatalkan", "ditolak"])
        self.assertEqual(len({first["id"], second["id"], third["id"]}), 3)

    def test_database_blocks_a_second_active_registration_even_without_the_check(self):
        from sqlalchemy.exc import IntegrityError
        _, location = self.published()
        student = self.student()
        first = self.signup(location, student)
        with self.sessions() as db:
            student_row = db.scalars(select(models.User).where(models.User.email == "student@example.com")).one()
            db.add(models.Registration(location_id=first["location_id"] - models.LOCATION_ID_OFFSET,
                                       student_user_id=student_row.id, status="diterima"))
            with self.assertRaises(IntegrityError):
                db.commit()

    def test_mentor_decisions_and_status_transitions(self):
        mentor, location = self.published()
        student = self.student()
        registration = self.signup(location, student)
        accepted = self.act("accept", registration, mentor)
        self.assertEqual(accepted["status"], "diterima")
        self.assertIsNotNone(accepted["decided_at"])
        self.assertEqual(self.history(student)[0]["status"], "diterima")
        self.act("accept", registration, mentor, expected=409)
        self.act("reject", registration, mentor, expected=409)
        other = self.signup(location, self.student("dua@example.com", "Siswa Dua"))
        self.assertEqual(self.act("reject", other, mentor)["status"], "ditolak")
        self.act("accept", other, mentor, expected=409)
        self.act("reject", other, mentor, expected=409)

    def test_student_cancel_rules(self):
        mentor, location = self.published()
        student = self.student()
        waiting = self.signup(location, student)
        cancelled = self.client.post(f"/registrations/{waiting['id']}/cancel", headers=student)
        self.assertEqual((cancelled.status_code, cancelled.json()["status"]), (200, "dibatalkan"))
        self.assertEqual(self.client.post(f"/registrations/{waiting['id']}/cancel", headers=student).status_code, 409)
        self.act("accept", waiting, mentor, expected=409)
        accepted = self.act("accept", self.signup(location, student), mentor)
        self.assertEqual(self.client.post(f"/registrations/{accepted['id']}/cancel", headers=student).json()["status"], "dibatalkan")
        rejected = self.act("reject", self.signup(location, student), mentor)
        self.assertEqual(self.client.post(f"/registrations/{rejected['id']}/cancel", headers=student).status_code, 409)
        self.assertEqual(self.client.post("/registrations/99999/cancel", headers=student).status_code, 404)

    def test_idor_between_students_and_between_mentors(self):
        mentor, location = self.published()
        other_mentor = self.mentor("mentor2@example.com", "Mentor Dua")
        student = self.student()
        intruder = self.student("intruder@example.com", "Intruder")
        registration = self.signup(location, student)
        self.assertEqual(self.history(intruder), [])
        self.assertEqual(self.client.post(f"/registrations/{registration['id']}/cancel", headers=intruder).status_code, 404)
        self.assertEqual(self.client.get("/mentor/registrations", headers=other_mentor).json(), {"items": [], "total": 0})
        self.act("accept", registration, other_mentor, expected=404)
        self.act("reject", registration, other_mentor, expected=404)
        self.assertEqual(self.history(student)[0]["status"], "menunggu")

    def test_mentor_listing_covers_all_own_locations_and_filters_by_status(self):
        mentor = self.mentor()
        first = self.create(mentor, published=True, name="Lokasi A")
        second = self.create(mentor, published=True, name="Lokasi B")
        elsewhere = self.published(self.mentor("mentor2@example.com", "Mentor Dua"))[1]
        one, two = self.student("a@example.com", "Siswa A"), self.student("b@example.com", "Siswa B")
        accepted = self.act("accept", self.signup(first, one), mentor)
        self.signup(second, two)
        self.signup(elsewhere, one)
        everything = self.client.get("/mentor/registrations", headers=mentor).json()
        self.assertEqual((everything["total"], {r["location_name"] for r in everything["items"]}), (2, {"Lokasi A", "Lokasi B"}))
        waiting = self.client.get("/mentor/registrations?status=menunggu", headers=mentor).json()
        self.assertEqual([r["location_name"] for r in waiting["items"]], ["Lokasi B"])
        done = self.client.get("/mentor/registrations?status=diterima", headers=mentor).json()
        self.assertEqual([r["id"] for r in done["items"]], [accepted["id"]])
        self.assertEqual(self.client.get("/mentor/registrations?status=aneh", headers=mentor).status_code, 422)

    def test_deleting_a_location_removes_its_registrations(self):
        mentor, location = self.published()
        student = self.student()
        self.signup(location, student)
        self.assertEqual(self.client.delete(f"/mentor/locations/{location['id']}", headers=mentor).status_code, 204)
        self.assertEqual(self.history(student), [])
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(models.Registration)), 0)

    def test_newest_first_ordering(self):
        mentor, location = self.published()
        student = self.student()
        first = self.signup(location, student)
        self.act("reject", first, mentor)
        second = self.signup(location, student)
        self.assertEqual([r["id"] for r in self.history(student)], [second["id"], first["id"]])


if __name__ == "__main__":
    unittest.main()
