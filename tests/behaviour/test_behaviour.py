"""Behavioural tests for bot.py using a tiny fake Telethon (no network, no Telegram account).

Run from anywhere:  python tests/behaviour/test_behaviour.py
They check GroupGuard's own logic (roles, activation, rules, forwarding). They cannot prove that the
real Telegram API accepts every call - try the bot in a test group first.
"""
import asyncio
import os
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, "fake_telethon"))   # fake telethon first
sys.path.insert(0, ROOT)

import telethon  # noqa: E402
assert telethon.__version__ == "0-fake"

from telethon import errors  # noqa: E402
from telethon.tl import types  # noqa: E402

import bot  # noqa: E402
import config  # noqa: E402
import health  # noqa: E402
from state import State  # noqa: E402
from store import FileStore  # noqa: E402

OWNER = 1000
ME = 999
ADMIN = 555
CREATOR = 777
MEMBER = 321
G = -1001000000001       # a supergroup
G2 = -1001000000002
SRC = -1001000000100
DST = -1001000000200
DST2 = -1001000000201
BOT = 4242


class Perm:
    def __init__(self, admin=False, creator=False, delete=True, ban=True, post=True):
        self.is_admin = admin or creator
        self.is_creator = creator
        self.delete_messages = delete
        self.ban_users = ban
        self.post_messages = post


class Msg:
    _next = 100

    def __init__(self, text="", sender=MEMBER, chat=G, out=False, entities=None, fwd_from=None,
                 grouped=None, media=None):
        Msg._next += 1
        self.id = Msg._next
        self.message = text
        self.sender_id = sender
        self.chat_id = chat
        self.out = out
        self.entities = entities
        self.fwd_from = fwd_from
        self.grouped_id = grouped
        self.media = media


class Sent:
    def __init__(self, client, chat, text):
        self.client, self.chat, self.text = client, chat, text
        self.deleted = False

    async def delete(self):
        self.deleted = True


class FakeClient:
    def __init__(self):
        self.parse_mode = ""
        self.sent, self.deleted, self.muted, self.forwarded = [], [], [], []
        self.handlers = []
        self.entities = {}
        self.perms = {}
        self.perm_error = False
        self.fail_delete = None
        self.fail_mute = None
        self.fail_forward = None

    async def get_me(self):
        return types.User(ME, first_name="Guard")

    async def get_dialogs(self):
        return []

    def add_event_handler(self, cb, ev):
        self.handlers.append((cb, ev))

    async def send_message(self, entity, text, **kw):
        s = Sent(self, entity, text)
        s.kw = kw
        self.sent.append(s)
        return s

    async def delete_messages(self, chat, ids):
        if self.fail_delete:
            raise self.fail_delete
        self.deleted.append((chat, list(ids)))

    async def edit_permissions(self, chat, uid, **kw):
        if self.fail_mute:
            raise self.fail_mute
        self.muted.append((chat, uid, kw))

    async def get_permissions(self, chat, uid):
        if self.perm_error:
            raise ValueError("cannot tell")
        return self.perms.get((chat, uid), Perm())

    async def get_entity(self, key):
        if key in self.entities:
            return self.entities[key]
        raise ValueError(f"no entity {key!r}")

    async def get_input_entity(self, key):
        if key in self.entities or key in (DST, DST2, SRC, BOT):
            return ("peer", key)
        raise ValueError(key)

    async def forward_messages(self, peer, msgs, **kw):
        if self.fail_forward:
            raise self.fail_forward
        self.forwarded.append((peer, list(msgs), kw))

    def texts(self, chat=None):
        return [s.text for s in self.sent if chat is None or s.chat == chat]


class Ev:
    """A NewMessage-like event."""

    def __init__(self, client, msg, kind, title="Test group", reply_to=None):
        self.client = client
        self.message = msg
        self.chat_id = msg.chat_id
        self.sender_id = msg.sender_id
        self.out = msg.out
        self.raw_text = msg.message
        self.grouped_id = msg.grouped_id
        self.is_private = kind == "private"
        self.is_group = kind == "group"
        self.is_channel = kind in ("group", "channel")
        self.replies = []
        self._reply = reply_to
        self.is_reply = reply_to is not None
        self.title = title

    async def reply(self, text, **kw):
        self.replies.append(text)
        self.client.sent.append(Sent(self.client, self.chat_id, text))

    async def get_chat(self):
        return SimpleNamespace(title=self.title)

    async def get_sender(self):
        return SimpleNamespace(first_name="Ali")

    async def get_reply_message(self):
        return self._reply


class AlbumEv:
    def __init__(self, client, msgs, kind, chat):
        self.messages = msgs
        self.chat_id = chat
        self.is_private = kind == "private"
        self.is_group = False
        self.is_channel = kind == "channel"


class ActionEv:
    def __init__(self, chat, joined=False, added=False, left=False, kicked=False, action_message=True):
        self.chat_id = chat
        self.is_private = False
        self.user_joined, self.user_added, self.user_left, self.user_kicked = joined, added, left, kicked
        self.action_message = Msg("", chat=chat) if action_message else None


def make_cfg(**over):
    base = dict(
        api_id=1, api_hash="h", session="s", owner_id=OWNER, port=0, startup_delay=0,
        state_backend="file", state_file="x.json", flood_max=5, flood_window=6, spam_repeat=3,
        spam_window=60, mute_minutes=10, notice_ttl=1, ad_rules=frozenset({"url", "mention", "forward"}),
        default_features=(), hide_source=False, log_level="INFO",
    )
    base.update(over)
    return config.Config(**base)


class Base(unittest.IsolatedAsyncioTestCase):
    cfg_over = {}

    async def asyncSetUp(self):
        self.client = FakeClient()
        self.tmp = tempfile.mkdtemp()
        self.store = FileStore(os.path.join(self.tmp, "state.json"))
        self.state = State()
        self.g = bot.GroupGuard(make_cfg(**self.cfg_over), self.client, self.state, self.store, health.Health())
        await self.g.start()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.client.sent.clear()

    async def asyncTearDown(self):
        await self.g.shutdown()

    # helpers ---------------------------------------------------------------
    async def group_msg(self, text, sender=MEMBER, chat=G, **kw):
        m = Msg(text, sender=sender, chat=chat, **kw)
        ev = Ev(self.client, m, "group")
        await self.g.on_message(ev)
        return m, ev

    async def private_msg(self, text, sender=OWNER, reply_to=None, **kw):
        m = Msg(text, sender=sender, chat=sender, **kw)
        ev = Ev(self.client, m, "private", reply_to=reply_to)
        await self.g.on_message(ev)
        return m, ev

    async def drain(self):
        await asyncio.wait_for(self.g.queue.join(), 5)


class OwnerCommandTests(Base):
    async def test_status_and_help(self):
        _, ev = await self.private_msg("/status")
        self.assertIn("آنلاین", ev.replies[0])
        _, ev = await self.private_msg("/help")
        self.assertIn("addadmin", ev.replies[0])

    async def test_strangers_get_no_answer(self):
        _, ev = await self.private_msg("/status", sender=MEMBER)
        self.assertEqual(ev.replies, [])
        _, ev = await self.private_msg("/addadmin 12345", sender=ADMIN)
        self.assertEqual(ev.replies, [])
        self.assertEqual(self.state.admins, {})

    async def test_admin_management(self):
        _, ev = await self.private_msg("/addadmin 555123")
        self.assertTrue(self.state.is_admin(555123), ev.replies)
        _, ev = await self.private_msg("/admins")
        self.assertIn("555123", ev.replies[0])
        self.client.entities["@ali"] = types.User(777001, first_name="Ali", username="ali")
        await self.private_msg("/addadmin @ali")
        self.assertTrue(self.state.is_admin(777001))
        await self.private_msg("/rmadmin @ali")
        self.assertFalse(self.state.is_admin(777001))
        await self.private_msg("/rmadmin 555123")
        self.assertFalse(self.state.is_admin(555123))
        _, ev = await self.private_msg(f"/addadmin {OWNER}")
        self.assertIn("مالک", ev.replies[0])

    async def test_admin_from_forwarded_reply(self):
        fwd = Msg("hi", sender=OWNER, chat=OWNER, fwd_from=SimpleNamespace(from_id=types.PeerUser(888222)))
        self.client.entities[888222] = types.User(888222, first_name="Bob", username="bob")
        await self.private_msg("/addadmin", reply_to=fwd)
        self.assertTrue(self.state.is_admin(888222))

    async def test_channels(self):
        self.client.entities["@src"] = types.Channel(1000000100, "Source", "src")
        self.client.entities["@dst"] = types.Channel(1000000200, "Dest", "dst")
        self.client.entities["@grp"] = types.Channel(1000000300, "A group", "grp", broadcast=False)
        _, ev = await self.private_msg("/addsrc @src")
        self.assertIn(SRC, self.state.sources, ev.replies)
        _, ev = await self.private_msg("/adddst @dst")
        self.assertIn(DST, self.state.targets, ev.replies)
        _, ev = await self.private_msg("/addsrc @dst")                # a destination can't be a source
        self.assertIn("نمی‌تواند", ev.replies[0])
        self.assertNotIn(DST, self.state.sources)
        _, ev = await self.private_msg("/addsrc @grp")
        self.assertIn("کانال", ev.replies[0])
        _, ev = await self.private_msg("/addsrc @missing")
        self.assertIn("پیدا نشد", ev.replies[0])
        _, ev = await self.private_msg("/srcs")
        self.assertIn("Source", ev.replies[0])
        _, ev = await self.private_msg("/dsts")
        self.assertIn("Dest", ev.replies[0])
        await self.private_msg("/rmsrc @src")
        self.assertEqual(self.state.sources, {})
        await self.private_msg("/rmdst -1001000000200")
        self.assertEqual(self.state.targets, {})

    async def test_channel_from_forwarded_post(self):
        self.client.entities[SRC] = types.Channel(1000000100, "Private chan", None)
        fwd = Msg("post", sender=OWNER, chat=OWNER, fwd_from=SimpleNamespace(from_id=types.PeerChannel(1000000100)))
        _, ev = await self.private_msg("/addsrc", reply_to=fwd)
        self.assertIn(SRC, self.state.sources, ev.replies)

    async def test_bots(self):
        self.client.entities["@pub"] = types.User(BOT, bot=True, first_name="Pub", username="pub")
        self.client.entities["@human"] = types.User(55, bot=False, first_name="H", username="human")
        _, ev = await self.private_msg("/addbot @pub")
        self.assertIn(BOT, self.state.bots)
        self.assertIn("Start", ev.replies[0])
        _, ev = await self.private_msg("/addbot @human")
        self.assertNotIn(55, self.state.bots)
        _, ev = await self.private_msg("/bots")
        self.assertIn("@pub", ev.replies[0])
        await self.private_msg("/rmbot @pub")
        self.assertEqual(self.state.bots, {})

    async def test_group_only_command_in_private(self):
        _, ev = await self.private_msg("!فعال 5")
        self.assertIn("داخل خود گروه", ev.replies[0])

    async def test_groups_list(self):
        self.state.activate(G, "گروه اول", 3, OWNER)
        self.state.activate(G2, "گروه دوم", None, OWNER)
        self.state.set_feature(G, "links", True)
        _, ev = await self.private_msg("/groups")
        text = ev.replies[0]
        self.assertIn("گروه اول", text)
        self.assertIn("دائمی", text)
        self.assertIn("لینک✔", text)
        self.assertIn("فلود✘", text)


class OwnerIsTheAccountTests(Base):
    cfg_over = {"owner_id": ME}

    async def test_saved_messages_commands(self):
        m = Msg("/addadmin 4040", sender=ME, chat=ME, out=True)
        ev = Ev(self.client, m, "private")
        await self.g.on_message(ev)
        self.assertTrue(self.state.is_admin(4040))
        # an outgoing message to somebody else is NOT a command
        m = Msg("/addadmin 5050", sender=ME, chat=4321, out=True)
        ev = Ev(self.client, m, "private")
        await self.g.on_message(ev)
        self.assertFalse(self.state.is_admin(5050))

    async def test_group_commands_from_own_account(self):
        m = Msg("!فعال 2", sender=ME, chat=G, out=True)
        await self.g.on_message(Ev(self.client, m, "group"))
        self.assertTrue(self.state.is_active(G))


class GroupCommandTests(Base):
    async def test_owner_activates_for_days(self):
        _, ev = await self.group_msg("!فعال 7", sender=OWNER)
        self.assertTrue(self.state.is_active(G))
        self.assertAlmostEqual(self.state.remaining(G), 7 * 86400, delta=5)
        self.assertIn("✅", ev.replies[0])
        self.assertIn("7 روز", ev.replies[0])
        self.assertEqual(self.state.group(G)["title"], "Test group")
        self.assertFalse(any(self.state.group(G)[f] for f in ("links", "flood", "service")))  # all off by default

    async def test_persian_digits_and_slash(self):
        await self.group_msg("/فعال ۱۰", sender=OWNER)
        self.assertAlmostEqual(self.state.remaining(G), 10 * 86400, delta=5)

    async def test_permanent_and_off(self):
        await self.group_msg("!فعال دائم", sender=OWNER)
        self.assertTrue(self.state.is_active(G))
        self.assertIsNone(self.state.remaining(G))
        _, ev = await self.group_msg("!غیرفعال", sender=OWNER)
        self.assertFalse(self.state.is_active(G))
        self.assertIn("متوقف", ev.replies[0])
        _, ev = await self.group_msg("!غیرفعال", sender=OWNER)
        self.assertIn("از قبل", ev.replies[0])

    async def test_bad_arguments(self):
        _, ev = await self.group_msg("!فعال", sender=OWNER)
        self.assertIn("فرمت", ev.replies[0])
        _, ev = await self.group_msg("!فعال abc", sender=OWNER)
        self.assertIn("فرمت", ev.replies[0])
        _, ev = await self.group_msg("!فعال 0", sender=OWNER)
        self.assertIn("بین", ev.replies[0])
        _, ev = await self.group_msg("!فعال 5000", sender=OWNER)
        self.assertIn("بین", ev.replies[0])
        self.assertFalse(self.state.is_active(G))

    async def test_bot_admin_can_activate(self):
        self.state.add_admin(ADMIN)
        await self.group_msg("!فعال 30", sender=ADMIN)
        self.assertTrue(self.state.is_active(G))
        await self.group_msg("!فعال دائم", sender=ADMIN)
        self.assertIsNone(self.state.remaining(G))
        await self.group_msg("!غیرفعال", sender=ADMIN)
        self.assertFalse(self.state.is_active(G))

    async def test_strangers_cannot_activate(self):
        _, ev = await self.group_msg("!فعال 30", sender=MEMBER)
        self.assertEqual(ev.replies, [])
        self.assertFalse(self.state.is_active(G))

    async def test_group_creator_cannot_activate_but_can_toggle(self):
        self.client.perms[(G, CREATOR)] = Perm(creator=True)
        # not active yet -> creator is told to ask the bot owner
        _, ev = await self.group_msg("!لینک روشن", sender=CREATOR)
        self.assertIn("فعال نیست", ev.replies[0])
        self.assertFalse(self.state.group(G) and self.state.group(G)["links"])
        await self.group_msg("!فعال 30", sender=OWNER)
        self.g._throttles.clear()
        _, ev = await self.group_msg("!فعال 99", sender=CREATOR)
        self.assertIn("فقط با مالک ربات", ev.replies[0])
        self.assertAlmostEqual(self.state.remaining(G), 30 * 86400, delta=5)
        self.g._throttles.clear()
        _, ev = await self.group_msg("!لینک روشن", sender=CREATOR)
        self.assertTrue(self.state.group(G)["links"], ev.replies)
        self.g._throttles.clear()
        await self.group_msg("!فلود روشن", sender=CREATOR)
        self.g._throttles.clear()
        await self.group_msg("!سرویس روشن", sender=CREATOR)
        self.assertTrue(all(self.state.group(G)[f] for f in ("links", "flood", "service")))
        self.g._throttles.clear()
        await self.group_msg("!لینک خاموش", sender=CREATOR)
        self.assertFalse(self.state.group(G)["links"])
        self.g._throttles.clear()
        _, ev = await self.group_msg("!وضعیت", sender=CREATOR)
        self.assertIn("وضعیت", ev.replies[0])
        self.g._throttles.clear()
        _, ev = await self.group_msg("!راهنما", sender=CREATOR)
        self.assertIn("دستورهای", ev.replies[0])

    async def test_ordinary_member_toggle_ignored(self):
        await self.group_msg("!فعال 30", sender=OWNER)
        _, ev = await self.group_msg("!لینک روشن", sender=MEMBER)
        self.assertEqual(ev.replies, [])
        self.assertFalse(self.state.group(G)["links"])

    async def test_owner_toggles_even_when_inactive(self):
        _, ev = await self.group_msg("!فلود روشن", sender=OWNER)
        self.assertTrue(self.state.group(G)["flood"])
        self.assertIn("هنوز", ev.replies[0])
        self.assertFalse(self.state.feature_on(G, "flood"))
        await self.group_msg("!فعال 3", sender=OWNER)
        self.assertTrue(self.state.feature_on(G, "flood"))

    async def test_toggle_without_argument_shows_state(self):
        await self.group_msg("!فعال 3", sender=OWNER)
        _, ev = await self.group_msg("!لینک", sender=OWNER)
        self.assertIn("خاموش", ev.replies[0])

    async def test_status_text(self):
        self.client.perms[(G, ME)] = Perm(admin=True, delete=True, ban=False)
        await self.group_msg("!فعال 3", sender=OWNER)
        _, ev = await self.group_msg("!وضعیت", sender=OWNER)
        text = ev.replies[0]
        self.assertIn("فعال", text)
        self.assertIn("باقی‌مانده", text)
        self.assertIn("حذف پیام ✅", text)
        self.assertIn("محدود کردن کاربر ❌", text)

    async def test_missing_admin_rights_hint(self):
        self.client.perms[(G, ME)] = Perm()          # not an admin
        await self.group_msg("!فعال 3", sender=OWNER)
        _, ev = await self.group_msg("!لینک روشن", sender=OWNER)
        self.assertIn("ادمین", ev.replies[0])


class SecurityTests(Base):
    async def active_group(self, **features):
        self.state.activate(G, "G", 5, OWNER)
        for f, v in features.items():
            self.state.set_feature(G, f, v)

    async def test_link_removed_for_members_only(self):
        await self.active_group(links=True)
        m1, _ = await self.group_msg("look https://spam.example.com/x")
        self.assertIn((G, [m1.id]), self.client.deleted)
        self.client.deleted.clear()
        self.client.perms[(G, ADMIN + 1)] = Perm(admin=True)
        await self.group_msg("https://ok.example.com", sender=ADMIN + 1)   # a group admin
        await self.group_msg("https://ok.example.com", sender=OWNER)        # the bot owner
        self.state.add_admin(ADMIN)
        await self.group_msg("https://ok.example.com", sender=ADMIN)        # a bot admin
        await self.group_msg("hello everyone")                              # nothing to remove
        self.assertEqual(self.client.deleted, [])

    async def test_ad_kinds(self):
        await self.active_group(links=True)
        e_url, e_men, e_bold = types.MessageEntityUrl(), types.MessageEntityMention(), types.MessageEntityBold()
        cases = [
            Msg("hi", entities=[e_url]),
            Msg("join @great_channel"),
            Msg("hi", entities=[e_men]),
            Msg("forwarded", fwd_from=SimpleNamespace(from_id=types.PeerChannel(5))),
            Msg("t.me/joinus"),
        ]
        for m in cases:
            await self.g.on_message(Ev(self.client, m, "group"))
        self.assertEqual([ids[0] for _, ids in self.client.deleted], [m.id for m in cases])
        self.client.deleted.clear()
        fine = [Msg("plain text"), Msg("bold", entities=[e_bold]),
                Msg("from a person", fwd_from=SimpleNamespace(from_id=types.PeerUser(5)))]
        for m in fine:
            await self.g.on_message(Ev(self.client, m, "group"))
        self.assertEqual(self.client.deleted, [])

    async def test_nothing_happens_when_off_or_inactive(self):
        await self.active_group(links=False)
        await self.group_msg("https://spam.example.com")
        self.assertEqual(self.client.deleted, [])
        self.state.set_feature(G, "links", True)
        self.state.deactivate(G)
        await self.group_msg("https://spam.example.com")
        self.assertEqual(self.client.deleted, [])
        await self.group_msg("https://spam.example.com", chat=G2)          # unknown group
        self.assertEqual(self.client.deleted, [])

    async def test_expired_group_stops(self):
        await self.active_group(links=True)
        self.state.groups[G]["until"] = time.time() - 1
        await self.group_msg("https://spam.example.com")
        self.assertEqual(self.client.deleted, [])

    async def test_unknown_admin_status_means_hands_off(self):
        await self.active_group(links=True)
        self.client.perm_error = True
        await self.group_msg("https://spam.example.com")
        self.assertEqual(self.client.deleted, [])

    async def test_service_accounts_and_negative_senders_ignored(self):
        await self.active_group(links=True, flood=True)
        await self.group_msg("https://auto.forward.example.com", sender=777000)
        await self.group_msg("https://anon.example.com", sender=-1001000000050)
        await self.group_msg("https://anon.example.com", sender=1087968824)
        self.assertEqual(self.client.deleted, [])

    async def test_own_messages_are_never_touched(self):
        await self.active_group(links=True)
        m = Msg("https://my.own.notice.example.com", sender=ME, out=True)
        await self.g.on_message(Ev(self.client, m, "group"))
        self.assertEqual(self.client.deleted, [])

    async def test_edited_message_with_link_is_removed(self):
        await self.active_group(links=True)
        m = Msg("harmless", sender=MEMBER)
        await self.g.on_edit(Ev(self.client, Msg("now with https://spam.example.com", sender=MEMBER), "group"))
        self.assertEqual(len(self.client.deleted), 1)

    async def test_link_notice_is_posted_and_deleted(self):
        await self.active_group(links=True)
        await self.group_msg("https://spam.example.com")
        notice = [s for s in self.client.sent if "ممنوع" in s.text]
        self.assertEqual(len(notice), 1)
        self.assertEqual(notice[0].kw["parse_mode"], "md")
        self.assertIn("tg://user?id=", notice[0].text)
        await asyncio.sleep(1.2)
        self.assertTrue(notice[0].deleted)

    async def test_no_notice_when_ttl_zero(self):
        self.g.cfg = make_cfg(notice_ttl=0)
        await self.active_group(links=True)
        await self.group_msg("https://spam.example.com")
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(self.client.sent, [])

    async def test_flood_deletes_and_mutes(self):
        await self.active_group(flood=True)
        msgs = []
        for i in range(6):
            m, _ = await self.group_msg(f"message number {i}")
            msgs.append(m.id)
        self.assertEqual(len(self.client.deleted), 1)
        self.assertEqual(self.client.deleted[0], (G, msgs))
        (chat, uid, kw), = self.client.muted
        self.assertEqual((chat, uid), (G, MEMBER))
        self.assertIs(kw["send_messages"], False)
        self.assertIsNotNone(kw["until_date"])
        self.assertGreater(kw["until_date"].timestamp(), time.time() + 9 * 60)
        self.assertEqual(sum("محدود شد" in s.text for s in self.client.sent), 1)

    async def test_spam_repeat(self):
        await self.active_group(flood=True)
        for _ in range(3):
            await self.group_msg("buy cheap stuff at my shop")
        self.assertEqual(len(self.client.muted), 1)
        self.assertIn("تکراری", self.client.sent[-1].text)

    async def test_admins_and_owner_may_flood(self):
        await self.active_group(flood=True)
        self.client.perms[(G, ADMIN + 1)] = Perm(admin=True)
        for i in range(12):
            await self.group_msg(f"x{i}", sender=ADMIN + 1)
            await self.group_msg(f"y{i}", sender=OWNER)
        self.assertEqual((self.client.deleted, self.client.muted), ([], []))

    async def test_flood_without_rights_falls_back(self):
        await self.active_group(flood=True)
        self.client.fail_mute = errors.ChatAdminRequiredError()
        self.client.fail_delete = errors.ChatAdminRequiredError()
        for i in range(6):
            await self.group_msg(f"message number {i}")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        texts = " ".join(self.client.texts())
        self.assertIn("ادمین", texts)                      # the "make me admin" hint (once)
        self.assertEqual(texts.count("باید من را ادمین"), 1)
        for i in range(30):
            await self.group_msg(f"again {i}")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(" ".join(self.client.texts()).count("باید من را ادمین"), 1)   # throttled

    async def test_join_leave_messages(self):
        await self.active_group(service=True)
        for kw in ({"joined": True}, {"added": True}, {"left": True}, {"kicked": True}):
            ev = ActionEv(G, **kw)
            await self.g.on_chat_action(ev)
            self.assertEqual(self.client.deleted[-1], (G, [ev.action_message.id]))
        n = len(self.client.deleted)
        await self.g.on_chat_action(ActionEv(G, joined=True, action_message=False))   # no message to delete
        await self.g.on_chat_action(ActionEv(G))                                       # not a join/leave
        self.state.set_feature(G, "service", False)
        await self.g.on_chat_action(ActionEv(G, joined=True))
        self.state.set_feature(G, "service", True)
        await self.g.on_chat_action(ActionEv(G2, joined=True))                         # other group
        self.assertEqual(len(self.client.deleted), n)

    async def test_commands_do_not_bypass_flood(self):
        await self.active_group(flood=True)
        for i in range(6):
            await self.group_msg(f"!status {i}")   # a member spamming a command word
        self.assertEqual(len(self.client.muted), 1)


class ForwardTests(Base):
    async def setUp2(self, **over):
        self.state.add_source(SRC, {"title": "Source", "username": "src", "hash": 1})
        self.state.add_target(DST, {"title": "Dest", "username": "dst", "hash": 2})
        self.state.add_target(DST2, {"title": "Dest2", "username": None, "hash": 3})

    async def test_channel_posts_are_forwarded(self):
        await self.setUp2()
        m = Msg("news!", sender=None, chat=SRC)
        await self.g.on_message(Ev(self.client, m, "channel"))
        await self.drain()
        self.assertEqual([p for p, _, _ in self.client.forwarded], [("peer", DST), ("peer", DST2)])
        self.assertEqual(self.client.forwarded[0][1], [m])
        self.assertEqual(self.client.forwarded[0][2], {})         # label kept by default

    async def test_hide_source_option(self):
        self.g.cfg = make_cfg(hide_source=True)
        await self.setUp2()
        await self.g.on_message(Ev(self.client, Msg("n", sender=None, chat=SRC), "channel"))
        await self.drain()
        self.assertEqual(self.client.forwarded[0][2], {"drop_author": True})

    async def test_other_channels_and_groups_are_ignored(self):
        await self.setUp2()
        await self.g.on_message(Ev(self.client, Msg("n", sender=None, chat=-1001000000999), "channel"))
        await self.g.on_message(Ev(self.client, Msg("n", sender=None, chat=DST), "channel"))   # a destination
        await self.drain()
        self.assertEqual(self.client.forwarded, [])

    async def test_albums_stay_together(self):
        await self.setUp2()
        msgs = [Msg("a", sender=None, chat=SRC, grouped=9), Msg("", sender=None, chat=SRC, grouped=9)]
        for m in msgs:                                   # the per-message events are skipped...
            await self.g.on_message(Ev(self.client, m, "channel"))
        await self.g.on_album(AlbumEv(self.client, msgs, "channel", SRC))     # ...the album event does the work
        await self.drain()
        self.assertEqual(len(self.client.forwarded), 2)
        self.assertEqual(self.client.forwarded[0][1], msgs)

    async def test_duplicate_delivery_is_ignored(self):
        await self.setUp2()
        m = Msg("n", sender=None, chat=SRC)
        await self.g.on_message(Ev(self.client, m, "channel"))
        await self.g.on_message(Ev(self.client, m, "channel"))
        await self.drain()
        self.assertEqual(len(self.client.forwarded), 2)           # two destinations, once each

    async def test_bot_messages_are_published(self):
        await self.setUp2()
        self.state.add_bot(BOT, "@pub")
        m, _ = await self.private_msg("Please publish this", sender=BOT)
        await self.drain()
        self.assertEqual(len(self.client.forwarded), 2)
        self.assertEqual(self.client.forwarded[0][2], {"drop_author": True})   # no 'forwarded from' header
        self.assertEqual(self.client.forwarded[0][1], [m])

    async def test_unknown_bots_and_users_are_not_published(self):
        await self.setUp2()
        self.state.add_bot(BOT, "@pub")
        await self.private_msg("spam", sender=BOT + 1)
        await self.private_msg("hello", sender=MEMBER)
        m = Msg("I am out", sender=ME, chat=BOT, out=True)           # our own message to the bot
        await self.g.on_message(Ev(self.client, m, "private"))
        await self.drain()
        self.assertEqual(self.client.forwarded, [])

    async def test_bot_album(self):
        await self.setUp2()
        self.state.add_bot(BOT, "@pub")
        msgs = [Msg("p1", sender=BOT, chat=BOT, grouped=5), Msg("", sender=BOT, chat=BOT, grouped=5)]
        for m in msgs:
            await self.g.on_message(Ev(self.client, m, "private"))
        await self.g.on_album(AlbumEv(self.client, msgs, "private", BOT))
        await self.drain()
        self.assertEqual(len(self.client.forwarded), 2)
        self.assertEqual(self.client.forwarded[0][1], msgs)

    async def test_no_destination_tells_the_owner_once(self):
        self.state.add_bot(BOT, "@pub")
        await self.private_msg("one", sender=BOT)
        await self.private_msg("two", sender=BOT)
        await self.drain()
        told = [s for s in self.client.sent if s.chat == OWNER and "مقصد" in s.text]
        self.assertEqual(len(told), 1)

    async def test_failures_are_reported_to_the_owner(self):
        await self.setUp2()
        self.client.fail_forward = errors.ChatAdminRequiredError()
        await self.g.on_message(Ev(self.client, Msg("n", sender=None, chat=SRC), "channel"))
        await self.g.on_message(Ev(self.client, Msg("n2", sender=None, chat=SRC), "channel"))
        await self.drain()
        told = [s for s in self.client.sent if s.chat == OWNER and "انجام نشد" in s.text]
        self.assertEqual(len(told), 1)
        self.assertIn("Dest", told[0].text)

    async def test_flood_wait_is_retried(self):
        await self.setUp2()
        calls = {"n": 0}
        real = self.client.forward_messages

        async def flaky(peer, msgs, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise errors.FloodWaitError(0)
            return await real(peer, msgs, **kw)

        self.client.forward_messages = flaky
        await self.g.on_message(Ev(self.client, Msg("n", sender=None, chat=SRC), "channel"))
        await self.drain()
        self.assertEqual(len(self.client.forwarded), 2)


class PersistenceTests(Base):
    async def test_state_is_saved_on_shutdown_and_reloaded(self):
        await self.group_msg("!فعال 12", sender=OWNER)
        await self.private_msg("/addadmin 4040")
        await self.g.shutdown()
        text = await self.store.load()
        again = State.from_json(text)
        self.assertTrue(again.is_active(G))
        self.assertTrue(again.is_admin(4040))
        self.assertEqual(again.group(G)["title"], "Test group")

    async def test_saver_writes_after_a_pause(self):
        await self.private_msg("/addadmin 4041")
        await asyncio.sleep(2.4)
        self.assertTrue(os.path.exists(self.store.path))
        with open(self.store.path, encoding="utf-8") as fh:
            self.assertIn("4041", fh.read())

    async def test_expiry_notifies_owner(self):
        self.state.activate(G, "Old group", 1, OWNER)
        self.state.groups[G]["until"] = time.time() - 5
        for cid, title in self.state.expire_due():
            await self.g.notify_owner(f"gone {title}")
        self.assertTrue(any("Old group" in t for t in self.client.texts(OWNER)))
        self.assertFalse(self.state.is_active(G))


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_registers_handlers_and_says_hello(self):
        client = FakeClient()
        g = bot.GroupGuard(make_cfg(), client, State(), FileStore("/nonexistent/x.json"), health.Health())
        await g.start()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        names = sorted(cb.__name__ for cb, _ in client.handlers)
        self.assertEqual(names, ["on_album", "on_chat_action", "on_edit", "on_message"])
        hello = [s for s in client.sent if s.chat == OWNER]
        self.assertEqual(len(hello), 1)
        self.assertTrue(hello[0].kw["silent"])
        self.assertIsNone(client.parse_mode)
        await g.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=1)
