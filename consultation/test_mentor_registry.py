import json
import os
import unittest
from contextlib import ExitStack
from copy import deepcopy

# Resolve to a deliberately non-routable test host, before app import; all requests
# additionally use MockTransport below, including parking and review providers.
os.environ["CORE_URL"] = "http://mentor-registry.test:8000"

import httpx
from fastapi.testclient import TestClient

from app import MENTOR_REGISTRY_URL, app


class MentorRegistryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.client = self.stack.enter_context(TestClient(app))
        self.location = {
            "id": 1000001, "branch_id": 1000001, "place_id": "jalurbelajar-branch-1000001",
            "name": "Ruang Mentor", "address": "Jalan Belajar 12", "description": "Belajar matematika",
            "latitude": -7.25, "longitude": 112.75, "mentor_name": "Mentor Asli",
            "published": True, "data_source": "mentor", "demo_data": False,
            "booking_available": False, "consultation_type": "tatap_muka",
            "note": "Lokasi diterbitkan sendiri oleh mentor; belum diverifikasi JalurBelajar.",
        }
        self.registry_payload = {"items": [self.location], "total": 1}
        self.registry_status = 200
        self.registry_text = None
        self.registry_error = None
        self.requests = []
        self.parking_payload = {"items": [], "total": 0, "demo_data": False}
        self.parking_status = 200
        self.mock = httpx.AsyncClient(transport=httpx.MockTransport(self.handle_request))
        self.stack.callback(self.client.portal.call, self.mock.aclose)
        for name in ("registry_client", "parking_client", "spillspot_client"):
            original = getattr(app.state, name)
            setattr(app.state, name, self.mock)
            self.stack.callback(setattr, app.state, name, original)

    def handle_request(self, request):
        self.requests.append(request)
        if str(request.url) == MENTOR_REGISTRY_URL:
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn("x-api-key", request.headers)
            if self.registry_error:
                raise self.registry_error("registry unavailable", request=request)
            if self.registry_text is not None:
                return httpx.Response(self.registry_status, text=self.registry_text)
            return httpx.Response(self.registry_status, json=self.registry_payload)
        if request.url.host == "kitamantap.stei.site" and request.url.path == "/api/parking":
            return httpx.Response(self.parking_status, json=self.parking_payload)
        self.fail(f"Unexpected provider request: {request.method} {request.url}")

    def test_published_locations_merge_without_demo_or_verified_mislabel(self):
        branches = self.client.get("/api/branches")
        self.assertEqual(branches.status_code, 200, branches.text)
        body = branches.json()
        self.assertEqual(body["total"], 4)
        mentors = [item for item in body["items"] if item["data_source"] == "mentor"]
        self.assertEqual(len(mentors), 1)
        mentor = mentors[0]
        self.assertFalse(mentor["demo_data"])
        self.assertFalse(mentor["booking_available"])
        self.assertEqual(mentor["consultation_type"], "tatap_muka")
        self.assertIn("diterbitkan sendiri", mentor["note"])
        self.assertIn("belum diverifikasi", mentor["note"])
        for field in ("id", "name", "address", "description", "latitude", "longitude", "mentor_name"):
            self.assertEqual(mentor[field], self.location[field])
        self.assertEqual(self.client.get("/api/branches/1000001").json(), mentor)
        self.assertTrue(all(item["demo_data"] for item in body["items"] if item["data_source"] == "demo"))
        places = self.client.get("/api/places").json()
        self.assertEqual(places["total"], 4)
        place = next(item for item in places["items"] if item["branch_id"] == 1000001)
        self.assertEqual(place["place_id"], "jalurbelajar-branch-1000001")
        self.assertEqual(place["data_source"], "mentor")
        self.assertFalse(place["demo_data"])
        self.assertIsNone(place["spillspot_place_id"])
        self.assertEqual(place["mentor_name"], "Mentor Asli")
        self.assertEqual(self.client.get(f"/api/places/{place['place_id']}").json(), place)
        self.assertNotIn("email", place)
        self.assertNotIn("password_hash", place)

    def test_real_location_reviews_are_unmapped_empty_without_provider_request(self):
        response = self.client.get("/api/branches/1000001/reviews")
        self.assertEqual(response.status_code, 200, response.text)
        reviews = response.json()
        self.assertEqual(reviews["mapping_status"], "unmapped")
        self.assertEqual(reviews["items"], [])
        self.assertEqual(reviews["total"], 0)
        self.assertFalse(reviews["demo_data"])
        for field in ("spillspot_place_id", "source", "source_url", "retrieved_at", "rating", "rating_raw"):
            self.assertIsNone(reviews[field])
        self.assertIn("belum dipetakan", reviews["note"])
        self.assertEqual([str(request.url) for request in self.requests], [MENTOR_REGISTRY_URL])

    def test_parking_uses_published_coordinates_and_reflects_updates(self):
        for latitude, longitude in ((-7.25, 112.75), (1.5, -80.25)):
            self.location.update(latitude=latitude, longitude=longitude)
            response = self.client.get("/api/branches/1000001/parking?radius_km=2.5")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["items"], [])
            self.assertFalse(response.json()["demo_data"])
            parking_request = self.requests[-1]
            self.assertEqual(float(parking_request.url.params["lat"]), latitude)
            self.assertEqual(float(parking_request.url.params["lon"]), longitude)
            self.assertEqual(float(parking_request.url.params["radius_km"]), 2.5)
            self.assertEqual(parking_request.url.params["limit"], "100")
        self.parking_status = 503
        self.assertEqual(self.client.get("/api/branches/1000001/parking").status_code, 502)

    def test_empty_registry_preserves_demos_and_removed_mentor_returns_404(self):
        self.assertEqual(self.client.get("/api/branches/1000001").status_code, 200)
        self.registry_payload = {"items": [], "total": 0}
        for path in ("/api/branches", "/api/places"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["total"], 3)
            self.assertTrue(all(item["data_source"] == "demo" for item in response.json()["items"]))
        for path in ("/api/branches/1000001", "/api/places/jalurbelajar-branch-1000001",
                     "/api/branches/1000001/reviews", "/api/branches/1000001/parking"):
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertTrue(all(str(request.url) == MENTOR_REGISTRY_URL for request in self.requests))

    def test_registry_outage_is_explicit_502_not_silent_demo_only_list(self):
        for error in (httpx.ConnectError, httpx.ReadTimeout):
            self.registry_error = error
            for path in ("/api/branches", "/api/places", "/api/branches/1000001", "/api/branches/1000001/reviews", "/api/branches/1000001/parking"):
                with self.subTest(error=error, path=path):
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, 502, response.text)
                    self.assertIn("mentor", response.json()["detail"])
                    self.assertNotIn("items", response.json())
        self.registry_error = None
        for status in (301, 404, 503):
            self.registry_status = status
            self.assertEqual(self.client.get("/api/branches").status_code, 502)

    def test_invalid_registry_never_publishes_drafts_invalid_coordinates_or_demo_ids(self):
        original = deepcopy(self.registry_payload)
        for changes in ({"published": False}, {"id": 1}, {"latitude": 90.1}, {"longitude": -180.1},
                        {"data_source": "demo"}, {"name": ""}, {"address": ""}):
            self.registry_payload = deepcopy(original)
            self.registry_payload["items"][0].update(changes)
            with self.subTest(changes=changes):
                self.assertEqual(self.client.get("/api/branches").status_code, 502)
        for value in (float("nan"), float("inf"), float("-inf")):
            for field in ("latitude", "longitude"):
                payload = deepcopy(original)
                payload["items"][0][field] = value
                self.registry_text = json.dumps(payload)
                self.assertEqual(self.client.get("/api/places").status_code, 502)
        for body in ("null", "[]", "<html>error</html>", '{"items":[],"total":1}',
                     json.dumps({"items": original["items"] * 2, "total": 2})):
            self.registry_text = body
            self.assertEqual(self.client.get("/api/branches").status_code, 502)


if __name__ == "__main__":
    unittest.main()
