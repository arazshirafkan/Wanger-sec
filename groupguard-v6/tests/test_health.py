"""The health endpoint stays available while /status reflects Telegram readiness."""
import http.client
import json
import unittest

from health import Health, start_server


class HealthEndpointTests(unittest.TestCase):
    def setUp(self):
        self.health = Health()
        self.server = start_server(self.health, 0)
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            conn.request(method, path)
            response = conn.getresponse()
            body = response.read()
            return response.status, body
        finally:
            conn.close()

    def test_health_is_200_while_starting_and_reports_status(self):
        status, body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload["service"], "groupguard")
        self.assertEqual(payload["telegram"], "starting")

    def test_status_is_503_until_telegram_is_connected(self):
        status, body = self.request("GET", "/status")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["telegram"], "starting")

        self.health.set("reconnecting", "TimeoutError")
        status, body = self.request("GET", "/status")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["telegram"], "reconnecting")

    def test_status_becomes_200_after_connection(self):
        self.health.set("connected")
        status, body = self.request("GET", "/status")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["telegram"], "connected")

    def test_head_returns_headers_without_a_body(self):
        self.health.set("connected")
        status, body = self.request("HEAD", "/status")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")


if __name__ == "__main__":
    unittest.main()
