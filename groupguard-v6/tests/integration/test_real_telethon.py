"""Offline compatibility checks against the real Telethon library.

These tests instantiate and serialize real Telethon objects. They never connect to
Telegram and require no API credentials or user session.
"""
import asyncio
import os
import sys
import unittest
from unittest.mock import patch
from datetime import datetime, timezone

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
        # resolve_id returns the peer class, not an instance of that class.
        self.assertEqual(resolved_peer.__name__, "PeerChannel")
        self.assertEqual(resolved_peer.__module__, types.PeerChannel.__module__)
        resolved = resolved_peer(channel_id=raw_id)
        self.assertEqual(resolved.channel_id, 123456)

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

    def test_real_group_update_builds_a_usable_new_message_event(self):
        message = types.Message(
            id=7,
            peer_id=types.PeerChat(chat_id=42),
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="group message from a real TL object",
        )
        update = types.UpdateNewMessage(message=message, pts=1, pts_count=1)

        event = events.NewMessage(incoming=True).build(update)

        self.assertIsNotNone(event)
        self.assertIs(event.message, message)
        self.assertEqual(event.chat_id, -42)
        self.assertEqual(event.sender_id, 99)
        self.assertEqual(event.raw_text, "group message from a real TL object")
        self.assertFalse(event.out)

    def test_real_channel_post_update_builds_a_usable_new_message_event(self):
        message = types.Message(
            id=8,
            peer_id=types.PeerChannel(channel_id=123456),
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="channel post from a real TL object",
            post=True,
        )
        update = types.UpdateNewChannelMessage(message=message, pts=2, pts_count=1)

        event = events.NewMessage(incoming=True).build(update)

        self.assertIsNotNone(event)
        self.assertIs(event.message, message)
        self.assertEqual(event.chat_id, -1000000123456)
        self.assertEqual(event.sender_id, 99)
        self.assertEqual(event.raw_text, "channel post from a real TL object")
        self.assertTrue(event.message.post)

    def test_real_outgoing_update_preserves_direction_and_builder_filters(self):
        message = types.Message(
            id=9,
            peer_id=types.PeerChat(chat_id=42),
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="outgoing group message from a real TL object",
            out=True,
        )
        update = types.UpdateNewMessage(message=message, pts=3, pts_count=1)

        incoming_builder = events.NewMessage(incoming=True)
        outgoing_builder = events.NewMessage(outgoing=True)
        incoming_event = incoming_builder.build(update)
        outgoing_event = outgoing_builder.build(update)

        self.assertIsNotNone(incoming_event)
        self.assertIsNotNone(outgoing_event)
        self.assertTrue(outgoing_event.out)
        self.assertEqual(outgoing_event.chat_id, -42)
        self.assertEqual(outgoing_event.raw_text, "outgoing group message from a real TL object")

        # Telethon requires event builders to be resolved before filter() is
        # called. With no chat/from-user filters this resolution stays offline.
        client = TelegramClient(
            StringSession(),
            api_id=12345,
            api_hash="0123456789abcdef0123456789abcdef",
            connection_retries=0,
        )
        async def resolve_builders():
            await incoming_builder.resolve(client)
            await outgoing_builder.resolve(client)

        asyncio.run(resolve_builders())
        self.assertIsNone(incoming_builder.filter(outgoing_event))
        self.assertIsNotNone(outgoing_builder.filter(outgoing_event))

    def test_real_edited_group_update_builds_a_message_edited_event(self):
        message = types.Message(
            id=10,
            peer_id=types.PeerChat(chat_id=42),
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="edited group message from a real TL object",
        )
        update = types.UpdateEditMessage(message=message, pts=4, pts_count=1)

        event = events.MessageEdited().build(update)

        self.assertIsNotNone(event)
        self.assertIs(event.message, message)
        self.assertEqual(event.chat_id, -42)
        self.assertEqual(event.sender_id, 99)
        self.assertEqual(event.raw_text, "edited group message from a real TL object")
        self.assertFalse(event.out)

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

    def test_real_album_builder_accepts_grouped_message_updates(self):
        message = types.Message(
            id=11,
            peer_id=types.PeerChat(chat_id=42),
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="first album item",
            grouped_id=7654321,
        )
        update = types.UpdateNewMessage(message=message, pts=5, pts_count=1)

        event = events.Album.build(update)

        self.assertIsNotNone(event)
        self.assertEqual(len(event.messages), 1)
        self.assertIs(event.messages[0], message)
        self.assertEqual(event.grouped_id, 7654321)
        self.assertEqual(event.chat_id, -42)
        self.assertEqual(event.sender_id, 99)

    def test_real_album_event_preserves_all_grouped_messages_and_caption(self):
        peer = types.PeerChannel(channel_id=123456)
        first = types.Message(
            id=12,
            peer_id=peer,
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="",
            grouped_id=7654322,
            post=True,
        )
        second = types.Message(
            id=13,
            peer_id=peer,
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="caption on second item",
            grouped_id=7654322,
            post=True,
        )

        event = events.Album.Event([first, second])

        self.assertEqual(len(event), 2)
        self.assertEqual([item.id for item in event.messages], [12, 13])
        self.assertEqual(event.grouped_id, 7654322)
        self.assertEqual(event.chat_id, -1000000123456)
        self.assertEqual(event.sender_id, 99)
        self.assertEqual(event.raw_text, "caption on second item")
        self.assertTrue(event.is_channel)

    def test_real_album_builder_ignores_messages_without_grouped_id(self):
        message = types.Message(
            id=14,
            peer_id=types.PeerChat(chat_id=42),
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="ordinary message",
        )
        update = types.UpdateNewMessage(message=message, pts=6, pts_count=1)

        self.assertIsNone(events.Album.build(update))

    def test_real_chat_action_builder_detects_joined_by_link(self):
        message = types.MessageService(
            id=15,
            peer_id=types.PeerChat(chat_id=42),
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            action=types.MessageActionChatJoinedByLink(inviter_id=77),
        )
        update = types.UpdateNewMessage(message=message, pts=7, pts_count=1)

        event = events.ChatAction.build(update)

        self.assertIsNotNone(event)
        self.assertTrue(event.user_joined)
        self.assertFalse(event.user_added)
        self.assertEqual(event.chat_id, -42)
        self.assertEqual(event.user_id, 99)
        self.assertIs(event.action_message, message)

    def test_real_chat_action_builder_distinguishes_added_user_from_join(self):
        message = types.MessageService(
            id=16,
            peer_id=types.PeerChat(chat_id=42),
            from_id=types.PeerUser(user_id=77),
            date=datetime.now(timezone.utc),
            action=types.MessageActionChatAddUser(users=[99]),
        )
        update = types.UpdateNewMessage(message=message, pts=8, pts_count=1)

        event = events.ChatAction.build(update)

        self.assertIsNotNone(event)
        self.assertTrue(event.user_added)
        self.assertFalse(event.user_joined)
        self.assertEqual(event.user_id, 99)
        self.assertEqual(event.chat_id, -42)

    def test_real_chat_action_builder_distinguishes_leave_from_kick(self):
        kicked_message = types.MessageService(
            id=17,
            peer_id=types.PeerChat(chat_id=42),
            from_id=types.PeerUser(user_id=77),
            date=datetime.now(timezone.utc),
            action=types.MessageActionChatDeleteUser(user_id=99),
        )
        left_message = types.MessageService(
            id=18,
            peer_id=types.PeerChat(chat_id=42),
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            action=types.MessageActionChatDeleteUser(user_id=99),
        )

        kicked = events.ChatAction.build(
            types.UpdateNewMessage(message=kicked_message, pts=9, pts_count=1)
        )
        left = events.ChatAction.build(
            types.UpdateNewMessage(message=left_message, pts=10, pts_count=1)
        )

        self.assertTrue(kicked.user_kicked)
        self.assertFalse(kicked.user_left)
        self.assertEqual(kicked.user_id, 99)
        self.assertTrue(left.user_left)
        self.assertFalse(left.user_kicked)
        self.assertEqual(left.user_id, 99)

    def test_real_channel_post_and_edit_updates_build_matching_events(self):
        peer = types.PeerChannel(channel_id=123456)
        original = types.Message(
            id=19,
            peer_id=peer,
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="original channel post",
            post=True,
        )
        edited = types.Message(
            id=19,
            peer_id=peer,
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="edited channel post",
            post=True,
            edit_date=datetime.now(timezone.utc),
        )

        new_event = events.NewMessage(incoming=True).build(
            types.UpdateNewChannelMessage(message=original, pts=11, pts_count=1)
        )
        edited_event = events.MessageEdited().build(
            types.UpdateEditChannelMessage(message=edited, pts=12, pts_count=1)
        )

        self.assertIsNotNone(new_event)
        self.assertIsNotNone(edited_event)
        self.assertEqual(new_event.chat_id, -1000000123456)
        self.assertEqual(edited_event.chat_id, -1000000123456)
        self.assertEqual(new_event.sender_id, 99)
        self.assertEqual(edited_event.sender_id, 99)
        self.assertEqual(new_event.raw_text, "original channel post")
        self.assertEqual(edited_event.raw_text, "edited channel post")
        self.assertTrue(new_event.message.post)
        self.assertTrue(edited_event.message.post)

    def test_real_telethon_group_events_reach_groupguard_message_and_edit_routes(self):
        import bot

        peer = types.PeerChat(chat_id=42)
        message = types.Message(
            id=20,
            peer_id=peer,
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="group route integration",
        )
        edited_message = types.Message(
            id=20,
            peer_id=peer,
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="edited group route integration",
            edit_date=datetime.now(timezone.utc),
        )
        new_event = events.NewMessage(incoming=True).build(
            types.UpdateNewMessage(message=message, pts=13, pts_count=1)
        )
        edited_event = events.MessageEdited().build(
            types.UpdateEditMessage(message=edited_message, pts=14, pts_count=1)
        )

        calls = []
        guard = bot.GroupGuard.__new__(bot.GroupGuard)
        guard.state = type("StateStub", (), {"sources": set()})()

        async def group_handler(event, edited=False):
            calls.append(("group", edited, event.raw_text))

        guard._group = group_handler

        async def exercise():
            await guard.on_message(new_event)
            await guard.on_edit(edited_event)

        asyncio.run(exercise())

        self.assertEqual(
            calls,
            [
                ("group", False, "group route integration"),
                ("group", True, "edited group route integration"),
            ],
        )

    def test_real_telethon_channel_events_reach_groupguard_channel_routes(self):
        import bot

        channel_id = 123456
        peer = types.PeerChannel(channel_id=channel_id)
        message = types.Message(
            id=21,
            peer_id=peer,
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="channel route integration",
            post=True,
        )
        edited_message = types.Message(
            id=21,
            peer_id=peer,
            from_id=types.PeerUser(user_id=99),
            date=datetime.now(timezone.utc),
            message="edited channel route integration",
            post=True,
            edit_date=datetime.now(timezone.utc),
        )
        new_event = events.NewMessage(incoming=True).build(
            types.UpdateNewChannelMessage(message=message, pts=15, pts_count=1)
        )
        edited_event = events.MessageEdited().build(
            types.UpdateEditChannelMessage(message=edited_message, pts=16, pts_count=1)
        )

        calls = []
        guard = bot.GroupGuard.__new__(bot.GroupGuard)
        guard.state = type("StateStub", (), {"sources": {new_event.chat_id}})()

        async def channel_handler(event):
            calls.append(("channel", event.chat_id, event.raw_text))

        async def edit_sync(chat_id, edited):
            calls.append(("edit", chat_id, edited.message))

        guard._channel = channel_handler
        guard._edit_sync = edit_sync

        async def exercise():
            await guard.on_message(new_event)
            await guard.on_edit(edited_event)

        asyncio.run(exercise())

        self.assertEqual(
            calls,
            [
                ("channel", -1000000123456, "channel route integration"),
                ("edit", -1000000123456, "edited channel route integration"),
            ],
        )


    def test_real_album_hack_aggregates_separate_updates_before_dispatch(self):
        async def exercise():
            client = TelegramClient(
                StringSession(),
                api_id=12345,
                api_hash="0123456789abcdef0123456789abcdef",
                connection_retries=0,
            )
            dispatched = []

            async def capture_dispatch(event):
                dispatched.append(event)

            # Exercise Telethon's real AlbumHack timer and aggregation logic,
            # while replacing only the final client dispatch side effect.
            client._dispatch_event = capture_dispatch
            peer = types.PeerChat(chat_id=42)
            first = types.Message(
                id=22,
                peer_id=peer,
                from_id=types.PeerUser(user_id=99),
                date=datetime.now(timezone.utc),
                message="",
                grouped_id=7654323,
            )
            second = types.Message(
                id=23,
                peer_id=peer,
                from_id=types.PeerUser(user_id=99),
                date=datetime.now(timezone.utc),
                message="caption from a later update",
                grouped_id=7654323,
            )
            first_update = types.UpdateNewMessage(
                message=first, pts=17, pts_count=1
            )
            second_update = types.UpdateNewMessage(
                message=second, pts=18, pts_count=1
            )

            with patch("telethon.events.album._HACK_DELAY", 0):
                first_event = events.Album.build(first_update)
                self.assertIsNotNone(first_event)
                self.assertEqual(len(first_event.messages), 1)
                first_event._entities = {}
                first_event._set_client(client)

                second_event = events.Album.build(second_update)
                self.assertIsNotNone(second_event)
                self.assertEqual(len(second_event.messages), 1)
                second_event._entities = {}
                second_event._set_client(client)

                # Let the scheduled AlbumHack delivery task run.
                await asyncio.sleep(0)

            self.assertEqual(len(dispatched), 1)
            album = dispatched[0]
            self.assertEqual([message.id for message in album.messages], [22, 23])
            self.assertEqual(album.grouped_id, 7654323)
            self.assertEqual(album.chat_id, -42)
            self.assertEqual(album.sender_id, 99)
            self.assertEqual(album.raw_text, "caption from a later update")

        asyncio.run(exercise())

    def test_real_album_hack_keeps_different_grouped_ids_separate(self):
        async def exercise():
            client = TelegramClient(
                StringSession(),
                api_id=12345,
                api_hash="0123456789abcdef0123456789abcdef",
                connection_retries=0,
            )
            dispatched = []

            async def capture_dispatch(event):
                dispatched.append(event)

            client._dispatch_event = capture_dispatch
            peer = types.PeerChat(chat_id=42)

            with patch("telethon.events.album._HACK_DELAY", 0):
                for message_id, grouped_id in ((24, 7654324), (25, 7654325)):
                    message = types.Message(
                        id=message_id,
                        peer_id=peer,
                        from_id=types.PeerUser(user_id=99),
                        date=datetime.now(timezone.utc),
                        message=f"album {grouped_id}",
                        grouped_id=grouped_id,
                    )
                    update = types.UpdateNewMessage(
                        message=message, pts=message_id, pts_count=1
                    )
                    event = events.Album.build(update)
                    self.assertIsNotNone(event)
                    event._entities = {}
                    event._set_client(client)

                await asyncio.sleep(0)

            self.assertEqual(len(dispatched), 2)
            self.assertEqual(
                {event.grouped_id for event in dispatched},
                {7654324, 7654325},
            )
            self.assertEqual(
                sorted(message.id for event in dispatched for message in event.messages),
                [24, 25],
            )

        asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
