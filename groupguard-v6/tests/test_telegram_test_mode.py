"""Telegram Test DC mode must be opt-in and must never reuse production credentials."""
import os
import unittest
from unittest.mock import patch

import main
from config import ConfigError, load_config


BASE_ENV = {
    "API_ID": "12345",
    "API_HASH": "test-api-hash",
    "OWNER_ID": "67890",
}


class FakeSession:
    def __init__(self, value):
        self.value = value
        self.dc = None

    def set_dc(self, dc_id, ip, port):
        self.dc = (dc_id, ip, port)


class FakeClient:
    def __init__(self, session, api_id, api_hash, **kwargs):
        self.session = session
        self.api_id = api_id
        self.api_hash = api_hash
        self.kwargs = kwargs


class TelegramTestModeTests(unittest.TestCase):
    def test_test_mode_requires_a_dedicated_test_session(self):
        env = {
            **BASE_ENV,
            "TELEGRAM_TEST_MODE": "true",
            "TG_SESSION": "production-session-must-not-be-used",
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ConfigError, "TG_TEST_SESSION"):
                load_config()

    def test_test_mode_uses_test_session_and_test_dc2_defaults(self):
        env = {
            **BASE_ENV,
            "TELEGRAM_TEST_MODE": "true",
            "TG_SESSION": "production-session",
            "TG_TEST_SESSION": "test-session",
        }
        with patch.dict(os.environ, env, clear=True):
            cfg = load_config()

        self.assertTrue(cfg.telegram_test_mode)
        self.assertEqual(cfg.session, "test-session")
        self.assertEqual(cfg.test_dc_id, 2)
        self.assertEqual(cfg.test_dc_ip, "149.154.167.40")
        self.assertEqual(cfg.test_dc_port, 80)

    def test_invalid_test_dc_is_rejected(self):
        env = {
            **BASE_ENV,
            "TELEGRAM_TEST_MODE": "true",
            "TG_TEST_SESSION": "test-session",
            "TEST_DC_ID": "3",
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaisesRegex(ConfigError, "TEST_DC_ID=2"):
                load_config()

    def test_test_mode_sets_dc_before_connect_client_is_returned(self):
        env = {
            **BASE_ENV,
            "TELEGRAM_TEST_MODE": "true",
            "TG_TEST_SESSION": "test-session",
        }
        with patch.dict(os.environ, env, clear=True):
            cfg = load_config()

        client = main._create_telegram_client(cfg, FakeClient, FakeSession)
        self.assertEqual(client.session.value, "test-session")
        self.assertEqual(client.session.dc, (2, "149.154.167.40", 80))

    def test_production_mode_keeps_original_session_and_does_not_change_dc(self):
        env = {
            **BASE_ENV,
            "TG_SESSION": "production-session",
            "TG_TEST_SESSION": "separate-test-session",
        }
        with patch.dict(os.environ, env, clear=True):
            cfg = load_config()

        self.assertFalse(cfg.telegram_test_mode)
        self.assertEqual(cfg.session, "production-session")
        client = main._create_telegram_client(cfg, FakeClient, FakeSession)
        self.assertEqual(client.session.value, "production-session")
        self.assertIsNone(client.session.dc)


if __name__ == "__main__":
    unittest.main()
