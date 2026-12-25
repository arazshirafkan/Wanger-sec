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
            return response.status, response.getheader("Content-Type"), body
        finally:
            conn.close()

    def test_health_is_empty_200_while_starting(self):
        status, _content_type, body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")

    def test_status_is_503_until_telegram_is_connected(self):
        status, content_type, body = self.request("GET", "/status")
        self.assertEqual(status, 503)
        self.assertTrue(content_type.startswith("application/json"))
        self.assertEqual(json.loads(body)["telegram"], "starting")

        self.health.set("reconnecting", "TimeoutError")
        status, _content_type, body = self.request("GET", "/status")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["telegram"], "reconnecting")

    def test_status_becomes_200_after_connection(self):
        self.health.set("connected")
        status, _content_type, body = self.request("GET", "/status")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["telegram"], "connected")

    def test_head_returns_headers_without_a_body(self):
        self.health.set("connected")
        status, _content_type, body = self.request("HEAD", "/status")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")

    def test_root_is_also_an_empty_health_response(self):
        status, _content_type, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"")

    def test_dedicated_ping_endpoint_has_no_response_body(self):
        for method in ("GET", "HEAD"):
            with self.subTest(method=method):
                status, _content_type, body = self.request(method, "/ping")
                self.assertEqual(status, 200)
                self.assertEqual(body, b"")

    def test_status_response_is_bounded_even_with_long_diagnostic(self):
        self.health.set("reconnecting", "x" * 10000)
        status, _content_type, body = self.request("GET", "/status")
        self.assertEqual(status, 503)
        self.assertLessEqual(len(body), 256)


if __name__ == "__main__":
    unittest.main()
