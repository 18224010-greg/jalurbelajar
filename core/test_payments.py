"""Run from core/: python -m unittest -v test_payments (temporary SQLite only)."""
import os
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import test_mentor as fixture
from sqlalchemy import func, select

from app import midtrans, models, payments


def future_date_str(days: int = 2) -> str:
    return (datetime.now(midtrans.WIB) + timedelta(days=days)).strftime("%Y-%m-%d")


class FakeMidtransClient:
    def __init__(self):
        self.created_calls = []
        self.status_calls = []
        self.statuses = {}
        self.create_error = None
        self.redirect_override = None

    def create_snap_transaction(
        self,
        *,
        order_id,
        amount,
        item_id,
        item_name,
        customer_name,
        customer_email,
        created_at,
        is_production,
        expiry_minutes=60,
    ):
        # Exercise real config loading so missing/invalid env fails identically to production.
        cfg = midtrans.load_config(expected_production=is_production)
        self.created_calls.append(
            {
                "order_id": order_id,
                "amount": amount,
                "item_id": item_id,
                "item_name": item_name,
                "customer_name": customer_name,
                "customer_email": customer_email,
                "is_production": is_production,
                "notification_url": cfg.notification_url,
            }
        )
        if self.create_error is not None:
            raise self.create_error
        token = f"snap-token-{len(self.created_calls)}"
        raw_url = self.redirect_override or (
            f"https://app.sandbox.midtrans.com/snap/v4/redirection/{token}"
        )
        validated = midtrans.validate_redirect_url(raw_url, is_production)
        return token, validated

    def get_transaction_status(self, *, order_id, is_production):
        midtrans.load_config(expected_production=is_production)
        self.status_calls.append(order_id)
        return self.statuses.get(order_id)


class PaymentTests(unittest.TestCase):
    setUp_mentor = fixture.MentorTests.setUp
    register = fixture.MentorTests.register
    login = fixture.MentorTests.login
    mentor = fixture.MentorTests.mentor
    payload = fixture.MentorTests.payload
    create = fixture.MentorTests.create

    def setUp(self):
        self.setUp_mentor()
        self.fake_midtrans = FakeMidtransClient()
        self.stack.enter_context(
            patch.object(midtrans, "default_midtrans_client", self.fake_midtrans)
        )
        self.env_patch = self.stack.enter_context(
            patch.dict(
                os.environ,
                {
                    "MIDTRANS_SERVER_KEY": "SB-Mid-server-test-key-12345",
                    "MIDTRANS_IS_PRODUCTION": "false",
                    "MIDTRANS_NOTIFICATION_URL": "https://pawm-tst-jaya.stei.site/api/payments/midtrans/notification",
                },
                clear=False,
            )
        )

    def student(self, email="student@example.com", name="Student One"):
        self.register(name=name, email=email, mentor=False)
        token = self.login(email=email, mentor=False)["access_token"]
        return {"Authorization": f"Bearer {token}"}

    def booking_body(self, location_id, **changes):
        return {
            "location_id": location_id,
            "scheduled_date": future_date_str(2),
            "scheduled_time": "10:00",
            "duration_minutes": 60,
            "topic": "Review Python dan FastAPI",
            "notes": "Bawa laptop sendiri",
            **changes,
        }

    def test_payment_config_reports_mode_without_leaking_key(self):
        student = self.student()
        self.assertEqual(self.client.get("/payments/config").status_code, 401)
        self.assertEqual(
            self.client.get("/payments/config", headers={"X-Gateway-Auth": "key"}).status_code,
            403,
        )
        res = self.client.get("/payments/config", headers=student)
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["configured"])
        self.assertFalse(body["is_production"])
        self.assertEqual(body["currency"], "IDR")
        self.assertEqual(
            [(p["duration_minutes"], p["amount"]) for p in body["packages"]],
            [(30, 25000), (60, 50000), (90, 75000)],
        )
        self.assertNotIn("SB-Mid-server", res.text)

        with patch.dict(os.environ, {"MIDTRANS_SERVER_KEY": ""}):
            unconf = self.client.get("/payments/config", headers=student).json()
            self.assertFalse(unconf["configured"])

    def test_create_booking_and_snap_transaction_happy_path(self):
        mentor = self.mentor()
        location = self.create(mentor, published=True, name="Studio Ganesha")
        student = self.student()

        for duration, expected_amount in ((30, 25000), (60, 50000), (90, 75000)):
            res = self.client.post(
                "/bookings",
                headers=student,
                json=self.booking_body(location["id"], duration_minutes=duration),
            )
            self.assertEqual(res.status_code, 201, res.text)
            booking = res.json()
            self.assertEqual(booking["amount"], expected_amount)
            self.assertEqual(booking["status"], "pending_payment")
            self.assertEqual(booking["location_name"], "Studio Ganesha")
            self.assertEqual(booking["mentor_name"], "Mentor One")
            self.assertEqual(booking["student_name"], "Student One")
            self.assertTrue(booking["payment"]["order_id"].startswith(f"JB-{booking['id']}-"))
            self.assertEqual(booking["payment"]["status"], "pending")
            self.assertTrue(
                booking["payment"]["redirect_url"].startswith(
                    "https://app.sandbox.midtrans.com/snap/v4/redirection/"
                )
            )

        self.assertEqual(
            self.fake_midtrans.created_calls[0]["notification_url"],
            "https://pawm-tst-jaya.stei.site/api/payments/midtrans/notification",
        )

        student_list = self.client.get("/bookings", headers=student).json()
        self.assertEqual(student_list["total"], 3)
        mentor_list = self.client.get("/mentor/bookings", headers=mentor).json()
        self.assertEqual(mentor_list["total"], 3)
        for private in ("email", "password", "password_hash", "server_key"):
            self.assertNotIn(private, str(mentor_list))

    def test_booking_rejects_client_amount_demo_draft_self_and_invalid_schedule(self):
        mentor = self.mentor()
        draft = self.create(mentor, published=False)
        published = self.create(mentor, published=True)
        student = self.student()

        # Client cannot override amount or status
        for extra in ({"amount": 1}, {"status": "confirmed"}, {"duration_minutes": 45}):
            res = self.client.post(
                "/bookings", headers=student, json=self.booking_body(published["id"], **extra)
            )
            self.assertEqual(res.status_code, 422, res.text)

        # Demo branch and draft location cannot be booked
        for bad_id in (1, 2, 3, draft["id"], 1_999_999):
            res = self.client.post(
                "/bookings", headers=student, json=self.booking_body(bad_id)
            )
            self.assertEqual(res.status_code, 404, res.text)

        # Mentor cannot book own location
        self.assertEqual(
            self.client.post(
                "/bookings", headers=mentor, json=self.booking_body(published["id"])
            ).status_code,
            400,
        )

        # Invalid/past dates and out-of-hours times rejected
        past_date = (datetime.now(midtrans.WIB) - timedelta(days=1)).strftime("%Y-%m-%d")
        for changes in (
            {"scheduled_date": past_date},
            {"scheduled_date": "2026-02-30"},
            {"scheduled_time": "22:00"},
            {"scheduled_time": "06:30"},
            {"topic": "  "},
        ):
            res = self.client.post(
                "/bookings", headers=student, json=self.booking_body(published["id"], **changes)
            )
            self.assertEqual(res.status_code, 422, res.text)

        # Missing Midtrans key rejects cleanly without creating orphan booking rows
        with patch.dict(os.environ, {"MIDTRANS_SERVER_KEY": ""}):
            res = self.client.post(
                "/bookings", headers=student, json=self.booking_body(published["id"])
            )
            self.assertEqual(res.status_code, 503)
        with self.sessions() as db:
            self.assertEqual(
                db.scalar(select(func.count()).select_from(models.ConsultationBooking)), 0
            )

    def test_authorization_isolates_student_mentor_and_strangers(self):
        mentor = self.mentor()
        location = self.create(mentor, published=True)
        student_a = self.student("a@example.com", "Student A")
        student_b = self.student("b@example.com", "Student B")
        booking = self.client.post(
            "/bookings", headers=student_a, json=self.booking_body(location["id"])
        ).json()
        bid = booking["id"]

        # Student B cannot view, pay, verify, or cancel Student A's booking
        self.assertEqual(self.client.get(f"/bookings/{bid}", headers=student_b).status_code, 404)
        self.assertEqual(self.client.post(f"/bookings/{bid}/pay", headers=student_b).status_code, 404)
        self.assertEqual(
            self.client.post(f"/bookings/{bid}/verify-payment", headers=student_b).status_code, 404
        )
        self.assertEqual(self.client.post(f"/bookings/{bid}/cancel", headers=student_b).status_code, 404)
        self.assertEqual(self.client.get("/mentor/bookings", headers=student_a).status_code, 403)

        # Mentor can view and verify payment, but cannot pay or cancel on student's behalf
        self.assertEqual(self.client.get(f"/bookings/{bid}", headers=mentor).status_code, 200)
        self.assertEqual(
            self.client.post(f"/bookings/{bid}/verify-payment", headers=mentor).status_code, 200
        )
        self.assertEqual(self.client.post(f"/bookings/{bid}/pay", headers=mentor).status_code, 404)
        self.assertEqual(self.client.post(f"/bookings/{bid}/cancel", headers=mentor).status_code, 404)

    def test_midtrans_webhook_signature_and_authoritative_settlement(self):
        mentor = self.mentor()
        location = self.create(mentor, published=True)
        student = self.student()
        booking = self.client.post(
            "/bookings", headers=student, json=self.booking_body(location["id"])
        ).json()
        order_id = booking["payment"]["order_id"]

        # Bad signature is rejected
        bad = self.client.post(
            "/payments/midtrans/notification",
            json={
                "order_id": order_id,
                "status_code": "200",
                "gross_amount": "50000.00",
                "signature_key": "forged",
            },
        )
        self.assertEqual(bad.status_code, 403)

        # Tampered gross_amount from Midtrans status API is rejected and never settles
        sig = midtrans.compute_signature(
            order_id, "200", "50000.00", "SB-Mid-server-test-key-12345"
        )
        self.fake_midtrans.statuses[order_id] = {
            "order_id": order_id,
            "gross_amount": "1000.00",
            "currency": "IDR",
            "transaction_status": "settlement",
            "transaction_id": "tx-tampered",
            "payment_type": "qris",
        }
        tampered = self.client.post(
            "/payments/midtrans/notification",
            json={
                "order_id": order_id,
                "status_code": "200",
                "gross_amount": "50000.00",
                "signature_key": sig,
            },
        )
        self.assertEqual(tampered.status_code, 502)
        self.assertEqual(
            self.client.get(f"/bookings/{booking['id']}", headers=student).json()["status"],
            "pending_payment",
        )

        # Valid settlement marks booking confirmed and is idempotent on replay
        self.fake_midtrans.statuses[order_id] = {
            "order_id": order_id,
            "gross_amount": "50000.00",
            "currency": "IDR",
            "transaction_status": "settlement",
            "transaction_id": "tx-valid-1",
            "payment_type": "qris",
        }
        ok = self.client.post(
            "/payments/midtrans/notification",
            json={
                "order_id": order_id,
                "status_code": "200",
                "gross_amount": "50000.00",
                "signature_key": sig,
            },
        )
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["booking_status"], "confirmed")
        self.assertEqual(ok.json()["payment_status"], "paid")

        confirmed = self.client.get(f"/bookings/{booking['id']}", headers=student).json()
        self.assertEqual(confirmed["status"], "confirmed")
        self.assertEqual(confirmed["payment"]["payment_type"], "qris")
        first_settled = confirmed["payment"]["settled_at"]
        self.assertIsNotNone(first_settled)

        # Replay webhook stays idempotent
        replay = self.client.post(
            "/payments/midtrans/notification",
            json={
                "order_id": order_id,
                "status_code": "200",
                "gross_amount": "50000.00",
                "signature_key": sig,
            },
        )
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(
            self.client.get(f"/bookings/{booking['id']}", headers=student).json()["payment"]["settled_at"],
            first_settled,
        )

    def test_verify_reuses_pending_and_recreates_after_expiry(self):
        mentor = self.mentor()
        location = self.create(mentor, published=True)
        student = self.student()
        booking = self.client.post(
            "/bookings", headers=student, json=self.booking_body(location["id"])
        ).json()
        bid = booking["id"]
        first_order = booking["payment"]["order_id"]

        # Midtrans 404 (not opened yet) keeps pending cleanly
        still_pending = self.client.post(f"/bookings/{bid}/verify-payment", headers=student).json()
        self.assertEqual(still_pending["status"], "pending_payment")
        self.assertEqual(still_pending["payment"]["order_id"], first_order)

        # Calling /pay while pending reuses the existing Snap link (idempotent)
        reused = self.client.post(f"/bookings/{bid}/pay", headers=student).json()
        self.assertEqual(reused["payment"]["order_id"], first_order)
        self.assertEqual(len(self.fake_midtrans.created_calls), 1)

        # Expire in Midtrans -> verify updates to expired -> /pay creates a new JB order
        self.fake_midtrans.statuses[first_order] = {
            "order_id": first_order,
            "gross_amount": "50000.00",
            "currency": "IDR",
            "transaction_status": "expire",
            "transaction_id": "tx-exp-1",
            "payment_type": "bank_transfer",
        }
        expired = self.client.post(f"/bookings/{bid}/verify-payment", headers=student).json()
        self.assertEqual(expired["status"], "expired")
        self.assertEqual(expired["payment"]["status"], "expired")

        retried = self.client.post(f"/bookings/{bid}/pay", headers=student).json()
        self.assertEqual(retried["status"], "pending_payment")
        self.assertNotEqual(retried["payment"]["order_id"], first_order)
        self.assertEqual(len(self.fake_midtrans.created_calls), 2)

    def test_cancel_reconciles_settlement_first_and_location_delete_preserves_history(self):
        mentor = self.mentor()
        location = self.create(mentor, published=True, name="Ruang Lama")
        student = self.student()

        b1 = self.client.post(
            "/bookings", headers=student, json=self.booking_body(location["id"])
        ).json()
        cancelled = self.client.post(f"/bookings/{b1['id']}/cancel", headers=student).json()
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertEqual(cancelled["payment"]["status"], "cancelled")
        self.assertEqual(self.client.post(f"/bookings/{b1['id']}/pay", headers=student).status_code, 409)

        # Booking already settled in Midtrans cannot be cancelled
        b2 = self.client.post(
            "/bookings", headers=student, json=self.booking_body(location["id"])
        ).json()
        order2 = b2["payment"]["order_id"]
        self.fake_midtrans.statuses[order2] = {
            "order_id": order2,
            "gross_amount": "50000.00",
            "currency": "IDR",
            "transaction_status": "capture",
            "fraud_status": "accept",
            "transaction_id": "tx-cap-1",
            "payment_type": "credit_card",
        }
        self.assertEqual(
            self.client.post(f"/bookings/{b2['id']}/cancel", headers=student).status_code, 409
        )
        self.assertEqual(
            self.client.get(f"/bookings/{b2['id']}", headers=student).json()["status"],
            "confirmed",
        )

        # Mentor deleting location preserves paid booking snapshot
        self.assertEqual(
            self.client.delete(f"/mentor/locations/{location['id']}", headers=mentor).status_code,
            204,
        )
        preserved = self.client.get(f"/bookings/{b2['id']}", headers=student).json()
        self.assertEqual(preserved["location_name"], "Ruang Lama")
        self.assertEqual(preserved["status"], "confirmed")

    def test_redirect_url_validation_blocks_untrusted_hosts(self):
        mentor = self.mentor()
        location = self.create(mentor, published=True)
        student = self.student()
        self.fake_midtrans.redirect_override = "https://evil.example/snap/v4/redirection/abc"
        res = self.client.post(
            "/bookings", headers=student, json=self.booking_body(location["id"])
        )
        self.assertEqual(res.status_code, 502)


if __name__ == "__main__":
    unittest.main()
