"""Shared helpers for the behaviour tests: a tiny fake Telethon client, fake events and a base class.

They check GroupGuard's own logic (roles, activation, rules, forwarding, moderation). They cannot prove
that the real Telegram API accepts every call - try the bot in a test group first.
"""
import asyncio
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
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
import delivery  # noqa: E402
import health  # noqa: E402
from state import State  # noqa: E402
from store import FileStore  # noqa: E402

# the bot looks at its sources by itself 5 seconds after the start; the tests do that explicitly (_poll_once)
delivery.POLL_FIRST_DELAY = 3600.0

OWNER = 1000
ME = 999
ADMIN = 555
CREATOR = 777
MEMBER = 321
G = -1001000000001       # a supergroup
G2 = -1001000000002
SRC = -1001000000100
SRC2 = -1001000000101
DST = -1001000000200
DST2 = -1001000000201
BOT = 4242


class Perm:
    def __init__(self, admin=False, creator=False, delete=True, ban=True, post=True, invite=True):
        self.is_admin = admin or creator
        self.is_creator = creator
        self.delete_messages = delete
        self.ban_users = ban
        self.post_messages = post
        self.invite_users = invite


def inline(*rows):
    """An inline keyboard. Every row is a list of buttons: a (text, data) pair becomes a callback
    button (data may be str or bytes); a ready-made button object is used as it is."""
    out = []
    for row in rows:
        buttons = []
        for b in row:
            if isinstance(b, tuple):
                text, data = b
                buttons.append(types.KeyboardButtonCallback(text, data.encode() if isinstance(data, str) else data))
            else:
                buttons.append(b)
        out.append(types.KeyboardButtonRow(buttons))
    return types.ReplyInlineMarkup(out)


class Msg:
    _next = 100

    def __init__(self, text="", sender=MEMBER, chat=G, out=False, entities=None, fwd_from=None,
                 grouped=None, media=None, name="Ali", reply_markup=None, date=None, reply_to=None, blob=None):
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
        self.name = name
        self.reply_markup = reply_markup
        self.date = date or datetime.now(timezone.utc)
        self.reply_to = reply_to            # a header with `reply_to_msg_id` (see reply_header)
        self.blob = blob                    # what download_media gives (a backup file, for example)

    @property
    def photo(self):
        return getattr(self.media, "photo", None) if self.media is not None else None

    @property
    def document(self):
        return getattr(self.media, "document", None) if self.media is not None else None

    async def get_sender(self):
        return SimpleNamespace(first_name=self.name)

    async def download_media(self, file=None):
        return self.blob


def reply_header(msg_id):
    """What a channel post that answers another post carries."""
    return SimpleNamespace(reply_to_msg_id=msg_id)


class Sent:
    def __init__(self, client, chat, text):
        self.client, self.chat, self.text = client, chat, text
        self.deleted = False
        self.kw = {}
        self.id = None

    async def delete(self):
        self.deleted = True


class TotalList(list):
    """What Telethon's get_messages gives: a list that also knows how many messages the chat has."""
    total = 0


class FakeClient:
    def __init__(self):
        self.parse_mode = ""
        self.sent, self.deleted, self.muted, self.forwarded = [], [], [], []
        self.banned, self.unbanned, self.kicked, self.files, self.requests = [], [], [], [], []
        self.handlers = []
        self.entities = {}
        self.perms = {}
        self.perm_error = False
        self.perm_exc = None       # raised by get_permissions (e.g. UserNotParticipantError)
        self.perm_calls = []       # (chat, user) of every get_permissions call
        self.fail_delete = None
        self.fail_mute = None
        self.fail_forward = None
        self.fail_ban = None
        self.fail_kick = None
        self.fail_request = {}     # request class name -> exception to raise
        self.responses = {}        # request class name -> value (or a function of the request)
        # Saved Messages, and what Telegram holds back as "scheduled" messages
        self.saved = {}            # message id -> Msg   (this account's Saved Messages)
        self.scheduled = []        # [{"id", "peer", "date" (aware datetime), "how", "msg"}]
        self.fail_schedule = None  # raised when a message is scheduled
        self.fail_saved = None     # raised when something is put into Saved Messages
        self._saved_id = 9000
        self._sched_id = 5000
        self.chats = {}            # chat id -> {message id: Msg}   (the messages of other chats, e.g. a robot's)
        self.fail_get = None       # raised when messages of another chat are read
        self.fail_send = None      # raised by send_message / send_file (to another chat than the owner's)
        self.fail_edit = None      # raised by edit_message
        self.edits = []            # (chat, message id, text, kw) of every edit_message
        self._out_id = 70000

    async def get_me(self):
        return types.User(ME, first_name="Guard")

    async def get_dialogs(self):
        return []

    def add_event_handler(self, cb, ev):
        self.handlers.append((cb, ev))

    def _save(self, msg, forwarded):
        """Put a copy of a message into Saved Messages."""
        if self.fail_saved:
            raise self.fail_saved
        self._saved_id += 1
        m = Msg(msg.message, sender=ME, chat=ME, entities=msg.entities,
                fwd_from=msg.fwd_from if forwarded else None, media=msg.media)
        m.id = self._saved_id
        self.saved[m.id] = m
        return m

    async def send_message(self, entity, text, **kw):
        if entity == "me" and not isinstance(text, str):          # a copy of a message into Saved Messages
            return self._save(text, False)
        if kw.get("schedule") is not None:
            if self.fail_schedule:
                raise self.fail_schedule
            self._sched_id += 1
            self.scheduled.append({"id": self._sched_id, "peer": entity, "date": kw["schedule"],
                                   "how": "copy", "msg": text})
            s = Sent(self, entity, text)
            s.kw, s.id = kw, self._sched_id
            self.sent.append(s)
            return s
        if self.fail_send and isinstance(entity, tuple):          # a post into a channel (a peer), not a notice
            raise self.fail_send
        s = Sent(self, entity, text)
        s.kw = kw
        self._out_id += 1
        s.id = self._out_id
        self.sent.append(s)
        return s

    async def edit_message(self, entity, message=None, text=None, **kw):
        if self.fail_edit:
            raise self.fail_edit
        mid = getattr(message, "id", message)
        self.edits.append((entity, mid, text, kw))
        for s in self.sent:
            if s.id == mid and s.chat == entity:
                s.text = text
        return SimpleNamespace(id=mid)

    def add_msg(self, msg):
        """Remember a message of a chat, so that it can be read again (get_messages)."""
        self.chats.setdefault(msg.chat_id, {})[msg.id] = msg

    async def get_messages(self, entity, ids=None, limit=None, offset_id=0, reverse=False, min_id=0, max_id=0, **kw):
        if isinstance(entity, tuple) and len(entity) == 2 and entity[0] == "peer":
            entity = entity[1]                                    # what get_input_entity gives
        elif isinstance(entity, types.Channel):
            entity = -(10 ** 12 + entity.id)                      # a channel object -> its marked id
        elif isinstance(entity, types.InputPeerChannel):
            entity = -(10 ** 12 + entity.channel_id)              # what the bot builds from a stored access hash
        if entity != "me":
            if self.fail_get:
                raise self.fail_get
            chat = self.chats.get(entity, {})
            if ids is not None:
                if isinstance(ids, (list, tuple)):
                    return [chat.get(i) for i in ids]
                return chat.get(ids)
            keys = sorted(chat, reverse=not reverse)             # newest first (oldest first if reverse)
            if offset_id:                                         # exclusive, as in Telethon
                keys = [k for k in keys if (k > offset_id if reverse else k < offset_id)]
            if min_id:
                keys = [k for k in keys if k > min_id]
            if max_id:
                keys = [k for k in keys if k < max_id]
            found = TotalList(chat[k] for k in (keys[:limit] if limit else keys))
            found.total = len(chat)
            return found
        if ids is not None:
            if isinstance(ids, (list, tuple)):
                return [self.saved.get(i) for i in ids]
            return self.saved.get(ids)
        newest = [self.saved[k] for k in sorted(self.saved, reverse=True)]
        return newest[:limit] if limit else newest

    async def send_file(self, peer, file, **kw):
        if self.fail_send and isinstance(peer, tuple):
            raise self.fail_send
        if kw.get("schedule") is not None:
            if self.fail_schedule:
                raise self.fail_schedule
            self._sched_id += 1
            self.scheduled.append({"id": self._sched_id, "peer": peer, "date": kw["schedule"],
                                   "how": "file", "msg": file})
        self.files.append((peer, file, kw))
        if isinstance(file, (list, tuple)):                       # an album: one message per file
            caps = kw.get("caption")
            out = []
            for i, _f in enumerate(file):
                s = Sent(self, peer, caps[i] if isinstance(caps, (list, tuple)) and i < len(caps) else caps)
                self._out_id += 1
                s.id = self._out_id
                s.kw = kw
                out.append(s)
            self.sent.extend(out)
            return out
        s = Sent(self, peer, kw.get("caption"))
        self._out_id += 1
        s.id = self._out_id
        s.kw = kw
        self.sent.append(s)
        return s

    async def delete_messages(self, chat, ids):
        if self.fail_delete:
            raise self.fail_delete
        self.deleted.append((chat, list(ids)))

    async def edit_permissions(self, chat, uid, **kw):
        if kw.get("view_messages") is False:          # a ban
            if self.fail_ban:
                raise self.fail_ban
            self.banned.append((chat, uid))
            return
        if kw.get("view_messages") is True:           # lifting a ban
            self.unbanned.append((chat, uid))
            return
        if self.fail_mute:
            raise self.fail_mute
        self.muted.append((chat, uid, kw))

    async def kick_participant(self, chat, uid):
        if self.fail_kick:
            raise self.fail_kick
        self.kicked.append((chat, uid))

    async def get_permissions(self, chat, uid):
        self.perm_calls.append((chat, uid))
        if self.perm_exc is not None:
            raise self.perm_exc
        if self.perm_error:
            raise ValueError("cannot tell")
        return self.perms.get((chat, uid), Perm())

    async def get_entity(self, key):
        if key in self.entities:
            return self.entities[key]
        raise ValueError(f"no entity {key!r}")

    async def get_input_entity(self, key):
        if key in self.entities or key in (DST, DST2, SRC, SRC2, BOT):
            return ("peer", key)
        raise ValueError(key)

    async def forward_messages(self, peer, msgs, **kw):
        if self.fail_forward:
            raise self.fail_forward
        many = isinstance(msgs, (list, tuple))
        lst = list(msgs) if many else [msgs]
        if peer == "me":                                          # into Saved Messages
            copies = [self._save(m, True) for m in lst]
            self.forwarded.append((peer, lst, kw))
            return copies if many else copies[0]
        if kw.get("schedule") is not None:
            if self.fail_schedule:
                raise self.fail_schedule
            self._sched_id += 1
            self.scheduled.append({"id": self._sched_id, "peer": peer, "date": kw["schedule"],
                                   "how": "forward", "msg": lst[0]})
            self.forwarded.append((peer, lst, kw))
            return SimpleNamespace(id=self._sched_id)
        self.forwarded.append((peer, lst, kw))

    async def __call__(self, request):
        name = type(request).__name__
        self.requests.append(request)
        if name in self.fail_request:
            raise self.fail_request[name]
        res = self.responses.get(name)
        if callable(res):
            res = res(request)
        if res is not None:
            return res
        if name == "GetScheduledHistoryRequest":
            return SimpleNamespace(messages=[SimpleNamespace(id=x["id"], date=x["date"])
                                             for x in self.scheduled if x["peer"] == request.peer])
        if name == "DeleteScheduledMessagesRequest":
            self.scheduled = [x for x in self.scheduled
                              if not (x["peer"] == request.peer and x["id"] in request.id)]
            return SimpleNamespace()
        if name == "GetFullChannelRequest":
            return SimpleNamespace(full_chat=SimpleNamespace(linked_chat_id=None))
        if name == "DeleteParticipantHistoryRequest":
            return SimpleNamespace(offset=0)
        if name == "GetChatInviteImportersRequest":
            return SimpleNamespace(importers=[], users=[])
        return SimpleNamespace()

    # test helpers --------------------------------------------------------
    def texts(self, chat=None):
        return [s.text for s in self.sent if chat is None or s.chat == chat]

    def requests_of(self, name):
        return [r for r in self.requests if type(r).__name__ == name]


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
        self.reply_kw = []
        self._reply = reply_to
        self.is_reply = reply_to is not None
        self.title = title

    async def reply(self, text, **kw):
        self.replies.append(text)
        self.reply_kw.append(kw)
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
    def __init__(self, chat, joined=False, added=False, left=False, kicked=False, action_message=True,
                 users=None, added_by=None, title="Test group"):
        self.chat_id = chat
        self.is_private = False
        self.user_joined, self.user_added, self.user_left, self.user_kicked = joined, added, left, kicked
        self.action_message = Msg("", chat=chat) if action_message else None
        self._users = list(users or [])
        self.user_ids = [u.id for u in self._users]
        self.added_by = added_by
        self.title = title

    async def get_users(self):
        return list(self._users)

    async def get_chat(self):
        return SimpleNamespace(title=self.title)


def make_cfg(**over):
    base = dict(
        api_id=1, api_hash="h", session="s", owner_id=OWNER, port=0, startup_delay=0,
        state_backend="file", state_file="x.json", flood_max=5, flood_window=6, spam_repeat=3,
        spam_window=60, mute_minutes=10, notice_ttl=1, ad_rules=frozenset({"url", "mention", "forward"}),
        default_features=(), hide_source=False, log_level="INFO",
        publish_gap=0.0,            # the tests must not wait between two posts (the pacing has its own tests)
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
    async def group_msg(self, text, sender=MEMBER, chat=G, reply_to=None, **kw):
        m = Msg(text, sender=sender, chat=chat, **kw)
        ev = Ev(self.client, m, "group", reply_to=reply_to)
        await self.g.on_message(ev)
        return m, ev

    async def private_msg(self, text, sender=OWNER, reply_to=None, **kw):
        m = Msg(text, sender=sender, chat=sender, **kw)
        self.client.add_msg(m)
        ev = Ev(self.client, m, "private", reply_to=reply_to)
        await self.g.on_message(ev)
        return m, ev

    async def drain(self):
        await asyncio.wait_for(self.g.queue.join(), 5)

    def activate(self, chat=G, days=5, **features):
        """Make the bot active in a group and switch the given features on/off."""
        self.state.activate(chat, "G", days, OWNER)
        for f, v in features.items():
            if f in ("joinreq_auto",):
                self.state.set_value(chat, f, v)
            else:
                self.state.set_feature(chat, f, v)

    def let_me_admin(self, chat=G, **kw):
        self.client.perms[(chat, ME)] = Perm(admin=True, **kw)

    def throttles_off(self):
        self.g._throttles.clear()
