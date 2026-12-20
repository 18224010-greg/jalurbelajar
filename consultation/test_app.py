import unittest
from copy import deepcopy

import httpx
from fastapi.testclient import TestClient

from app import app, get_mentor_registry


def setUpModule():
    # Existing provider tests exercise demos, never the networked mentor registry.
    app.dependency_overrides[get_mentor_registry] = lambda: []


def tearDownModule():
    app.dependency_overrides.pop(get_mentor_registry, None)


class ParkingFailureTests(unittest.TestCase):
    def assert_partner_failure(self, handler, expected_status):
        with TestClient(app) as client:
            original = app.state.parking_client
            app.state.parking_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            replacement = app.state.parking_client
            try:
                response = client.get("/api/branches/1/parking")
                self.assertEqual(response.status_code, expected_status)
                self.assertIn("ParkirKita", response.json()["detail"])
                self.assertNotIn("items", response.json())
                # A partner outage must not remove the independently available branch information.
                branch = client.get("/api/branches/1").json()
                self.assertEqual(branch["data_source"], "demo")
                self.assertFalse(branch["booking_available"])
            finally:
                client.portal.call(replacement.aclose)
                app.state.parking_client = original

    def test_partner_outage_is_not_reported_as_no_parking(self):
        self.assert_partner_failure(lambda _: httpx.Response(503), 502)

    def test_invalid_partner_response_is_not_reported_as_no_parking(self):
        self.assert_partner_failure(lambda _: httpx.Response(200, text="<html>error</html>"), 502)

    def test_partner_timeout_is_distinct_from_empty_results(self):
        def timeout(request):
            raise httpx.ReadTimeout("timeout", request=request)
        self.assert_partner_failure(timeout, 504)


class ReviewsTests(unittest.TestCase):
    def review_payload(self):
        return {
            "rating": 48,
            "jumlah": 2,
            "konten": [
                {"nama": "User1", "judul": "Oke", "deskripsi": "lorem ipsum", "rating": 50},
                {"nama": "kucing", "judul": "Bagus", "deskripsi": "lorem ipsum", "rating": 46},
            ],
        }

    def get_reviews(self, handler, branch_id=1):
        with TestClient(app) as client:
            original = app.state.spillspot_client
            replacement = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            app.state.spillspot_client = replacement
            try:
                response = client.get(f"/api/branches/{branch_id}/reviews")
                # Partner failures cannot remove independently available branch details.
                branch = client.get("/api/branches/1").json()
                self.assertEqual(branch["data_source"], "demo")
                self.assertFalse(branch["booking_available"])
                return response
            finally:
                client.portal.call(replacement.aclose)
                app.state.spillspot_client = original

    def assert_partner_failure(self, handler, expected_status):
        response = self.get_reviews(handler)
        self.assertEqual(response.status_code, expected_status)
        self.assertIn("SpillSpot", response.json()["detail"])
        self.assertNotIn("items", response.json())

    def test_normalizes_real_provider_shape_without_inventing_content(self):
        response = self.get_reviews(lambda _: httpx.Response(200, json=self.review_payload()))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["branch_id"], 1)
        self.assertEqual(body["spillspot_place_id"], "1")
        self.assertEqual(body["source"], "SpillSpot")
        self.assertEqual(body["source_url"], "https://spillspot.alsy.online/api/review/1")
        self.assertTrue(body["retrieved_at"].endswith("Z"))
        self.assertEqual(body["rating"], 4.8)
        self.assertEqual(body["rating_raw"], 48)
        self.assertEqual(body["rating_max"], 5)
        self.assertEqual(body["total"], 2)
        self.assertTrue(body["demo_data"])
        self.assertIn("demonstrasi", body["note"])
        self.assertIn("bukan bukti", body["note"])
        self.assertEqual(body["items"], [
            {"name": "User1", "title": "Oke", "description": "lorem ipsum", "rating": 5, "rating_raw": 50},
            {"name": "kucing", "title": "Bagus", "description": "lorem ipsum", "rating": 4.6, "rating_raw": 46},
        ])

    def test_demo_mapping_uses_provider_ids_not_local_place_ids(self):
        for branch_id in (1, 2, 3):
            with self.subTest(branch_id=branch_id):
                def handler(request):
                    self.assertEqual(str(request.url), f"https://spillspot.alsy.online/api/review/{branch_id}")
                    return httpx.Response(200, json=self.review_payload())
                response = self.get_reviews(handler, branch_id)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["spillspot_place_id"], str(branch_id))
        with TestClient(app) as client:
            places = client.get("/api/places").json()
            self.assertEqual(places["total"], 3)
            for place in places["items"]:
                branch_id = place["branch_id"]
                self.assertEqual(place["place_id"], f"jalurbelajar-branch-{branch_id}")
                self.assertEqual(place["spillspot_place_id"], str(branch_id))
                self.assertEqual(client.get(f"/api/places/{place['place_id']}").json(), place)
            self.assertEqual(client.get("/api/places/1").status_code, 404)

    def test_empty_reviews_have_no_aggregate_score(self):
        for raw_rating in (0, None):
            with self.subTest(raw_rating=raw_rating):
                response = self.get_reviews(lambda _: httpx.Response(
                    200, json={"rating": raw_rating, "jumlah": 0, "konten": []},
                ))
                self.assertEqual(response.status_code, 200)
                body = response.json()
                self.assertIsNone(body["rating"])
                self.assertEqual(body["rating_raw"], raw_rating)
                self.assertEqual(body["total"], 0)
                self.assertEqual(body["items"], [])

    def test_zero_is_a_valid_score_when_reviews_exist(self):
        payload = {"rating": 0, "jumlah": 1, "konten": [
            {"nama": "User", "judul": "", "deskripsi": "", "rating": 0},
        ]}
        response = self.get_reviews(lambda _: httpx.Response(200, json=payload))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["rating"], 0)
        self.assertEqual(response.json()["items"][0]["rating"], 0)

    def test_invalid_partner_values_are_not_coerced_into_reviews(self):
        invalid_payloads = []
        for field, values in {
            "rating": (-1, 51, "48", True, None),
            "jumlah": (-1, "2", True, 1, 0, 2.5),
            "konten": (None, {}, "reviews"),
        }.items():
            for value in values:
                payload = self.review_payload()
                payload[field] = value
                invalid_payloads.append(payload)
        for field, values in {
            "rating": (-1, 51, "50", True, None),
            "nama": (None, 42),
            "judul": (None, 42),
            "deskripsi": (None, 42),
        }.items():
            for value in values:
                payload = deepcopy(self.review_payload())
                payload["konten"][0][field] = value
                invalid_payloads.append(payload)
        payload = self.review_payload()
        del payload["rating"]
        invalid_payloads.append(payload)
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                self.assert_partner_failure(lambda _: httpx.Response(200, json=payload), 502)

    def test_non_finite_ratings_are_rejected(self):
        for value in ("NaN", "Infinity", "-Infinity"):
            for body in (
                f'{{"rating":{value},"jumlah":0,"konten":[]}}',
                '{"rating":48,"jumlah":1,"konten":[{"nama":"A","judul":"B",'
                f'"deskripsi":"C","rating":{value}}}]}}',
            ):
                with self.subTest(body=body):
                    self.assert_partner_failure(lambda _: httpx.Response(200, text=body), 502)

    def test_partner_outage_is_not_an_empty_reviews_success(self):
        for status in (404, 503, 302):
            with self.subTest(status=status):
                self.assert_partner_failure(lambda _: httpx.Response(status), 502)

    def test_invalid_json_is_not_an_empty_reviews_success(self):
        for body in ("<html>error</html>", "null", "[]"):
            with self.subTest(body=body):
                self.assert_partner_failure(lambda _: httpx.Response(200, text=body), 502)

    def test_partner_connection_failure_is_reported(self):
        def unavailable(request):
            raise httpx.ConnectError("unavailable", request=request)
        self.assert_partner_failure(unavailable, 502)

    def test_partner_timeout_is_distinct_from_empty_reviews(self):
        def timeout(request):
            raise httpx.ReadTimeout("timeout", request=request)
        self.assert_partner_failure(timeout, 504)

    def test_unknown_branch_does_not_call_partner(self):
        def unexpected_request(request):
            self.fail(f"Unknown branch requested partner URL {request.url}")
        self.assertEqual(self.get_reviews(unexpected_request, 999).status_code, 404)


if __name__ == "__main__":
    unittest.main()
