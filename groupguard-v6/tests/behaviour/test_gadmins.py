"""Behaviour tests for the «group admins» switch (fake Telethon, no network).

The group's creator may let the group's own (Telegram) admins command the bot too, but only after the bot
is active in the group:   !مدیران روشن   /   !مدیران خاموش.   By default the switch is off.
The admins who got this right may do what the creator may do - and nothing more: they can neither activate
nor deactivate the bot, nor use the shared ban list, nor appoint bot admins, nor change the switch itself.

Run:  python tests/behaviour/test_gadmins.py
"""
import asyncio
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import ADMIN, CREATOR, G, G2, ME, MEMBER, OWNER, Base, Perm, types  # noqa: E402
from state import State  # noqa: E402

GADMIN = 888            # an ordinary Telegram admin of the group
GADMIN2 = 889
ANON = G                # what an anonymous admin writes as (the group itself)


class GBase(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        for chat in (G, G2):
            self.client.perms[(chat, ME)] = Perm(admin=True)
            self.client.perms[(chat, CREATOR)] = Perm(creator=True)
            self.client.perms[(chat, GADMIN)] = Perm(admin=True)
            self.client.perms[(chat, GADMIN2)] = Perm(admin=True)

    async def say(self, text, sender, chat=G):
        """What the bot answers (or None) to a message typed in a group."""
        _, ev = await self.group_msg(text, sender=sender, chat=chat)
        return ev.replies[0] if ev.replies else None

    async def active(self, chat=G):
        await self.say("!فعال 30", OWNER, chat)
        self.assertTrue(self.state.is_active(chat))

    async def allowed(self, chat=G):
        """Active, and the creator let the group's admins in."""
        await self.active(chat)
        await self.say("!مدیران روشن", CREATOR, chat)
        self.assertTrue(self.state.group(chat)["gadmins"])

    def on(self, feature="links", chat=G):
        return bool((self.state.group(chat) or {}).get(feature))

    async def let_background_run(self):
        await asyncio.sleep(0.05)


# ===================================================== permission cache invalidation
class PermissionCacheInvalidationTests(GBase):
    async def test_failed_permission_lookups_are_briefly_cached(self):
        self.client.perm_error = True

        self.assertIsNone(await self.g._perm(G, GADMIN))
        self.assertIsNone(await self.g._perm(G, GADMIN))
        self.assertEqual(self.client.perm_calls.count((G, GADMIN)), 1)
        self.assertIsNone(self.g._perm_cache[(G, GADMIN)][1])

        # Expire both timestamps explicitly; the next lookup must reach Telegram.
        expired_at = time.monotonic() - 1
        self.g._perm_outages[G] = expired_at
        self.g._perm_cache[(G, GADMIN)] = (expired_at, None)
        self.assertIsNone(await self.g._perm(G, GADMIN))
        self.assertEqual(self.client.perm_calls.count((G, GADMIN)), 2)

    async def test_permission_api_outage_is_throttled_per_group(self):
        self.client.perm_error = True

        self.assertIsNone(await self.g._perm(G, GADMIN))
        self.assertIsNone(await self.g._perm(G, GADMIN2))
        self.assertEqual(len([c for c in self.client.perm_calls if c[0] == G]), 1)

        # The group-level cooldown expires; the next lookup can reach Telegram again.
        self.g._perm_outages.pop(G, None)
        self.g._perm_cache.pop((G, GADMIN2), None)
        self.assertIsNone(await self.g._perm(G, GADMIN2))
        self.assertEqual(len([c for c in self.client.perm_calls if c[0] == G]), 2)


    async def test_failed_lookup_never_grants_group_admin_access(self):
        await self.allowed()
        self.client.perm_error = True

        self.assertIsNone(await self.say("!لینک روشن", GADMIN))
        self.assertFalse(self.on("links"))
        self.assertEqual(self.client.perm_calls.count((G, GADMIN)), 1)
        self.assertIsNone(await self.say("!فلود روشن", GADMIN))
        self.assertFalse(self.on("flood"))
        self.assertEqual(self.client.perm_calls.count((G, GADMIN)), 1)


    async def test_basic_group_admin_update_invalidates_the_cached_role(self):
        self.g._perm_cache[(G, GADMIN)] = (time.monotonic() + 300, (True, False))

        await self.g.on_raw(types.UpdateChatParticipantAdmin(chat_id=G, user_id=GADMIN, is_admin=False))

        self.assertNotIn((G, GADMIN), self.g._perm_cache)

    async def test_channel_participant_update_invalidates_the_cached_role(self):
        chat_id = -(10 ** 12 + G)
        self.g._perm_cache[(chat_id, GADMIN)] = (time.monotonic() + 300, (True, False))

        await self.g.on_raw(types.UpdateChannelParticipant(channel_id=G, user_id=GADMIN))

        self.assertNotIn((chat_id, GADMIN), self.g._perm_cache)


# ================================================================== the default
class DefaultTests(GBase):
    async def test_it_starts_off(self):
        await self.active()
        self.assertIs(self.state.group(G)["gadmins"], False)

    async def test_group_admins_cannot_command_the_bot_by_default(self):
        await self.active()
        for text in ("!لینک روشن", "!فلود روشن", "!قفل", "!وضعیت", "!راهنما", "!آهسته 30", "!مدیران روشن"):
            self.assertIsNone(await self.say(text, GADMIN), text)
        self.assertFalse(self.on("links"))
        self.assertFalse(self.on("flood"))
        self.assertIs(self.state.group(G)["gadmins"], False)

    async def test_nothing_changes_for_the_people_who_could_command_before(self):
        await self.active()
        self.state.add_admin(ADMIN)
        self.assertIn("روشن شد", await self.say("!لینک روشن", OWNER))
        self.assertIn("روشن شد", await self.say("!فلود روشن", ADMIN))
        self.assertIn("روشن شد", await self.say("!سرویس روشن", CREATOR))
        self.assertTrue(all(self.on(f) for f in ("links", "flood", "service")))

    async def test_the_status_says_that_it_is_off(self):
        await self.active()
        text = await self.say("!وضعیت", OWNER)
        self.assertIn("دستور دادن ادمین‌های گروه به ربات", text)
        self.assertIn("خاموش", text.split("دستور دادن ادمین‌های گروه به ربات")[1].splitlines()[0])


# ================================================================== the switch
class SwitchTests(GBase):
    async def test_the_creator_turns_it_on_and_off(self):
        await self.active()
        reply = await self.say("!مدیران روشن", CREATOR)
        self.assertIn("✅", reply)
        self.assertIn("ادمین‌های این گروه", reply)
        self.assertTrue(self.state.group(G)["gadmins"])
        reply = await self.say("!مدیران خاموش", CREATOR)
        self.assertIn("⛔️", reply)
        self.assertFalse(self.state.group(G)["gadmins"])

    async def test_the_creator_can_do_it_only_after_activation(self):
        reply = await self.say("!مدیران روشن", CREATOR)
        self.assertIn("فعال نیست", reply)
        self.assertIn("مالک ربات", reply)
        self.assertFalse(self.on("gadmins"))
        await self.active()
        await self.say("!مدیران روشن", CREATOR)
        self.assertTrue(self.on("gadmins"))

    async def test_the_owner_and_the_bot_admins_too_but_only_after_activation(self):
        self.state.add_admin(ADMIN)
        self.assertIn("فعال نیست", await self.say("!مدیران روشن", OWNER))
        self.assertIn("فعال نیست", await self.say("!مدیران روشن", ADMIN))
        self.assertFalse(self.on("gadmins"))
        await self.active()
        await self.say("!مدیران روشن", OWNER)
        self.assertTrue(self.on("gadmins"))
        await self.say("!مدیران خاموش", ADMIN)
        self.assertFalse(self.on("gadmins"))

    async def test_a_group_admin_cannot_change_it_but_may_ask(self):
        await self.allowed()
        reply = await self.say("!مدیران خاموش", GADMIN)
        self.assertIn("فقط سازندهٔ گروه", reply)
        self.assertTrue(self.on("gadmins"))
        reply = await self.say("!مدیران", GADMIN)
        self.assertIn("✅ روشن", reply)
        self.assertTrue(self.on("gadmins"))

    async def test_a_member_cannot_even_ask(self):
        await self.allowed()
        self.assertIsNone(await self.say("!مدیران", MEMBER))
        self.assertIsNone(await self.say("!مدیران خاموش", MEMBER))
        self.assertTrue(self.on("gadmins"))

    async def test_without_an_argument_it_tells_what_it_is(self):
        await self.active()
        reply = await self.say("!مدیران", CREATOR)
        self.assertIn("⛔️ خاموش", reply)
        self.assertIn("!مدیران روشن", reply)
        await self.say("!مدیران روشن", CREATOR)
        reply = await self.say("!مدیران", CREATOR)
        self.assertIn("✅ روشن", reply)
        self.assertIn("!مدیران خاموش", reply)

    async def test_a_strange_word_only_shows_the_state(self):
        await self.active()
        reply = await self.say("!مدیران شاید", CREATOR)
        self.assertIn("⛔️ خاموش", reply)
        self.assertFalse(self.on("gadmins"))

    async def test_all_the_spellings(self):
        await self.active()
        for text, expected in (("/gadmins on", True), ("/gadmins off", False), ("!gadmin on", True),
                               ("!مدیران‌گروه خاموش", False), ("!ادمین‌های‌گروه روشن", True),
                               ("!مدیران خاموش", False), ("/مدیران روشن", True), ("!مدیران 0", False),
                               ("!مدیران ۱", True)):
            await self.say(text, CREATOR)
            self.assertIs(self.on("gadmins"), expected, text)

    async def test_it_is_a_group_command(self):
        _, ev = await self.private_msg("/gadmins on")
        self.assertIn("داخل خود گروه", ev.replies[0])

    async def test_it_is_remembered_and_old_files_still_load(self):
        await self.allowed()
        again = State.from_json(self.state.to_json())
        self.assertIs(again.group(G)["gadmins"], True)
        old = {"groups": {str(G): {"title": "Old", "active": True, "until": None, "links": True}}}
        self.assertIs(State(old).group(G)["gadmins"], False)

    async def test_the_owner_list_of_groups_shows_it(self):
        await self.allowed()
        _, ev = await self.private_msg("/groups")
        self.assertIn("مدیران✔", ev.replies[0])
        await self.say("!مدیران خاموش", CREATOR)
        _, ev = await self.private_msg("/groups")
        self.assertNotIn("مدیران✔", ev.replies[0])

    async def test_the_status_says_that_it_is_on(self):
        await self.allowed()
        text = await self.say("!وضعیت", GADMIN)
        line = text.split("دستور دادن ادمین‌های گروه به ربات")[1].splitlines()[0]
        self.assertIn("✅ روشن", line)


# ===================================================== what the group's admins may do
class PowersTests(GBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.allowed()

    async def test_they_switch_the_security_features(self):
        self.assertIn("روشن شد", await self.say("!لینک روشن", GADMIN))
        self.assertIn("روشن شد", await self.say("!فلود روشن", GADMIN))
        self.assertTrue(self.on("links") and self.on("flood"))
        self.assertIn("خاموش شد", await self.say("!لینک خاموش", GADMIN))
        self.assertFalse(self.on("links"))
        self.assertIn("خاموش", await self.say("!لینک", GADMIN))              # without an argument: the state

    async def test_every_switch_of_the_bot_is_theirs(self):
        for word, feature in (("لینک", "links"), ("فلود", "flood"), ("سرویس", "service"), ("نشانه", "signals"),
                              ("شبیه", "similar"), ("اسم", "names"), ("الفبا", "alphabet"),
                              ("ضدکانال", "antichannel"), ("ضدربات", "kickbots"), ("درخواست", "joinreq"),
                              ("اسپمرها", "cas"), ("آزمایشی", "dry"), ("گزارش", "reports")):
            await self.say(f"!{word} روشن", GADMIN)
            self.assertTrue(self.on(feature), feature)

    async def test_they_use_the_other_group_commands(self):
        self.assertIn("ذخیره شد", await self.say("!قوانین ۱. مؤدب باشید", GADMIN))
        self.assertEqual(self.state.group(G)["rules"], "۱. مؤدب باشید")
        self.assertIn("ذخیره شد", await self.say("!خوشامد سلام {name}", GADMIN))
        self.assertTrue(self.state.group(G)["welcome"])
        self.assertIn("ذخیره شد", await self.say("!یادداشت تست این یک آزمایش است", GADMIN))
        self.assertIn("تست", self.state.notes(G))
        reply = await self.say("!آهسته 30", GADMIN)
        self.assertIn("30", reply)
        self.assertEqual(self.state.group(G)["slow"], 30)
        self.assertIn("هیچ‌کس", await self.say("!اعتمادها", GADMIN))
        self.client.entities[G] = types.Channel(1000000001, "Test group", broadcast=False,
                                                default_banned_rights=types.ChatBannedRights(None))
        self.assertIn("قفل شد", await self.say("!قفل", GADMIN))
        self.assertIsNotNone(self.state.group(G)["lock"])
        self.assertIn("باز شد", await self.say("!باز", GADMIN))
        self.assertIsNone(self.state.group(G)["lock"])

    async def test_the_help_and_the_status(self):
        self.assertIn("دستورهای", await self.say("!راهنما", GADMIN))
        self.assertIn("وضعیت ربات", await self.say("!وضعیت", GADMIN))

    async def test_they_cannot_activate_or_deactivate_the_bot(self):
        before = self.state.remaining(G)
        self.assertIn("فقط با مالک ربات", await self.say("!فعال 99", GADMIN))
        self.assertIn("فقط با مالک ربات", await self.say("!فعال دائم", GADMIN))
        self.assertIn("فقط با مالک ربات", await self.say("!غیرفعال", GADMIN))
        self.assertTrue(self.state.is_active(G))
        self.assertAlmostEqual(self.state.remaining(G), before, delta=5)

    async def test_they_cannot_use_the_shared_ban_list(self):
        self.assertIn("فقط برای مالک ربات و ادمین‌های ربات", await self.say("!بن‌همه 123456789", GADMIN))
        self.assertIn("فقط برای مالک ربات و ادمین‌های ربات", await self.say("!رفع‌بن‌همه 123456789", GADMIN))
        self.assertEqual(self.state.gbans, {})
        self.assertEqual(self.client.banned, [])

    async def test_they_cannot_appoint_bot_admins(self):
        self.assertIn("فقط برای مالک ربات", await self.say("!ادمین 12345", GADMIN))
        self.assertIn("فقط برای مالک ربات", await self.say("!ادمین‌ها", GADMIN))
        self.assertIn("فقط برای مالک ربات", await self.say("!حذف‌ادمین 12345", GADMIN))
        self.assertEqual(self.state.admins, {})

    async def test_what_the_creator_could_not_do_stays_with_the_owner(self):
        self.assertIn("فقط با مالک ربات", await self.say("!غیرفعال", CREATOR))
        self.assertIn("فقط برای مالک ربات و ادمین‌های ربات", await self.say("!بن‌همه 123456789", CREATOR))
        self.assertEqual(self.state.gbans, {})
        self.assertTrue(self.state.is_active(G))

    async def test_the_owner_and_the_bot_admins_still_can_everything(self):
        self.state.add_admin(ADMIN)
        self.assertIn("🚫", await self.say("!بن‌همه 123456789", ADMIN))
        self.assertIn("123456789", [str(u) for u in self.state.gbans])
        self.assertIn("✅", await self.say("!ادمین 12345", OWNER))
        self.assertIn(12345, self.state.admins)
        self.assertIn("متوقف", await self.say("!غیرفعال", OWNER))

    async def test_the_public_commands_are_for_everyone_as_before(self):
        await self.say("!قوانین ۱. مؤدب باشید", GADMIN)
        reply = await self.say("!قوانین", MEMBER)
        self.assertIn("مؤدب باشید", reply)

    async def test_a_member_is_still_a_member(self):
        for text in ("!لینک روشن", "!فعال 30", "!بن‌همه 123456789", "!ادمین 12345", "!قفل", "!مدیران خاموش"):
            self.assertIsNone(await self.say(text, MEMBER), text)
        self.assertFalse(self.on("links"))
        self.assertTrue(self.on("gadmins"))

    async def test_two_group_admins_in_a_row_are_not_dropped(self):
        """The lookup of «is this person an admin?» is cached, so quick commands all get an answer."""
        self.assertIn("روشن شد", await self.say("!لینک روشن", GADMIN))
        self.assertIn("روشن شد", await self.say("!فلود روشن", GADMIN))
        self.assertIn("روشن شد", await self.say("!سرویس روشن", GADMIN))
        self.assertIn("روشن شد", await self.say("!لینک روشن", GADMIN2))          # another admin, the same second
        self.assertEqual([c for c in self.client.perm_calls if c[1] == GADMIN].__len__(), 1)


# ===================================================== when it does not apply
class ScopeTests(GBase):
    async def test_it_belongs_to_one_group(self):
        await self.allowed(G)
        await self.active(G2)
        self.assertIn("روشن شد", await self.say("!لینک روشن", GADMIN, G))
        self.assertIsNone(await self.say("!لینک روشن", GADMIN, G2))
        self.assertFalse(self.on("links", G2))

    async def test_a_group_that_is_not_active_is_back_to_owner_and_bot_admins(self):
        await self.allowed()
        await self.say("!غیرفعال", OWNER)
        self.assertFalse(self.state.is_active(G))
        self.assertIsNone(await self.say("!لینک روشن", GADMIN))
        self.assertIsNone(await self.say("!مدیران", GADMIN))
        self.assertFalse(self.on("links"))
        self.assertTrue(self.on("gadmins"))                          # remembered, as the other switches are
        await self.say("!فعال 30", OWNER)
        self.assertIn("روشن شد", await self.say("!لینک روشن", GADMIN))

    async def test_an_expired_activation_ends_it_too(self):
        await self.allowed()
        self.state.groups[G]["until"] = 1.0                          # long ago
        self.assertFalse(self.state.is_active(G))
        self.assertIsNone(await self.say("!لینک روشن", GADMIN))

    async def test_turning_it_off_works_at_once(self):
        await self.allowed()
        self.assertIn("روشن شد", await self.say("!لینک روشن", GADMIN))
        await self.say("!مدیران خاموش", CREATOR)
        self.assertIsNone(await self.say("!فلود روشن", GADMIN))          # the permission cache does not matter
        self.assertFalse(self.on("flood"))

    async def test_if_the_admin_list_cannot_be_read_nobody_is_let_in(self):
        await self.allowed()
        self.client.perm_error = True
        self.assertIsNone(await self.say("!لینک روشن", GADMIN))
        self.assertFalse(self.on("links"))

    async def test_an_anonymous_admin_cannot_be_told_apart(self):
        await self.allowed()
        self.assertIsNone(await self.say("!لینک روشن", ANON))
        self.assertFalse(self.on("links"))

    async def test_a_person_who_is_not_an_admin_stays_out_even_if_the_switch_is_on(self):
        await self.allowed()
        self.client.perms[(G, MEMBER)] = Perm()
        self.assertIsNone(await self.say("!لینک روشن", MEMBER))

    async def test_lookups_stay_limited(self):
        """Strangers typing commands cannot make the bot ask Telegram without limit (4 lookups in 6 seconds)."""
        await self.allowed()
        before = len(self.client.perm_calls)
        for uid in range(2000, 2012):
            await self.say("!لینک روشن", uid)
        self.assertLessEqual(len(self.client.perm_calls) - before, 4)
        self.assertFalse(self.on("links"))

    async def test_one_stranger_asks_telegram_only_once(self):
        await self.allowed()
        before = len(self.client.perm_calls)
        for _ in range(6):
            await self.say("!لینک روشن", 2000)
        self.assertEqual(len(self.client.perm_calls) - before, 1)


# ===================================================== the owner hears about attempts
class AttemptTests(GBase):
    async def test_a_group_admin_who_tries_to_activate_is_reported_once(self):
        await self.allowed()
        self.assertIn("فقط با مالک ربات", await self.say("!فعال 30", GADMIN))
        await self.let_background_run()
        told = [s.text for s in self.client.sent if s.chat == OWNER and "silent" in s.kw]
        self.assertEqual(len(told), 1)
        self.assertIn("(ادمین گروه)", told[0])
        self.assertIn(str(GADMIN), told[0])
        await self.say("!فعال 60", GADMIN)
        await self.let_background_run()
        told = [s.text for s in self.client.sent if s.chat == OWNER and "silent" in s.kw]
        self.assertEqual(len(told), 1)

    async def test_the_creators_attempt_is_still_reported_as_before(self):
        await self.active()
        await self.say("!فعال 60", CREATOR)
        await self.let_background_run()
        told = [s.text for s in self.client.sent if s.chat == OWNER and "silent" in s.kw]
        self.assertTrue(told and "(سازندهٔ گروه)" in told[0])


if __name__ == "__main__":
    unittest.main()
