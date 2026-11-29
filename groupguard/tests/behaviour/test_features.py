"""Behaviour tests for the group features added in version 2 (fake Telethon, no network).

Run:  python tests/behaviour/test_features.py
"""
import asyncio
import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import (ADMIN, CREATOR, G, G2, ME, MEMBER, OWNER, ActionEv, Base, Ev, Msg, Perm,  # noqa: E402
                   errors, make_cfg, types)

import cas  # noqa: E402

PHOTO = types.MessageMediaPhoto(types.Photo(1))
SPAM = "Earn money fast with our crypto signals, join the vip group today and get 500 dollars bonus"
SPAM2 = "EARN money fast with our crypto signals!!! join the VIP group today and get 900 dollars bonus"


class FeatureBase(Base):
    async def tick(self, seconds=0.05):
        await asyncio.sleep(seconds)

    def deleted_ids(self):
        return [i for _, ids in self.client.deleted for i in ids]

    def notices(self, word):
        return [s for s in self.client.sent if word in s.text]

    async def join(self, user, chat=G, **kw):
        ev = ActionEv(chat, joined=True, users=[user], **kw)
        await self.g.on_chat_action(ev)
        await self.tick()
        return ev


# =============================================================== 1. hidden links
class EvasionLinkTests(FeatureBase):
    async def test_hidden_links_are_removed(self):
        self.activate(links=True)
        texts = ["join t . me / mychannel", "join t​.me/mychannel", "visit example dot com",
                 "visit example[.]com", "تی دات می / mychannel", "see example . com", "ＨＴＴＰＳ://evil.example"]
        for t in texts:
            await self.group_msg(t)
        self.assertEqual(len(self.client.deleted), len(texts))

    async def test_normal_sentences_stay(self):
        self.activate(links=True)
        for t in ("I read it. Live music is nice", "the .com extension is old", "e.g. this one", "سلام. خوبی؟"):
            await self.group_msg(t)
        self.assertEqual(self.client.deleted, [])


# ================================================================ 2. spam signals
class SignalRuleTests(FeatureBase):
    async def test_too_many_emoji(self):
        self.activate(signals=True)
        m, _ = await self.group_msg("😀" * 20)
        self.assertEqual(self.client.deleted, [(G, [m.id])])
        self.client.deleted.clear()
        await self.group_msg("😀" * 5 + " nice")
        self.assertEqual(self.client.deleted, [])

    async def test_many_mentions_links_and_spaced_letters(self):
        self.activate(signals=True)
        for text in ("@aaaaaa @bbbbbb @cccccc @dddddd", "https://a.example https://b.example https://c.example",
                     "س ل ا م خ و ب ی"):
            m, _ = await self.group_msg(text)
            self.assertIn(m.id, self.deleted_ids(), text)

    async def test_switch_off_means_nothing_happens(self):
        self.activate(signals=False)
        await self.group_msg("😀" * 40)
        self.assertEqual(self.client.deleted, [])

    async def test_admins_and_trusted_are_exempt(self):
        self.activate(signals=True)
        self.client.perms[(G, ADMIN + 1)] = Perm(admin=True)
        await self.group_msg("😀" * 40, sender=ADMIN + 1)
        await self.group_msg("😀" * 40, sender=OWNER)
        self.state.trust(G, MEMBER)
        await self.group_msg("😀" * 40, sender=MEMBER)
        self.assertEqual(self.client.deleted, [])

    async def test_bare_file_from_a_brand_new_member(self):
        self.activate(signals=True)
        await self.join(types.User(MEMBER, first_name="New"))
        m, _ = await self.group_msg("", media=PHOTO)
        self.assertEqual(self.client.deleted, [(G, [m.id])])
        self.client.deleted.clear()
        await self.group_msg("look at this", media=PHOTO)                  # with a caption: fine
        await self.group_msg("", media=PHOTO, sender=MEMBER + 1)           # somebody we did not see joining
        self.assertEqual(self.client.deleted, [])
        self.g._joined[(G, MEMBER)] -= 3600                                # an hour later: fine
        await self.group_msg("", media=PHOTO)
        self.assertEqual(self.client.deleted, [])

    async def test_edited_message_is_checked_too(self):
        self.activate(signals=True)
        await self.g.on_edit(self.edit_ev("😀" * 30))
        self.assertEqual(len(self.client.deleted), 1)

    def edit_ev(self, text):
        from fakes import Ev
        return Ev(self.client, Msg(text), "group")


# ================================================================ 5. banned alphabets
class AlphabetTests(FeatureBase):
    async def test_cyrillic_and_chinese_are_removed(self):
        self.activate(alphabet=True)
        for text in ("привет всем друзья", "你好世界你好", "hello привет"):
            m, _ = await self.group_msg(text)
            self.assertIn(m.id, self.deleted_ids(), text)

    async def test_persian_and_english_are_fine(self):
        self.activate(alphabet=True)
        for text in ("سلام دوستان", "hello there", "hello п", "مرسی 😀"):
            await self.group_msg(text)
        self.assertEqual(self.client.deleted, [])

    async def test_the_banned_alphabets_can_be_changed(self):
        self.g.cfg = make_cfg(banned_scripts=frozenset({"greek"}))
        self.activate(alphabet=True)
        await self.group_msg("привет всем друзья")
        self.assertEqual(self.client.deleted, [])
        await self.group_msg("γεια σας φίλοι")
        self.assertEqual(len(self.client.deleted), 1)


# ============================================================ 3. learn from an admin
class LearnSpamTests(FeatureBase):
    async def test_marking_a_spam_message(self):
        self.activate(similar=True)
        bad = Msg(SPAM, sender=666)
        _, ev = await self.group_msg("!اسپمه", sender=OWNER, reply_to=bad)
        self.assertEqual(len(self.state.samples(G)), 1)
        self.assertIn(bad.id, self.deleted_ids())                           # the spam is gone
        self.assertEqual([(c, u) for c, u, _ in self.client.muted], [(G, 666)])   # and the sender is quiet
        self.assertTrue(self.notices("یاد گرفتم"))
        # later somebody else posts almost the same text
        self.client.deleted.clear()
        m, _ = await self.group_msg(SPAM2, sender=667)
        self.assertEqual(self.client.deleted, [(G, [m.id])])
        self.assertIn(667, [u for _, u, _ in self.client.muted])
        # an ordinary message is left alone
        self.client.deleted.clear()
        await self.group_msg("Hello everyone, who is coming to the meeting tomorrow evening?", sender=668)
        self.assertEqual(self.client.deleted, [])

    async def test_samples_are_learned_even_when_the_switch_is_off(self):
        self.activate(similar=False)
        await self.group_msg("!اسپمه", sender=OWNER, reply_to=Msg(SPAM, sender=666))
        self.assertEqual(len(self.state.samples(G)), 1)
        self.assertTrue(self.notices("!شبیه روشن"))
        self.client.deleted.clear()
        await self.group_msg(SPAM2, sender=667)
        self.assertEqual(self.client.deleted, [])                           # not enforced yet
        self.state.set_feature(G, "similar", True)
        await self.group_msg(SPAM2, sender=667)
        self.assertEqual(len(self.client.deleted), 1)

    async def test_a_creator_can_teach_too(self):
        self.activate(similar=True)
        self.client.perms[(G, CREATOR)] = Perm(creator=True)
        await self.group_msg("!اسپمه", sender=CREATOR, reply_to=Msg(SPAM, sender=666))
        self.assertEqual(len(self.state.samples(G)), 1)

    async def test_admins_cannot_be_marked(self):
        self.activate(similar=True)
        self.client.perms[(G, 700)] = Perm(admin=True)
        _, ev = await self.group_msg("!اسپمه", sender=OWNER, reply_to=Msg(SPAM, sender=700))
        self.assertIn("ادمین", ev.replies[0])
        self.assertEqual(self.state.samples(G), [])
        self.assertEqual(self.client.deleted, [])
        _, ev = await self.group_msg("!اسپمه", sender=OWNER, reply_to=Msg(SPAM, sender=ADMIN))     # unknown status
        self.state.add_admin(ADMIN)
        _, ev = await self.group_msg("!اسپمه", sender=OWNER, reply_to=Msg(SPAM, sender=ADMIN))
        self.assertIn("ادمین", ev.replies[0])

    async def test_short_text_is_not_learned_but_still_removed(self):
        self.activate(similar=True)
        bad = Msg("buy now", sender=666)
        await self.group_msg("!اسپمه", sender=OWNER, reply_to=bad)
        self.assertEqual(self.state.samples(G), [])
        self.assertIn(bad.id, self.deleted_ids())

    async def test_status_and_forget(self):
        self.activate(similar=True)
        _, ev = await self.group_msg("!اسپمه", sender=OWNER)
        self.assertIn("0 نمونه", ev.replies[0])
        await self.group_msg("!اسپمه", sender=OWNER, reply_to=Msg(SPAM, sender=666))
        _, ev = await self.group_msg("!اسپمه پاک", sender=OWNER)
        self.assertIn("فراموش", ev.replies[0])
        self.assertEqual(self.state.samples(G), [])
        self.client.deleted.clear()
        await self.group_msg(SPAM2, sender=667)
        self.assertEqual(self.client.deleted, [])

    async def test_members_cannot_use_it(self):
        self.activate(similar=True)
        _, ev = await self.group_msg("!اسپمه", sender=MEMBER, reply_to=Msg(SPAM, sender=666))
        self.assertEqual(ev.replies, [])
        self.assertEqual(self.state.samples(G), [])


# =============================================================== 6. anti-channel
class AntiChannelTests(FeatureBase):
    CH = -1001000000555

    async def test_a_foreign_channel_is_removed(self):
        self.activate(antichannel=True)
        m, _ = await self.group_msg("buy my stuff", sender=self.CH)
        self.assertEqual(self.client.deleted, [(G, [m.id])])
        self.assertTrue(self.notices("به‌نام کانال"))

    async def test_the_group_itself_and_its_linked_channel_are_fine(self):
        self.activate(antichannel=True)
        self.client.responses["GetFullChannelRequest"] = SimpleNamespace(
            full_chat=SimpleNamespace(linked_chat_id=1000000555))
        await self.group_msg("post of our own channel", sender=self.CH)
        await self.group_msg("an anonymous admin writes", sender=G)
        await self.group_msg("automatic forward", sender=777000)
        self.assertEqual(self.client.deleted, [])
        await self.group_msg("another channel", sender=-1001000000777)
        self.assertEqual(len(self.client.deleted), 1)

    async def test_when_the_link_is_unknown_hands_off(self):
        self.activate(antichannel=True)
        self.client.fail_request["GetFullChannelRequest"] = errors.ChatAdminRequiredError()
        await self.group_msg("who am I", sender=self.CH)
        self.assertEqual(self.client.deleted, [])

    async def test_off_means_nothing(self):
        self.activate(antichannel=False)
        await self.group_msg("hi", sender=self.CH)
        self.assertEqual(self.client.deleted, [])


# ===================================================================== 7. trusted
class TrustTests(FeatureBase):
    async def test_trust_a_person_by_reply(self):
        self.activate(links=True)
        target = Msg("hello", sender=MEMBER)
        _, ev = await self.group_msg("!اعتماد", sender=OWNER, reply_to=target)
        self.assertTrue(self.state.is_trusted(G, MEMBER), ev.replies)
        await self.group_msg("see https://shop.example.com", sender=MEMBER)
        self.assertEqual(self.client.deleted, [])
        _, ev = await self.group_msg("!اعتماد لغو", sender=OWNER, reply_to=target)
        self.assertIn("برداشته", ev.replies[0])
        await self.group_msg("see https://shop.example.com", sender=MEMBER)
        self.assertEqual(len(self.client.deleted), 1)

    async def test_for_some_hours_only(self):
        self.activate(links=True)
        target = Msg("hello", sender=MEMBER)
        await self.group_msg("!اعتماد 24", sender=OWNER, reply_to=target)
        until = self.state.group(G)["trusted"][str(MEMBER)]
        self.assertAlmostEqual(until, time.time() + 24 * 3600, delta=10)
        self.state.group(G)["trusted"][str(MEMBER)] = time.time() - 1        # the time is over
        await self.group_msg("see https://shop.example.com", sender=MEMBER)
        self.assertEqual(len(self.client.deleted), 1)

    async def test_by_username_and_list(self):
        self.activate(links=True)
        self.client.entities["@bob"] = types.User(888, first_name="Bob", username="bob")
        await self.group_msg("!اعتماد @bob دائم", sender=OWNER)
        self.assertTrue(self.state.is_trusted(G, 888))
        await self.group_msg("!اعتماد 123456789 5", sender=OWNER)
        self.assertTrue(self.state.is_trusted(G, 123456789))
        _, ev = await self.group_msg("!اعتمادها", sender=OWNER)
        self.assertIn("888", ev.replies[0])
        self.assertIn("123456789", ev.replies[0])

    async def test_needs_an_active_group_and_a_target(self):
        _, ev = await self.group_msg("!اعتماد", sender=OWNER, reply_to=Msg("x", sender=MEMBER))
        self.assertIn("فعال نیست", ev.replies[0])
        self.activate()
        _, ev = await self.group_msg("!اعتماد", sender=OWNER)
        self.assertIn("ریپلای", ev.replies[0])
        _, ev = await self.group_msg("!اعتماد 99999999999", sender=OWNER, reply_to=Msg("x", sender=777000))
        self.assertIn("ریپلای", ev.replies[0])

    async def test_trusted_people_are_exempt_from_flooding_too(self):
        self.activate(flood=True)
        self.state.trust(G, MEMBER)
        for i in range(10):
            await self.group_msg(f"msg {i}")
        self.assertEqual((self.client.deleted, self.client.muted), ([], []))


# ===================================================================== 14. dry run
class DryRunTests(FeatureBase):
    async def test_nothing_is_done_only_reported(self):
        self.activate(links=True, flood=True, signals=True, dry=True)
        await self.group_msg("https://spam.example.com")
        await self.group_msg("😀" * 30)
        for i in range(6):
            await self.group_msg(f"message number {i}")
        self.assertEqual((self.client.deleted, self.client.muted, self.client.banned), ([], [], []))
        self.assertTrue(self.notices("آزمایشی"))
        self.assertGreaterEqual(sum(self.g.stats.values()), 3)

    async def test_new_members_are_only_reported(self):
        self.activate(names=True, dry=True)
        self.state.gban(MEMBER, OWNER)
        await self.join(types.User(MEMBER, first_name="x"))
        await self.join(types.User(MEMBER + 1, first_name="Pills t.me/shop"))
        self.assertEqual((self.client.banned, self.client.kicked), ([], []))
        self.assertTrue(self.notices("آزمایشی"))

    async def test_switching_it_off_makes_the_rules_real(self):
        self.activate(links=True, dry=True)
        await self.group_msg("!آزمایشی خاموش", sender=OWNER)
        await self.group_msg("https://spam.example.com")
        self.assertEqual(len(self.client.deleted), 1)

    async def test_reports_are_only_reported_in_dry_mode(self):
        self.activate(reports=True, dry=True)
        bad = Msg("buy my stuff", sender=666)
        for r in (401, 402, 403):
            await self.group_msg("!گزارش", sender=r, reply_to=bad)
        self.assertEqual(self.client.muted, [])
        self.assertNotIn(bad.id, self.deleted_ids())


# ============================================================ 4, 10, 12, 16, 17. members
class NewMemberTests(FeatureBase):
    async def test_ad_name_is_removed_on_join(self):
        self.activate(names=True)
        await self.join(types.User(MEMBER, first_name="Cheap pills", last_name="t.me/shop"))
        self.assertEqual(self.client.banned, [(G, MEMBER)])
        self.assertEqual(len(self.client.requests_of("DeleteParticipantHistoryRequest")), 1)   # history wiped
        self.assertTrue(self.notices("اسمش تبلیغ دارد"))

    async def test_ordinary_and_exempt_names_are_fine(self):
        self.activate(names=True)
        await self.join(types.User(MEMBER, first_name="Ali", last_name="Rezaei"))
        await self.join(types.User(MEMBER + 1, first_name="علی", last_name="رضایی"))
        self.state.trust(G, MEMBER + 2)
        await self.join(types.User(MEMBER + 2, first_name="Promo t.me/x"))                 # trusted
        self.state.add_admin(ADMIN)
        await self.join(types.User(MEMBER + 3, first_name="Promo t.me/y"), )               # welcome only
        self.assertEqual(self.client.banned, [(G, MEMBER + 3)])
        self.client.banned.clear()
        ev = ActionEv(G, added=True, users=[types.User(MEMBER + 4, first_name="Promo t.me/z")], added_by=OWNER)
        await self.g.on_chat_action(ev)                                                     # the owner added him
        await self.tick()
        self.assertEqual(self.client.banned, [])

    async def test_switch_off_nothing_happens(self):
        self.activate(names=False)
        await self.join(types.User(MEMBER, first_name="Pills t.me/shop"))
        self.assertEqual(self.client.banned, [])

    async def test_inactive_group_nothing_happens(self):
        self.state.set_feature(G, "names", True)
        await self.join(types.User(MEMBER, first_name="Pills t.me/shop"))
        self.assertEqual(self.client.banned, [])

    async def test_shared_ban_list_at_the_door(self):
        self.activate()
        self.state.gban(666, OWNER, "spammer")
        await self.join(types.User(666, first_name="Innocent looking"))
        self.assertEqual(self.client.banned, [(G, 666)])
        self.assertTrue(self.notices("بن‌همه"))
        await self.join(types.User(667, first_name="Other"))
        self.assertEqual(self.client.banned, [(G, 666)])

    async def test_bots_added_by_members_are_kicked(self):
        self.activate(kickbots=True)
        robot = types.User(4000, bot=True, first_name="Helper")
        await self.g.on_chat_action(ActionEv(G, added=True, users=[robot], added_by=types.User(MEMBER)))
        await self.tick()
        self.assertEqual(self.client.kicked, [(G, 4000)])
        self.client.kicked.clear()
        await self.g.on_chat_action(ActionEv(G, added=True, users=[robot], added_by=OWNER))             # the owner
        self.client.perms[(G, 700)] = Perm(admin=True)
        await self.g.on_chat_action(ActionEv(G, added=True, users=[robot], added_by=types.User(700)))   # a group admin
        self.state.trust(G, MEMBER)
        await self.g.on_chat_action(ActionEv(G, added=True, users=[robot], added_by=types.User(MEMBER)))  # trusted
        await self.tick()
        self.assertEqual(self.client.kicked, [])

    async def test_kickbots_off(self):
        self.activate(kickbots=False)
        await self.g.on_chat_action(
            ActionEv(G, added=True, users=[types.User(4000, bot=True)], added_by=types.User(MEMBER)))
        await self.tick()
        self.assertEqual(self.client.kicked, [])

    async def test_cas_list(self):
        self.g.cfg = make_cfg(cas_api_key="KEY")
        self.activate(cas=True)
        with mock.patch("cas.check", return_value=(True, "{}")) as m:
            await self.join(types.User(MEMBER, first_name="Looks fine"))
        self.assertEqual(self.client.banned, [(G, MEMBER)])
        self.assertEqual(m.call_args[0][:2], (MEMBER, "KEY"))
        self.client.banned.clear()
        for verdict in (False, None):               # "not listed" and "could not tell": let him in
            with mock.patch("cas.check", return_value=(verdict, "?")):
                await self.join(types.User(MEMBER + 10 + (verdict is None), first_name="Fine"))
        self.assertEqual(self.client.banned, [])

    async def test_cas_needs_a_key_and_the_switch(self):
        self.activate(cas=True)                                   # no key
        with mock.patch("cas.check", return_value=(True, "{}")) as m:
            await self.join(types.User(MEMBER, first_name="x"))
            self.g.cfg = make_cfg(cas_api_key="KEY")
            self.state.set_feature(G, "cas", False)
            await self.join(types.User(MEMBER + 1, first_name="y"))
        m.assert_not_called()
        self.assertEqual(self.client.banned, [])

    async def test_cas_errors_never_ban_and_a_bad_key_is_reported_once(self):
        self.g.cfg = make_cfg(cas_api_key="BAD")
        self.activate(cas=True)
        with mock.patch("cas.check", side_effect=cas.CasAuthError("401")):
            await self.join(types.User(MEMBER, first_name="x"))
            await self.join(types.User(MEMBER + 1, first_name="y"))
        with mock.patch("cas.check", side_effect=OSError("down")):
            await self.join(types.User(MEMBER + 2, first_name="z"))
        self.assertEqual(self.client.banned, [])
        told = [t for t in self.client.texts(OWNER) if "CAS_API_KEY" in t]
        self.assertEqual(len(told), 1)

    async def test_bans_that_fail_are_not_announced(self):
        self.activate(names=True)
        self.client.fail_ban = errors.ChatAdminRequiredError()
        await self.join(types.User(MEMBER, first_name="Pills t.me/shop"))
        self.assertFalse(self.notices("حذف شد"))
        self.assertTrue(self.notices("باید من را ادمین"))

    async def test_welcome_message(self):
        self.activate()
        await self.group_msg("!خوشامد سلام {name} به {group} خوش آمدی", sender=OWNER)
        self.assertIn("{name}", self.state.group(G)["welcome"])
        await self.join(types.User(MEMBER, first_name="Sara"))
        hello = self.notices("خوش آمدی")
        self.assertEqual(len(hello), 1)
        self.assertEqual(hello[0].kw["parse_mode"], "md")
        self.assertIn("[Sara](tg://user?id=%d)" % MEMBER, hello[0].text)
        self.assertIn("Test group", hello[0].text)
        await self.join(types.User(MEMBER + 1, first_name="Omid"))                  # throttled: one per 3 seconds
        self.assertEqual(len(self.notices("خوش آمدی")), 1)
        self.throttles_off()
        await self.join(types.User(MEMBER + 2, first_name="Neda"))
        self.assertEqual(len(self.notices("خوش آمدی")), 2)

    async def test_welcome_is_not_sent_for_bots_banned_people_or_inactive_groups(self):
        self.activate(names=True)
        await self.group_msg("!خوشامد hello {name}", sender=OWNER)
        await self.join(types.User(4000, bot=True, first_name="Robot"))
        await self.join(types.User(MEMBER, first_name="Pills t.me/shop"))
        self.assertEqual(self.notices("hello"), [])
        self.state.deactivate(G)
        self.throttles_off()
        await self.join(types.User(MEMBER + 1, first_name="Ok"))
        self.assertEqual(self.notices("hello"), [])

    async def test_welcome_off(self):
        self.activate()
        await self.group_msg("!خوشامد hello {name}", sender=OWNER)
        _, ev = await self.group_msg("!خوشامد خاموش", sender=OWNER)
        self.assertIsNone(self.state.group(G)["welcome"])
        await self.join(types.User(MEMBER, first_name="Sara"))
        self.assertEqual(self.notices("hello"), [])

    async def test_join_service_message_and_vetting_work_together(self):
        self.activate(service=True, names=True)
        ev = ActionEv(G, joined=True, users=[types.User(MEMBER, first_name="Pills t.me/shop")])
        await self.g.on_chat_action(ev)
        await self.tick()
        self.assertIn((G, [ev.action_message.id]), self.client.deleted)
        self.assertEqual(self.client.banned, [(G, MEMBER)])


# ===================================================================== 11. join requests
class JoinRequestTests(FeatureBase):
    def waiting(self, *users):
        self.client.responses["GetChatInviteImportersRequest"] = SimpleNamespace(
            importers=[SimpleNamespace(user_id=u.id) for u in users], users=list(users))

    async def raw(self, chat=G):
        peer = types.PeerChannel(-chat - 10 ** 12)
        await self.g.on_raw(types.UpdatePendingJoinRequests(peer, 2))
        await self.tick()

    def answers(self):
        return [(r.user_id, r.approved) for r in self.client.requests_of("HideChatJoinRequestRequest")]

    async def test_suspicious_requests_are_declined_the_rest_wait(self):
        self.activate(joinreq=True)
        self.state.gban(5001, OWNER)
        self.waiting(types.User(5001, first_name="Bad"), types.User(5002, first_name="Nice"))
        await self.raw()
        self.assertEqual(self.answers(), [(("input_user", 5001), False)])

    async def test_automatic_approval_of_the_harmless(self):
        self.activate(joinreq=True, joinreq_auto=True)
        self.state.gban(5001, OWNER)
        self.waiting(types.User(5001, first_name="Bad"), types.User(5002, first_name="Nice"),
                     types.User(5003, first_name="Pills t.me/shop"))
        self.state.set_feature(G, "names", True)
        await self.raw()
        self.assertEqual(sorted(self.answers(), key=lambda a: a[0][1]),
                         [(("input_user", 5001), False), (("input_user", 5002), True), (("input_user", 5003), False)])

    async def test_cas_is_used_for_requests(self):
        self.g.cfg = make_cfg(cas_api_key="K")
        self.activate(joinreq=True, cas=True)
        self.waiting(types.User(5001, first_name="x"))
        with mock.patch("cas.check", return_value=(True, "{}")):
            await self.raw()
        self.assertEqual(self.answers(), [(("input_user", 5001), False)])

    async def test_dry_mode_only_tells_the_owner(self):
        self.activate(joinreq=True, joinreq_auto=True, dry=True)
        self.state.gban(5001, OWNER)
        self.waiting(types.User(5001, first_name="Bad"), types.User(5002, first_name="Nice"))
        await self.raw()
        self.assertEqual(self.answers(), [])
        self.assertTrue([t for t in self.client.texts(OWNER) if "آزمایشی" in t])

    async def test_switch_off_or_inactive_group_is_ignored(self):
        self.activate(joinreq=False)
        self.waiting(types.User(5001, first_name="Bad"))
        self.state.gban(5001, OWNER)
        await self.raw()
        self.state.set_feature(G, "joinreq", True)
        self.state.deactivate(G)
        await self.raw()
        self.assertEqual(self.client.requests_of("GetChatInviteImportersRequest"), [])

    async def test_no_rights_is_reported_once_and_not_retried_at_once(self):
        self.activate(joinreq=True)
        self.client.fail_request["GetChatInviteImportersRequest"] = errors.ChatAdminRequiredError()
        await self.raw()
        await self.raw()
        self.assertEqual(len(self.client.requests_of("GetChatInviteImportersRequest")), 1)
        self.assertEqual(len([t for t in self.client.texts(OWNER) if "درخواست‌های عضویت" in t]), 1)

    async def test_requests_left_waiting_are_not_looked_at_again(self):
        self.activate(joinreq=True)
        self.waiting(types.User(5002, first_name="Nice"))
        calls = []
        real = self.g._vet_user

        async def counting(chat, u, g=None):
            calls.append(u.id)
            return await real(chat, u, g)
        self.g._vet_user = counting
        await self.raw()
        await self.raw()
        self.assertEqual(calls, [5002])

    async def test_the_poller_looks_now_and_then(self):
        self.g.cfg = make_cfg(joinreq_poll=0.05)
        self.g._spawn(self.g._joinreq_poller())                  # the one started with a 120 s period is asleep
        self.activate(joinreq=True)
        await asyncio.sleep(1.4)
        self.assertGreaterEqual(len(self.client.requests_of("GetChatInviteImportersRequest")), 1)

    async def test_toggle_commands(self):
        self.activate()
        await self.group_msg("!درخواست خودکار", sender=OWNER)
        g = self.state.group(G)
        self.assertTrue(g["joinreq"] and g["joinreq_auto"])
        await self.group_msg("!درخواست دستی", sender=OWNER)
        self.assertFalse(self.state.group(G)["joinreq_auto"])
        self.assertTrue(self.state.group(G)["joinreq"])
        _, ev = await self.group_msg("!درخواست", sender=OWNER)
        self.assertIn("خودکار", ev.replies[0])


# ===================================================================== 8. reports
class ReportTests(FeatureBase):
    async def test_three_members_remove_a_message(self):
        self.activate(reports=True)
        bad = Msg("buy my stuff", sender=666)
        for r in (401, 402):
            m, _ = await self.group_msg("!گزارش", sender=r, reply_to=bad)
            self.assertIn(m.id, self.deleted_ids())                     # the report itself is removed quietly
        self.assertNotIn(bad.id, self.deleted_ids())
        self.assertEqual(self.client.muted, [])
        await self.group_msg("!گزارش", sender=403, reply_to=bad)
        self.assertIn(bad.id, self.deleted_ids())
        self.assertEqual([(c, u) for c, u, _ in self.client.muted], [(G, 666)])
        await self.tick()
        told = [t for t in self.client.texts(OWNER) if "گزارش اعضا" in t]
        self.assertEqual(len(told), 1)
        self.assertIn("666", told[0])
        self.assertIn("buy my stuff", told[0])

    async def test_one_member_reporting_many_times_counts_once(self):
        self.activate(reports=True)
        bad = Msg("buy my stuff", sender=666)
        for _ in range(5):
            self.throttles_off()
            await self.group_msg("!گزارش", sender=401, reply_to=bad)
        self.assertEqual(self.client.muted, [])
        self.assertNotIn(bad.id, self.deleted_ids())

    async def test_the_threshold_can_be_changed(self):
        self.g.cfg = make_cfg(report_threshold=2)
        self.activate(reports=True)
        bad = Msg("x" * 10, sender=666)
        await self.group_msg("!گزارش", sender=401, reply_to=bad)
        await self.group_msg("!گزارش", sender=402, reply_to=bad)
        self.assertIn(bad.id, self.deleted_ids())

    async def test_only_when_switched_on_in_an_active_group(self):
        bad = Msg("buy my stuff", sender=666)
        self.activate(reports=False)
        for r in (401, 402, 403):
            await self.group_msg("!گزارش", sender=r, reply_to=bad)
        self.assertEqual(self.client.deleted, [])
        self.state.set_feature(G, "reports", True)
        self.state.deactivate(G)
        for r in (401, 402, 403):
            await self.group_msg("!گزارش", sender=r, reply_to=bad)
        self.assertEqual(self.client.deleted, [])

    async def test_admins_trusted_people_and_yourself_cannot_be_reported(self):
        self.activate(reports=True)
        self.client.perms[(G, 700)] = Perm(admin=True)
        self.state.trust(G, 701)
        targets = [Msg("a", sender=700), Msg("b", sender=701), Msg("c", sender=OWNER), Msg("d", sender=401),
                   Msg("e", sender=777000)]
        for t in targets:
            for r in (401, 402, 403):
                await self.group_msg("!گزارش", sender=r, reply_to=t)
        self.assertEqual(self.client.muted, [])
        self.assertTrue(all(t.id not in self.deleted_ids() for t in targets))

    async def test_without_a_reply_a_hint_is_shown(self):
        self.activate(reports=True)
        await self.group_msg("!گزارش", sender=401)
        self.assertTrue(self.notices("ریپلای"))

    async def test_the_switch_command(self):
        self.activate()
        await self.group_msg("!گزارش روشن", sender=OWNER)
        self.assertTrue(self.state.group(G)["reports"])
        await self.group_msg("!گزارش خاموش", sender=OWNER)
        self.assertFalse(self.state.group(G)["reports"])
        await self.group_msg("!گزارش روشن", sender=MEMBER)             # a member cannot switch it
        self.assertFalse(self.state.group(G)["reports"])


# ===================================================================== 15. lock and slow mode
class LockTests(FeatureBase):
    def group_rights(self, **flags):
        self.client.entities[G] = types.Channel(1000000001, "Test group", broadcast=False,
                                                default_banned_rights=types.ChatBannedRights(None, **flags))

    def edits(self):
        return self.client.requests_of("EditChatDefaultBannedRightsRequest")

    async def test_lock_and_unlock_restore_the_old_rights(self):
        self.activate()
        self.group_rights(send_polls=True, embed_links=True)
        _, ev = await self.group_msg("!قفل", sender=OWNER)
        self.assertIn("قفل شد", ev.replies[0])
        r = self.edits()[0].banned_rights
        self.assertEqual(self.edits()[0].peer, G)
        self.assertTrue(r.send_messages and r.send_media and r.send_stickers)
        self.assertTrue(r.embed_links)                                    # an old restriction stays
        lock = self.state.group(G)["lock"]
        self.assertTrue(lock["orig"]["send_polls"])
        self.assertFalse(lock["orig"]["send_messages"])
        _, ev = await self.group_msg("!قفل", sender=OWNER)
        self.assertIn("از قبل", ev.replies[0])
        self.assertEqual(len(self.edits()), 1)
        _, ev = await self.group_msg("!باز", sender=OWNER)
        self.assertIn("باز شد", ev.replies[0])
        back = self.edits()[1].banned_rights
        self.assertFalse(back.send_messages)
        self.assertTrue(back.send_polls and back.embed_links)             # exactly as before
        self.assertIsNone(self.state.group(G)["lock"])
        _, ev = await self.group_msg("!باز", sender=OWNER)
        self.assertIn("قفل نشده", ev.replies[0])

    async def test_timed_lock_opens_by_itself(self):
        self.activate()
        self.group_rights()
        await self.group_msg("!قفل 30", sender=OWNER)
        until = self.state.group(G)["lock"]["until"]
        self.assertAlmostEqual(until, time.time() + 1800, delta=10)
        await self.g._unlock_due()
        self.assertEqual(len(self.edits()), 1)                            # not yet
        self.state.group(G)["lock"]["until"] = time.time() - 1
        await self.g._unlock_due()
        self.assertEqual(len(self.edits()), 2)
        self.assertIsNone(self.state.group(G)["lock"])
        self.assertTrue(self.notices("قفل گروه برداشته شد"))

    async def test_the_lock_never_outlives_the_activation(self):
        self.activate()
        self.group_rights()
        await self.group_msg("!قفل", sender=OWNER)
        _, ev = await self.group_msg("!غیرفعال", sender=OWNER)
        self.assertIn("قفل گروه هم برداشته شد", ev.replies[0])
        self.assertEqual(len(self.edits()), 2)
        # an expired activation: the maintenance round opens the group
        self.activate()
        await self.group_msg("!قفل", sender=OWNER)
        self.state.groups[G]["until"] = time.time() - 1
        await self.g._unlock_due()
        self.assertIsNone(self.state.group(G)["lock"])

    async def test_if_the_group_cannot_be_opened_the_owner_is_told(self):
        self.activate()
        self.group_rights()
        await self.group_msg("!قفل 5", sender=OWNER)
        self.client.fail_request["EditChatDefaultBannedRightsRequest"] = errors.ChatAdminRequiredError()
        self.state.group(G)["lock"]["until"] = time.time() - 1
        await self.g._unlock_due()
        await self.g._unlock_due()
        self.assertIsNotNone(self.state.group(G)["lock"])                  # still remembered: tried again later
        self.assertEqual(len([t for t in self.client.texts(OWNER) if "نتوانستم قفل" in t]), 1)

    async def test_refusals(self):
        _, ev = await self.group_msg("!قفل", sender=OWNER)
        self.assertIn("فعال نیست", ev.replies[0])
        self.activate()
        self.group_rights(send_messages=True)                             # already read-only
        _, ev = await self.group_msg("!قفل", sender=OWNER)
        self.assertIn("فقط‌خواندنی", ev.replies[0])
        self.assertEqual(self.edits(), [])
        del self.client.entities[G]                                        # cannot read the current rights
        _, ev = await self.group_msg("!قفل", sender=OWNER)
        self.assertIn("نتوانستم", ev.replies[0])
        self.assertEqual(self.edits(), [])
        self.group_rights()
        _, ev = await self.group_msg("!قفل abc", sender=OWNER)
        self.assertIn("فرمت", ev.replies[0])
        _, ev = await self.group_msg("!قفل 99999", sender=OWNER)
        self.assertIn("بین", ev.replies[0])
        self.assertEqual(self.edits(), [])

    async def test_lock_without_rights_says_so_and_stores_nothing(self):
        self.activate()
        self.group_rights()
        self.client.fail_request["EditChatDefaultBannedRightsRequest"] = errors.ChatAdminRequiredError()
        _, ev = await self.group_msg("!قفل", sender=OWNER)
        self.assertIn("قفل نشد", ev.replies[0])
        self.assertIsNone(self.state.group(G)["lock"])

    async def test_a_member_cannot_lock(self):
        self.activate()
        self.group_rights()
        await self.group_msg("!قفل", sender=MEMBER)
        self.assertEqual(self.edits(), [])


class SlowModeTests(FeatureBase):
    async def test_slow_mode_values(self):
        self.activate()
        _, ev = await self.group_msg("!آهسته 30", sender=OWNER)
        req = self.client.requests_of("ToggleSlowModeRequest")[0]
        self.assertEqual((req.channel, req.seconds), (G, 30))
        self.assertEqual(self.state.group(G)["slow"], 30)
        self.assertIn("30", ev.replies[0])
        await self.group_msg("!آهسته خاموش", sender=OWNER)
        self.assertEqual(self.client.requests_of("ToggleSlowModeRequest")[1].seconds, 0)
        self.assertEqual(self.state.group(G)["slow"], 0)

    async def test_only_the_values_telegram_knows(self):
        self.activate()
        _, ev = await self.group_msg("!آهسته 45", sender=OWNER)
        self.assertIn("300", ev.replies[0])
        self.assertEqual(self.client.requests_of("ToggleSlowModeRequest"), [])
        _, ev = await self.group_msg("!آهسته", sender=OWNER)
        self.assertIn("مقدارهای مجاز", ev.replies[0])

    async def test_failure_is_explained(self):
        self.activate()
        self.client.fail_request["ToggleSlowModeRequest"] = errors.ChatAdminRequiredError()
        _, ev = await self.group_msg("!آهسته 60", sender=OWNER)
        self.assertIn("انجام نشد", ev.replies[0])
        self.assertEqual(self.state.group(G)["slow"], 0)


class AntiSpamToggleTests(FeatureBase):
    async def test_toggle_telegram_antispam(self):
        self.activate()
        _, ev = await self.group_msg("!ضداسپم روشن", sender=OWNER)
        req = self.client.requests_of("ToggleAntiSpamRequest")[0]
        self.assertEqual((req.channel, req.enabled), (G, True))
        self.assertIs(self.state.group(G)["antispam"], True)
        await self.group_msg("!ضداسپم خاموش", sender=OWNER)
        self.assertIs(self.state.group(G)["antispam"], False)
        _, ev = await self.group_msg("!ضداسپم", sender=OWNER)
        self.assertIn("خاموش", ev.replies[0])

    async def test_failure_leaves_the_state_alone(self):
        self.activate()
        self.client.fail_request["ToggleAntiSpamRequest"] = errors.ChatNotModifiedError()
        _, ev = await self.group_msg("!ضداسپم روشن", sender=OWNER)
        self.assertIn("انجام نشد", ev.replies[0])
        self.assertIsNone(self.state.group(G)["antispam"])


# ============================================================ 17. rules, notes
class RulesAndNotesTests(FeatureBase):
    async def test_rules(self):
        self.activate()
        await self.group_msg("!قوانین ۱. مودب باشید\n۲. تبلیغ ممنوع", sender=OWNER)
        self.assertIn("تبلیغ ممنوع", self.state.group(G)["rules"])
        _, ev = await self.group_msg("!قوانین", sender=MEMBER)             # any member may read them
        self.assertIn("مودب باشید", ev.replies[0])
        self.assertEqual(ev.reply_kw[0]["parse_mode"], "md")
        _, ev = await self.group_msg("!قوانین", sender=MEMBER)             # throttled
        self.assertEqual(ev.replies, [])
        self.throttles_off()
        await self.group_msg("!قوانین حذف", sender=OWNER)
        self.assertEqual(self.state.group(G)["rules"], "")
        self.throttles_off()
        _, ev = await self.group_msg("!قوانین", sender=MEMBER)
        self.assertIn("هنوز قوانینی", ev.replies[0])

    async def test_members_cannot_change_the_rules_and_inactive_groups_stay_silent(self):
        self.activate()
        await self.group_msg("!قوانین be kind", sender=OWNER)
        await self.group_msg("!قوانین anarchy", sender=MEMBER)
        self.assertEqual(self.state.group(G)["rules"], "be kind")
        self.state.deactivate(G)
        self.throttles_off()
        _, ev = await self.group_msg("!قوانین", sender=MEMBER)
        self.assertEqual(ev.replies, [])

    async def test_notes(self):
        self.activate()
        _, ev = await self.group_msg("!یادداشت قیمت قیمت‌ها:\nکتاب ۱۰۰ تومان", sender=OWNER)
        self.assertIn("قیمت", self.state.notes(G))
        self.assertEqual(self.state.notes(G)["قیمت"], "قیمت‌ها:\nکتاب ۱۰۰ تومان")
        _, ev = await self.group_msg("#قیمت", sender=MEMBER)
        self.assertIn("کتاب ۱۰۰ تومان", ev.replies[0])
        _, ev = await self.group_msg("#قیمت", sender=MEMBER)               # throttled
        self.assertEqual(ev.replies, [])
        self.throttles_off()
        _, ev = await self.group_msg("#nothing", sender=MEMBER)
        self.assertEqual(ev.replies, [])
        _, ev = await self.group_msg("see #قیمت please", sender=MEMBER)    # only a message that is just the tag
        self.assertEqual(ev.replies, [])
        _, ev = await self.group_msg("!یادداشت‌ها", sender=OWNER)
        self.assertIn("#قیمت", ev.replies[0])
        _, ev = await self.group_msg("!حذف‌یادداشت قیمت", sender=OWNER)
        self.assertEqual(self.state.notes(G), {})
        self.throttles_off()
        _, ev = await self.group_msg("#قیمت", sender=MEMBER)
        self.assertEqual(ev.replies, [])

    async def test_a_note_from_a_replied_message(self):
        self.activate()
        await self.group_msg("!یادداشت faq", sender=OWNER, reply_to=Msg("the answer is 42", sender=MEMBER))
        self.assertEqual(self.state.notes(G), {"faq": "the answer is 42"})

    async def test_bad_note_commands(self):
        self.activate()
        for text in ("!یادداشت", "!یادداشت onlyname", "!یادداشت @bad text"):
            _, ev = await self.group_msg(text, sender=OWNER)
            self.assertIn("فرمت", ev.replies[0], text)
        self.assertEqual(self.state.notes(G), {})
        _, ev = await self.group_msg("!حذف‌یادداشت zzz", sender=OWNER)
        self.assertIn("چنین", ev.replies[0])

    async def test_notes_only_in_active_groups_and_not_from_commands_by_members(self):
        await self.group_msg("!یادداشت a text", sender=OWNER)              # inactive
        self.assertEqual(self.state.notes(G), {})
        self.activate()
        await self.group_msg("!یادداشت a text", sender=MEMBER)
        self.assertEqual(self.state.notes(G), {})

    async def test_note_limit(self):
        self.activate()
        for i in range(50):
            self.state.set_note(G, f"n{i}", "x")
        _, ev = await self.group_msg("!یادداشت extra text", sender=OWNER)
        self.assertIn("حداکثر", ev.replies[0])


# ============================================================ 16. shared ban
class SharedBanTests(FeatureBase):
    async def test_ban_everywhere_by_reply(self):
        self.activate(G)
        self.activate(G2)
        _, ev = await self.group_msg("!بن‌همه", sender=OWNER, reply_to=Msg("spam", sender=666))
        await self.tick(0.5)
        self.assertTrue(self.state.is_gbanned(666))
        self.assertEqual(sorted(self.client.banned), [(G2, 666), (G, 666)] if G2 < G else [(G, 666), (G2, 666)])
        self.assertIn("2 گروه", ev.replies[0])
        wiped = self.client.requests_of("DeleteParticipantHistoryRequest")
        self.assertEqual(sorted(r.channel for r in wiped), sorted([G, G2]))

    async def test_inactive_groups_are_left_alone(self):
        self.activate(G)
        self.state.ensure_group(G2, "off")
        await self.group_msg("!بن‌همه 666666666 reason here", sender=OWNER)
        await self.tick(0.3)
        self.assertEqual(self.client.banned, [(G, 666666666)])
        self.assertEqual(self.state.gbans[666666666]["note"], "reason here")

    async def test_bot_admins_may_but_creators_and_members_may_not(self):
        self.activate()
        self.state.add_admin(ADMIN)
        await self.group_msg("!بن‌همه", sender=ADMIN, reply_to=Msg("spam", sender=666))
        self.assertTrue(self.state.is_gbanned(666))
        self.client.perms[(G, CREATOR)] = Perm(creator=True)
        _, ev = await self.group_msg("!بن‌همه", sender=CREATOR, reply_to=Msg("spam", sender=667))
        self.assertIn("فقط برای مالک", ev.replies[0])
        _, ev = await self.group_msg("!بن‌همه", sender=MEMBER, reply_to=Msg("spam", sender=668))
        self.assertEqual(ev.replies, [])
        self.assertFalse(self.state.is_gbanned(667) or self.state.is_gbanned(668))

    async def test_the_owner_the_admins_and_the_bot_itself_are_protected(self):
        self.activate()
        self.state.add_admin(ADMIN)
        for uid in (OWNER, ADMIN, ME):
            _, ev = await self.group_msg("!بن‌همه", sender=OWNER, reply_to=Msg("x", sender=uid))
            self.assertIn("نمی‌شود", ev.replies[0])
        self.assertEqual(self.state.gbans, {})
        self.assertEqual(self.client.banned, [])

    async def test_lift_it(self):
        self.activate()
        await self.group_msg("!بن‌همه", sender=OWNER, reply_to=Msg("spam", sender=666))
        _, ev = await self.group_msg("!رفع‌بن‌همه", sender=OWNER, reply_to=Msg("spam", sender=666))
        self.assertFalse(self.state.is_gbanned(666))
        self.assertEqual(self.client.unbanned, [(G, 666)])
        _, ev = await self.group_msg("!رفع‌بن‌همه", sender=OWNER, reply_to=Msg("spam", sender=666))
        self.assertIn("نبود", ev.replies[0])

    async def test_private_commands(self):
        self.activate(G)
        _, ev = await self.private_msg("/gban 666666666")
        self.assertTrue(self.state.is_gbanned(666666666), ev.replies)
        _, ev = await self.private_msg("/gbans")
        self.assertIn("666666666", ev.replies[0])
        _, ev = await self.private_msg("/ungban 666666666")
        self.assertFalse(self.state.is_gbanned(666666666))
        _, ev = await self.private_msg("/gbans")
        self.assertIn("خالی", ev.replies[0])
        _, ev = await self.private_msg("/gban")
        self.assertIn("ریپلای", ev.replies[0] + "ریپلای")

    async def test_failed_bans_are_counted(self):
        self.activate(G)
        self.client.fail_ban = errors.ChatAdminRequiredError()
        _, ev = await self.group_msg("!بن‌همه", sender=OWNER, reply_to=Msg("spam", sender=666))
        self.assertIn("نشد", ev.replies[0])
        self.assertTrue(self.state.is_gbanned(666))               # still on the list for the future


# ====================================================== switches, status, owner views
class SwitchTests(FeatureBase):
    WORDS = {"links": "لینک", "flood": "فلود", "service": "سرویس", "signals": "نشانه", "similar": "شبیه",
             "names": "اسم", "alphabet": "الفبا", "antichannel": "ضدکانال", "reports": "گزارش",
             "kickbots": "ضدربات", "joinreq": "درخواست", "cas": "اسپمرها", "dry": "آزمایشی"}

    async def test_every_switch_by_the_owner(self):
        self.activate()
        for feat, word in self.WORDS.items():
            await self.group_msg(f"!{word} روشن", sender=OWNER)
            self.assertTrue(self.state.group(G)[feat], feat)
            if feat != "reports":            # "!گزارش" alone is the members' command (a reply is needed)
                _, ev = await self.group_msg(f"!{word}", sender=OWNER)
                self.assertIn("روشن", ev.replies[0], feat)
            await self.group_msg(f"!{word} خاموش", sender=OWNER)
            self.assertFalse(self.state.group(G)[feat], feat)

    async def test_every_switch_by_the_group_creator(self):
        self.activate()
        self.client.perms[(G, CREATOR)] = Perm(creator=True)
        for feat, word in self.WORDS.items():
            self.throttles_off()
            await self.group_msg(f"!{word} روشن", sender=CREATOR)
            self.assertTrue(self.state.group(G)[feat], feat)

    async def test_creator_needs_an_active_group(self):
        self.client.perms[(G, CREATOR)] = Perm(creator=True)
        for word in self.WORDS.values():
            self.throttles_off()
            _, ev = await self.group_msg(f"!{word} روشن", sender=CREATOR)
            self.assertIn("فعال نیست", ev.replies[0], word)
        self.assertIsNone(self.state.group(G))

    async def test_members_cannot_switch_anything(self):
        self.activate()
        for word in self.WORDS.values():
            await self.group_msg(f"!{word} روشن", sender=MEMBER)
        self.assertFalse(any(self.state.group(G)[f] for f in self.WORDS))

    async def test_english_words_work_too(self):
        self.activate()
        for word, feat in (("signals", "signals"), ("similar", "similar"), ("names", "names"),
                           ("alphabet", "alphabet"), ("antichannel", "antichannel"), ("kickbots", "kickbots"),
                           ("joinreq", "joinreq"), ("cas", "cas"), ("dry", "dry")):
            await self.group_msg(f"/{word} on", sender=OWNER)
            self.assertTrue(self.state.group(G)[feat], word)

    async def test_cas_without_a_key_warns(self):
        self.activate()
        _, ev = await self.group_msg("!اسپمرها روشن", sender=OWNER)
        self.assertIn("CAS_API_KEY", ev.replies[0])

    async def test_default_features_can_include_new_switches(self):
        self.g.cfg = make_cfg(default_features=("links", "signals", "names"))
        await self.group_msg("!فعال 3", sender=OWNER)
        g = self.state.group(G)
        self.assertTrue(g["links"] and g["signals"] and g["names"])
        self.assertFalse(g["flood"])


class StatusTests(FeatureBase):
    async def test_group_status_shows_everything(self):
        self.let_me_admin()
        self.activate(signals=True, joinreq=True, joinreq_auto=True)
        self.state.trust(G, 5)
        self.state.set_note(G, "a", "x")
        self.state.set_welcome(G, "hi")
        await self.group_msg("😀" * 30)
        _, ev = await self.group_msg("!وضعیت", sender=OWNER)
        text = ev.replies[0]
        for part in ("تازه‌وارد): ✅ روشن", "قفل گروه", "حالت آهسته", "ضداسپم خودِ تلگرام", "معتمدها: 1",
                     "یادداشت‌ها: 1", "پیام خوشامد: ✅", "تأیید خودکار", "اقدام‌های خودکار"):
            self.assertIn(part, text)

    async def test_groups_list_shows_enabled_extras(self):
        self.activate(links=True, signals=True, dry=True)
        _, ev = await self.private_msg("/groups")
        text = ev.replies[0]
        self.assertIn("لینک✔", text)
        self.assertIn("فلود✘", text)
        self.assertIn("نشانه✔", text)
        self.assertIn("آزمایشی✔", text)
        self.assertNotIn("الفبا", text)

    async def test_owner_status(self):
        self.state.gban(5, OWNER)
        _, ev = await self.private_msg("/status")
        self.assertIn("بن‌همه: 1", ev.replies[0])
        await self.private_msg("/pause")
        _, ev = await self.private_msg("/status")
        self.assertIn("متوقف", ev.replies[0])

    async def test_help_texts(self):
        _, ev = await self.group_msg("!راهنما", sender=OWNER)
        self.assertIn("!اسپمه", ev.replies[0])
        _, ev = await self.private_msg("/help")
        self.assertIn("/help ادمین", ev.replies[0])                 # the main page points at the topics
        _, ev = await self.private_msg("/help دستورها")
        self.assertIn("/botdst", ev.replies[0])


class RightsHintTests(FeatureBase):
    async def test_hints_for_the_new_switches(self):
        self.client.perms[(G, ME)] = Perm(admin=True, delete=True, ban=False, invite=False)
        self.activate()
        _, ev = await self.group_msg("!اسم روشن", sender=OWNER)
        self.assertIn("محدود کردن کاربران", ev.replies[0])
        _, ev = await self.group_msg("!درخواست روشن", sender=OWNER)
        self.assertIn("افزودن اعضا", ev.replies[0])
        self.client.perms[(G, ME)] = Perm(admin=True, delete=False, ban=True)
        _, ev = await self.group_msg("!نشانه روشن", sender=OWNER)
        self.assertIn("حذف پیام‌ها", ev.replies[0])


class MaintenanceTests(FeatureBase):
    async def test_old_records_are_forgotten(self):
        self.g._joined[(G, 1)] = time.monotonic() - 90000
        self.g._joined[(G, 2)] = time.monotonic()
        self.g._reports[(G, 5)] = {"uids": {1}, "at": time.monotonic() - 90000, "author": 9, "done": False}
        self.g._prune_moderation(time.monotonic())
        self.assertEqual(list(self.g._joined), [(G, 2)])
        self.assertEqual(self.g._reports, {})
        self.g._prune_publishing()


# ============================================================ robustness details
class DetailTests(FeatureBase):
    async def test_a_group_without_default_restrictions_can_still_be_locked(self):
        self.activate()
        self.client.entities[G] = types.Channel(1000000001, "Test group", broadcast=False,
                                                default_banned_rights=None)
        _, ev = await self.group_msg("!قفل", sender=OWNER)
        req = self.client.requests_of("EditChatDefaultBannedRightsRequest")[0]
        self.assertTrue(req.banned_rights.send_messages, ev.replies)
        await self.group_msg("!باز", sender=OWNER)
        back = self.client.requests_of("EditChatDefaultBannedRightsRequest")[1]
        self.assertFalse(back.banned_rights.send_messages)

    async def test_stickers_gifs_and_voice_of_a_newcomer_are_fine(self):
        self.activate(signals=True)
        await self.join(types.User(MEMBER, first_name="New"))
        for attr in ("sticker", "gif", "voice", "video_note"):
            m = Msg("", sender=MEMBER, media=types.MessageMediaDocument(types.Document(3)))
            setattr(m, attr, object())
            await self.g.on_message(Ev(self.client, m, "group"))
        self.assertEqual(self.client.deleted, [])
        await self.group_msg("", media=types.MessageMediaDocument(types.Document(4)))    # a plain file: removed
        self.assertEqual(len(self.client.deleted), 1)

    async def test_one_join_reported_twice_is_handled_once(self):
        self.activate(names=True)
        await self.group_msg("!خوشامد hello {name}", sender=OWNER)
        user = types.User(MEMBER, first_name="Sara")
        await self.join(user)
        self.throttles_off_except_join = True
        self.g._throttles = {k: v for k, v in self.g._throttles.items() if k[0] == "join"}
        await self.join(user)
        self.assertEqual(len(self.notices("hello")), 1)

    async def test_broken_markdown_in_a_welcome_text_falls_back_to_plain_text(self):
        self.activate()
        await self.group_msg("!خوشامد hello {name}", sender=OWNER)
        real = self.client.send_message

        async def picky(entity, text, **kw):
            if kw.get("parse_mode") == "md":
                raise ValueError("cannot parse")
            return await real(entity, text, **kw)
        self.client.send_message = picky
        await self.join(types.User(MEMBER, first_name="Sara"))
        self.assertEqual(len(self.notices("hello")), 1)


if __name__ == "__main__":
    unittest.main(verbosity=1)
