"""Offline compatibility checks against the real Telethon library.

These tests instantiate and serialize real Telethon objects. They never connect to
Telegram and require no API credentials or user session.
"""
import os
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

import telethon
from telethon import events, functions, types, utils
from telethon.sessions import StringSession
from telethon import TelegramClient
from telethon.tl.tlobject import TLObject


class RealTelethonCompatibilityTests(unittest.TestCase):
    def test_real_telethon_is_loaded_not_the_behaviour_fake(self):
        self.assertNotEqual(telethon.__version__, "0-fake")
        self.assertTrue(telethon.__version__)

    def test_marked_channel_ids_round_trip_through_real_peer_helpers(self):
        peer = types.PeerChannel(channel_id=123456)
        marked_id = utils.get_peer_id(peer)

        self.assertEqual(marked_id, -1000000123456)
        raw_id, resolved_peer = utils.resolve_id(marked_id)
        self.assertEqual(raw_id, 123456)
        # Telethon may expose generated TL classes through separately loaded
        # module objects; validate the concrete TL type and payload rather than
        # relying on Python class-object identity across those module objects.
        self.assertEqual(type(resolved_peer).__name__, "PeerChannel")
        self.assertEqual(type(resolved_peer).__module__, types.PeerChannel.__module__)
        self.assertEqual(resolved_peer.channel_id, 123456)

    def test_real_channel_request_is_a_serializable_tl_object(self):
        request = functions.channels.GetFullChannelRequest(
            channel=types.InputChannel(channel_id=123456, access_hash=987654321)
        )

        self.assertIsInstance(request, TLObject)
        serialized = bytes(request)
        self.assertTrue(serialized)
        self.assertEqual(int.from_bytes(serialized[:4], "little"), request.CONSTRUCTOR_ID)

        self.assertEqual(request.channel.channel_id, 123456)

    def test_real_event_builder_accepts_telegram_peer_filters(self):
        builder = events.NewMessage(chats=[-1000000123456], incoming=True)

        self.assertIsInstance(builder, events.NewMessage)
        self.assertEqual(builder.chats, [-1000000123456])
        self.assertTrue(builder.incoming)

    def test_groupguard_modules_import_against_real_telethon(self):
        import bot
        import config
        import delivery
        import health
        import state
        import store

        # Importing the application in this isolated process must resolve the
        # installed Telethon package, not the fake used by behaviour tests.
        for module in (bot, config, delivery, health, state, store):
            self.assertIsNotNone(module)

    def test_real_client_can_be_constructed_without_network_access(self):
        client = TelegramClient(
            StringSession(),
            api_id=12345,
            api_hash="0123456789abcdef0123456789abcdef",
            connection_retries=0,
        )

        self.assertIsInstance(client, TelegramClient)
        self.assertFalse(client.is_connected())
        self.assertIsInstance(client.session, StringSession)


if __name__ == "__main__":
    unittest.main()
