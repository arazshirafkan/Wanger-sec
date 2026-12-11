"""Behaviour tests for two things (fake Telethon, no network):

  * forwarding CATEGORIES - several source channels -> one destination, other sources -> another destination
    (/addsrc @a @b خبر, /adddst @x خبر, /setcat, /routes, /botdst @bot خبر)
  * appointing BOT ADMINS - people who may type «!فعال 30»: by reply in a group, by a one-time code,
    by id or @username, and what happens when something goes wrong.

Run:  python tests/behaviour/test_routes.py
"""
import asyncio
import os
import re
import sys
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fakes import (ADMIN, BOT, DST, DST2, G, ME, MEMBER, OWNER, SRC, Base, Ev, Msg, Perm,  # noqa: E402
                   types)

# more channels: (number used by Telegram, title, username)
NEWS1 = (1000000100, "News One", "news1")          # = SRC
NEWS2 = (1000000101, "News Two", "news2")
SPORT1 = (1000000102, "Sport One", "sport1")
SPORT2 = (1000000103, "Sport Two", "sport2")
MYNEWS = (1000000200, "My News", "mynews")         # = DST
MYSPORT = (1000000201, "My Sport", "mysport")      # = DST2
MASTER = (1000000202, "Master", "master")
ALL_CHANNELS = (NEWS1, NEWS2, SPORT1, SPORT2, MYNEWS, MYSPORT, MASTER)
BOT2 = 4343


def cid(chan):
    return -(10 ** 12 + chan[0])


class RouteBase(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        for num, title, username in ALL_CHANNELS:
            channel = types.Channel(num, title, username)
            self.client.entities["@" + username] = channel
            self.client.entities[-(10 ** 12 + num)] = channel     # so the bot can find the channel by id
            self.client.perms[(-(10 ** 12 + num), ME)] = Perm(admin=True)

    async def cmd(self, text, **kw):
        _, ev = await self.private_msg(text, **kw)
        return ev.replies[0] if ev.replies else ""

    _n = 0

    async def post(self, chan, text=None, **kw):
        """A post in a source channel. Every post gets its own text (the bot skips repeated texts)."""
        RouteBase._n += 1
        m = Msg(text or f"post number {RouteBase._n}", sender=None, chat=cid(chan), **kw)
        await self.g.on_message(Ev(self.client, m, "channel"))
        await self.drain()
        return m

    def went_to(self):
        return [p[1] for p, _, _ in self.client.forwarded]

    async def tick(self, seconds=0.05):
        await asyncio.sleep(seconds)

    async def setup_two_groups(self):
        """3 news channels -> My News;  2 sport channels -> My Sport."""
        await self.cmd("/addsrc @news1 @news2 خبر")
        await self.cmd("/adddst @mynews خبر")
        await self.cmd("/addsrc @sport1 @sport2 ورزش")
        await self.cmd("/adddst @mysport ورزش")


# ============================================================ forwarding categories
class CategoryRoutingTests(RouteBase):
    async def test_two_groups_of_sources_go_to_their_own_destination(self):
        """The wish itself: some sources -> one destination, other sources -> another destination."""
        reply = await self.cmd("/addsrc @news1 @news2 خبر")
        self.assertEqual(set(self.state.sources), {cid(NEWS1), cid(NEWS2)}, reply)
        self.assertEqual(self.state.sources[cid(NEWS1)]["cats"], ["خبر"])
        await self.cmd("/adddst @mynews خبر")
        await self.cmd("/addsrc @sport1 @sport2 ورزش")
        await self.cmd("/adddst @mysport ورزش")
        await self.post(NEWS1)
        await self.post(NEWS2)
        await self.post(SPORT2)
        await self.post(SPORT1)
        self.assertEqual(self.went_to(), [cid(MYNEWS), cid(MYNEWS), cid(MYSPORT), cid(MYSPORT)])

    async def test_without_categories_it_works_as_before(self):
        await self.cmd("/addsrc @news1")
        await self.cmd("/adddst @mynews")
        await self.cmd("/adddst @mysport")
        await self.post(NEWS1)
        self.assertEqual(self.went_to(), [cid(MYNEWS), cid(MYSPORT)])
        text = await self.cmd("/srcs")
        self.assertIn("عمومی", text)

    async def test_old_state_files_without_categories_keep_working(self):
        self.state.add_source(cid(NEWS1), {"title": "Source", "username": "news1", "hash": 1})
        self.state.add_target(cid(MYNEWS), {"title": "Dest", "username": "mynews", "hash": 2})
        self.state.add_target(cid(MYSPORT), {"title": "Dest2", "username": "mysport", "hash": 3})
        await self.post(NEWS1)
        self.assertEqual(self.went_to(), [cid(MYNEWS), cid(MYSPORT)])

    async def test_categorised_and_general_channels_live_side_by_side(self):
        await self.cmd("/addsrc @news1 خبر")
        await self.cmd("/adddst @mynews خبر")
        await self.cmd("/addsrc @sport1")                          # general
        await self.cmd("/adddst @mysport")                         # general
        await self.post(NEWS1)
        await self.post(SPORT1)
        self.assertEqual(self.went_to(), [cid(MYNEWS), cid(MYSPORT)])

    async def test_a_destination_in_two_categories_gets_both(self):
        await self.setup_two_groups()
        reply = await self.cmd("/adddst @master خبر ورزش")
        self.assertIn("خبر، ورزش", reply)
        await self.post(NEWS1)
        await self.post(SPORT1)
        self.assertEqual(sorted(self.went_to()),
                         sorted([cid(MYNEWS), cid(MASTER), cid(MYSPORT), cid(MASTER)]))

    async def test_a_source_in_two_categories_feeds_both(self):
        await self.setup_two_groups()
        await self.cmd("/setcat @news1 خبر ورزش")
        await self.post(NEWS1)
        self.assertEqual(sorted(self.went_to()), sorted([cid(MYNEWS), cid(MYSPORT)]))

    async def test_a_post_whose_category_has_no_destination_tells_the_owner_once(self):
        await self.cmd("/addsrc @news1 سیاست")
        await self.cmd("/adddst @mynews خبر")
        await self.post(NEWS1)
        await self.post(NEWS1, "again")
        await self.tick()
        self.assertEqual(self.client.forwarded, [])
        told = [t for t in self.client.texts(OWNER) if "سیاست" in t and "/adddst" in t]
        self.assertEqual(len(told), 1, self.client.texts(OWNER))

    async def test_a_removed_source_is_ignored_even_if_its_post_was_waiting(self):
        await self.setup_two_groups()
        m = Msg("late", sender=None, chat=cid(NEWS1))
        await self.cmd("/rmsrc @news1")
        self.client.sent.clear()
        await self.g._deliver("mirror", cid(NEWS1), [m])
        await self.tick()
        self.assertEqual(self.client.forwarded, [])
        self.assertEqual(self.client.texts(OWNER), [])                  # and no false alarm

    async def test_spelling_variants_of_a_category_are_the_same(self):
        await self.cmd("/addsrc @sport1 ورزشی")
        await self.cmd("/adddst @mysport ورزشي")                    # written with the Arabic letter
        await self.post(SPORT1)
        self.assertEqual(self.went_to(), [cid(MYSPORT)])

    async def test_copy_mode_follows_the_same_routes(self):
        await self.setup_two_groups()
        await self.cmd("/mode copy")
        await self.post(NEWS1, "hello")
        copies = [s for s in self.client.sent if isinstance(s.chat, tuple)]
        self.assertEqual([s.chat for s in copies], [("peer", cid(MYNEWS))])

    async def test_duplicates_are_still_blocked_per_destination(self):
        await self.setup_two_groups()
        await self.cmd("/addsrc @news2 خبر")                         # already there: nothing changes
        await self.post(NEWS1, "same text")
        await self.post(NEWS2, "same text")
        self.assertEqual(self.went_to(), [cid(MYNEWS)])


class CategoryCommandTests(RouteBase):
    async def test_many_channels_in_one_command_and_one_bad_one(self):
        reply = await self.cmd("/addsrc @news1 @missing @news2 خبر")
        self.assertEqual(set(self.state.sources), {cid(NEWS1), cid(NEWS2)})
        self.assertIn("پیدا نشد", reply)
        self.assertIn("@missing", reply)
        self.assertEqual(reply.count("✅"), 2)

    async def test_bad_category_names_are_refused(self):
        for text, word in (("/addsrc @news1 123", "عدد"), ("/addsrc @news1 همه", "اسم مجاز"),
                           ("/addsrc @news1 " + "x" * 31, "بلند"),
                           ("/addsrc @news1 a b c d e f", "حداکثر")):
            reply = await self.cmd(text)
            self.assertIn(word, reply, text)
        self.assertEqual(self.state.sources, {})

    async def test_usage_is_explained(self):
        reply = await self.cmd("/addsrc")
        self.assertIn("دسته", reply)
        self.assertIn("/help فوروارد", reply)
        reply = await self.cmd("/setcat")
        self.assertIn("فرمت", reply)

    async def test_re_adding_with_another_category_replaces_it(self):
        await self.cmd("/addsrc @news1 خبر")
        reply = await self.cmd("/addsrc @news1 ورزش")
        self.assertIn("دسته‌اش تغییر کرد", reply)
        self.assertEqual(self.state.sources[cid(NEWS1)]["cats"], ["ورزش"])
        reply = await self.cmd("/addsrc @news1")                       # no category: nothing changes
        self.assertIn("قبلاً ثبت شده", reply)
        self.assertEqual(self.state.sources[cid(NEWS1)]["cats"], ["ورزش"])

    async def test_setcat(self):
        await self.setup_two_groups()
        reply = await self.cmd("/setcat @news1 ورزش")
        self.assertIn("دسته: ورزش", reply)
        self.assertEqual(self.state.sources[cid(NEWS1)]["cats"], ["ورزش"])
        await self.cmd("/setcat @mynews خبر ورزش")                   # a destination, two categories
        self.assertEqual(self.state.targets[cid(MYNEWS)]["cats"], ["خبر", "ورزش"])
        await self.cmd("/setcat @news1 @news2 عمومی")                 # back to the default, two at once
        self.assertNotIn("cats", self.state.sources[cid(NEWS1)])
        self.assertNotIn("cats", self.state.sources[cid(NEWS2)])

    async def test_setcat_mistakes(self):
        await self.setup_two_groups()
        reply = await self.cmd("/setcat @master خبر")
        self.assertIn("جزو کانال‌های ثبت‌شده نیست", reply)
        reply = await self.cmd("/setcat @news1 123")
        self.assertIn("عدد", reply)
        self.assertEqual(self.state.sources[cid(NEWS1)]["cats"], ["خبر"])
        reply = await self.cmd("/setcat @news1 12345678")            # a long number is taken for a channel id
        self.assertIn("فرمت", reply)
        self.assertEqual(self.state.sources[cid(NEWS1)]["cats"], ["خبر"])

    async def test_a_channel_cannot_be_both_source_and_destination(self):
        await self.cmd("/addsrc @news1 خبر")
        reply = await self.cmd("/adddst @news1 خبر")
        self.assertIn("نمی‌تواند", reply)
        self.assertNotIn(cid(NEWS1), self.state.targets)

    async def test_destination_without_admin_rights_is_warned_about(self):
        self.client.perms[(cid(MYNEWS), ME)] = Perm(admin=False)
        reply = await self.cmd("/adddst @mynews خبر")
        self.assertIn("ادمین", reply)
        self.assertIn(cid(MYNEWS), self.state.targets)                # still added
        reply = await self.cmd("/adddst @mysport ورزش")               # here the account is an admin
        self.assertNotIn("⚠️", reply)

    async def test_a_private_channel_by_replying_to_a_forwarded_post(self):
        fwd = Msg("post", sender=OWNER, chat=OWNER,
                  fwd_from=SimpleNamespace(from_id=types.PeerChannel(NEWS1[0])))
        _, ev = await self.private_msg("/addsrc خبر", reply_to=fwd)
        self.assertIn(cid(NEWS1), self.state.sources, ev.replies)
        self.assertEqual(self.state.sources[cid(NEWS1)]["cats"], ["خبر"])
        _, ev = await self.private_msg("/setcat ورزش", reply_to=fwd)
        self.assertEqual(self.state.sources[cid(NEWS1)]["cats"], ["ورزش"], ev.replies)

    async def test_removing_several_channels(self):
        await self.setup_two_groups()
        reply = await self.cmd("/rmsrc @news1 @news2 @nobody")
        self.assertEqual(set(self.state.sources), {cid(SPORT1), cid(SPORT2)})
        self.assertEqual(reply.count("✅"), 2)
        self.assertIn("@nobody", reply)
        reply = await self.cmd("/rmdst @nobody")
        self.assertIn("در فهرست نیست", reply)

    async def test_lists_show_the_categories(self):
        await self.setup_two_groups()
        text = await self.cmd("/srcs")
        self.assertIn("News One", text)
        self.assertIn("دسته: ورزش", text)
        text = await self.cmd("/dsts")
        self.assertIn("My News", text)
        self.assertIn("دسته: خبر", text)

    async def test_persian_command_words(self):
        await self.cmd("/مبدا @news1 خبر")
        await self.cmd("/مقصد @mynews خبر")
        self.assertEqual(self.state.sources[cid(NEWS1)]["cats"], ["خبر"])
        self.assertIn(cid(MYNEWS), self.state.targets)
        self.assertIn("News One", await self.cmd("/مبداها"))
        self.assertIn("My News", await self.cmd("/مقصدها"))
        self.assertIn("خبر", await self.cmd("/مسیرها"))
        await self.cmd("/دسته @news1 ورزش")
        self.assertEqual(self.state.sources[cid(NEWS1)]["cats"], ["ورزش"])
        await self.cmd("/حذف‌مبدأ @news1")
        self.assertEqual(self.state.sources, {})

    async def test_strangers_cannot_use_the_commands(self):
        await self.private_msg("/addsrc @news1 خبر", sender=MEMBER)
        await self.private_msg("/addsrc @news1 خبر", sender=ADMIN)
        self.assertEqual(self.state.sources, {})

    async def test_the_group_does_not_get_these_commands(self):
        _, ev = await self.group_msg("/addsrc @news1 خبر", sender=OWNER)
        self.assertEqual(self.state.sources, {})


class RoutesOverviewTests(RouteBase):
    async def test_empty(self):
        text = await self.cmd("/routes")
        self.assertIn("/addsrc", text)

    async def test_overview_lists_every_category_with_its_channels(self):
        await self.setup_two_groups()
        text = await self.cmd("/routes")
        self.assertIn("📂 خبر", text)
        self.assertIn("📂 ورزش", text)
        news = text.split("📂 خبر")[1].split("📂")[0]
        self.assertIn("News One", news)
        self.assertIn("News Two", news)
        self.assertIn("My News", news)
        self.assertNotIn("Sport", news)
        self.assertNotIn("⚠️", text)

    async def test_problems_are_marked(self):
        await self.cmd("/addsrc @news1 سیاست")                      # no destination for it
        await self.cmd("/adddst @mysport ورزش")                     # no source for it
        text = await self.cmd("/routes")
        self.assertIn("هیچ مقصدی ندارد", text)
        self.assertIn("/adddst @کانال سیاست", text)
        self.assertIn("مبدأیی ندارد", text)
        self.assertIn("/addsrc @کانال ورزش", text)

    async def test_a_destination_fed_only_by_a_robot_is_not_flagged(self):
        await self.cmd("/adddst @mysport ورزش")
        self.state.add_bot(BOT, "@pub")
        text = await self.cmd("/routes")
        self.assertNotIn("مبدأیی ندارد", text)
        self.assertIn("🤖", text)
        self.assertIn("@pub", text)

    async def test_status_counts_categories(self):
        await self.setup_two_groups()
        text = await self.cmd("/status")
        self.assertIn("دسته‌ها: 2", text)


# ============================================================ robots and categories
class RobotCategoryTests(RouteBase):
    async def setUp2(self):
        await self.setup_two_groups()
        self.state.add_bot(BOT, "@pub")
        self.state.add_bot(BOT2, "@pub2")

    async def publish(self, text="hello", sender=BOT):
        await self.private_msg(text, sender=sender)
        await self.drain()

    async def test_a_robot_can_be_tied_to_a_category(self):
        await self.setUp2()
        reply = await self.cmd("/botdst @pub خبر")
        self.assertEqual(self.state.bot_cats(BOT), ["خبر"], reply)
        self.assertIn("My News", reply)
        await self.publish("from the news robot")
        await self.publish("from the free robot", sender=BOT2)
        self.assertEqual(self.went_to(), [cid(MYNEWS), cid(MYNEWS), cid(MYSPORT)])

    async def test_channels_and_categories_together(self):
        await self.setUp2()
        reply = await self.cmd("/botdst @pub خبر @mysport")
        self.assertEqual(self.state.bot_dst(BOT), [cid(MYSPORT)], reply)
        self.assertEqual(self.state.bot_cats(BOT), ["خبر"])
        await self.publish()
        self.assertEqual(sorted(self.went_to()), sorted([cid(MYNEWS), cid(MYSPORT)]))

    async def test_a_new_destination_of_the_category_is_included_automatically(self):
        await self.setUp2()
        await self.cmd("/botdst @pub خبر")
        await self.cmd("/adddst @master خبر")
        await self.publish()
        self.assertEqual(sorted(self.went_to()), sorted([cid(MYNEWS), cid(MASTER)]))

    async def test_all_clears_the_category_too(self):
        await self.setUp2()
        await self.cmd("/botdst @pub خبر")
        await self.cmd("/botdst @pub all")
        self.assertFalse(self.state.bot_restricted(BOT))
        await self.publish()
        self.assertEqual(sorted(self.went_to()), sorted([cid(MYNEWS), cid(MYSPORT)]))

    async def test_mistakes(self):
        await self.setUp2()
        reply = await self.cmd("/botdst @pub نامعلوم")
        self.assertIn("/routes", reply)
        reply = await self.cmd("/botdst @pub @unknown")
        self.assertIn("جزو کانال‌های مقصد نیست", reply)
        self.assertFalse(self.state.bot_restricted(BOT))

    async def test_a_category_that_only_has_sources_cannot_be_chosen(self):
        await self.setUp2()
        await self.cmd("/addsrc @sport1 سیاست")                    # a category without any destination
        reply = await self.cmd("/botdst @pub سیاست")
        self.assertIn("/routes", reply)
        self.assertFalse(self.state.bot_restricted(BOT))

    async def test_listing_shows_the_category(self):
        await self.setUp2()
        await self.cmd("/botdst @pub ورزش")
        text = await self.cmd("/bots")
        self.assertIn("[دسته: ورزش]", text)
        self.assertIn("My Sport", text)
        self.assertIn("همهٔ مقصدها", text)                          # the other robot

    async def test_a_restricted_robot_whose_category_lost_its_destinations_posts_nowhere(self):
        await self.setUp2()
        await self.cmd("/botdst @pub ورزش")
        await self.cmd("/rmdst @mysport")
        self.assertTrue(self.state.bot_restricted(BOT))
        await self.publish()
        await self.publish("again")
        await self.tick()
        self.assertEqual(self.client.forwarded, [])
        told = [t for t in self.client.texts(OWNER) if "هیچ مقصد مجازی" in t]
        self.assertEqual(len(told), 1)

    async def test_mirrored_posts_do_not_depend_on_robot_settings(self):
        await self.setUp2()
        await self.cmd("/botdst @pub none")
        await self.post(NEWS1)
        self.assertEqual(self.went_to(), [cid(MYNEWS)])


# ============================================================ bot admins
class AdminByReplyTests(RouteBase):
    async def test_owner_replies_in_the_group_and_the_person_becomes_admin(self):
        their = Msg("سلام", sender=ADMIN, name="Reza")
        _, ev = await self.group_msg("!ادمین", sender=OWNER, reply_to=their)
        self.assertTrue(self.state.is_admin(ADMIN), ev.replies)
        self.assertIn("ادمین ربات شد", ev.replies[0])
        self.assertIn("!فعال 30", ev.replies[0])
        self.assertEqual(self.state.admins[ADMIN], "Reza")
        # ... and he can switch the bot on in the group
        _, ev = await self.group_msg("!فعال 30", sender=ADMIN)
        self.assertTrue(self.state.is_active(G), ev.replies)

    async def test_the_english_word_works_too(self):
        _, ev = await self.group_msg("/addadmin", sender=OWNER, reply_to=Msg("hi", sender=ADMIN))
        self.assertTrue(self.state.is_admin(ADMIN))

    async def test_already_an_admin(self):
        self.state.add_admin(ADMIN, "Reza")
        _, ev = await self.group_msg("!ادمین", sender=OWNER, reply_to=Msg("hi", sender=ADMIN))
        self.assertIn("از قبل", ev.replies[0])

    async def test_by_numeric_id_or_username_inside_the_group(self):
        _, ev = await self.group_msg("!ادمین 777888", sender=OWNER)
        self.assertTrue(self.state.is_admin(777888), ev.replies)
        self.client.entities["@ali"] = types.User(666777, first_name="Ali", username="ali")
        await self.group_msg("!ادمین @ali", sender=OWNER)
        self.assertTrue(self.state.is_admin(666777))

    async def test_without_a_reply_the_group_explains(self):
        _, ev = await self.group_msg("!ادمین", sender=OWNER)
        self.assertIn("ریپلای", ev.replies[0])
        self.assertEqual(self.state.admins, {})

    async def test_a_bot_admin_cannot_appoint_others(self):
        self.state.add_admin(ADMIN, "Reza")
        _, ev = await self.group_msg("!ادمین", sender=ADMIN, reply_to=Msg("hi", sender=MEMBER))
        self.assertIn("فقط برای مالک", ev.replies[0])
        self.assertFalse(self.state.is_admin(MEMBER))

    async def test_the_group_creator_cannot_either(self):
        self.client.perms[(G, 777)] = Perm(creator=True)
        _, ev = await self.group_msg("!ادمین", sender=777, reply_to=Msg("hi", sender=MEMBER))
        self.assertIn("فقط برای مالک", ev.replies[0])
        self.assertFalse(self.state.is_admin(MEMBER))

    async def test_ordinary_members_are_ignored(self):
        _, ev = await self.group_msg("!ادمین", sender=MEMBER, reply_to=Msg("hi", sender=ADMIN))
        self.assertEqual(ev.replies, [])
        self.assertEqual(self.state.admins, {})

    async def test_replying_to_a_channel_or_an_anonymous_admin_is_explained(self):
        for sender in (-1001000000999, 777000):
            _, ev = await self.group_msg("!ادمین", sender=OWNER, reply_to=Msg("hi", sender=sender))
            self.assertIn("کاربر عادی نیست", ev.replies[0])
        self.assertEqual(self.state.admins, {})

    async def test_the_owner_and_the_account_itself_are_not_added(self):
        _, ev = await self.group_msg("!ادمین", sender=OWNER, reply_to=Msg("hi", sender=OWNER))
        self.assertIn("مالک", ev.replies[0])
        _, ev = await self.group_msg("!ادمین", sender=OWNER, reply_to=Msg("hi", sender=ME))
        self.assertIn("خودِ اکانت", ev.replies[0])
        self.assertEqual(self.state.admins, {})

    async def test_remove_by_reply_and_list(self):
        self.state.add_admin(ADMIN, "Reza")
        _, ev = await self.group_msg("!ادمین‌ها", sender=OWNER)
        self.assertIn("Reza", ev.replies[0])
        _, ev = await self.group_msg("!حذف‌ادمین", sender=OWNER, reply_to=Msg("hi", sender=ADMIN))
        self.assertFalse(self.state.is_admin(ADMIN), ev.replies)
        _, ev = await self.group_msg("!ادمین‌ها", sender=OWNER)
        self.assertIn("هنوز ادمینی", ev.replies[0])
        _, ev = await self.group_msg("!حذف‌ادمین", sender=ADMIN, reply_to=Msg("hi", sender=MEMBER))
        self.assertEqual(ev.replies, [])                      # an ex-admin is an ordinary member again

    async def test_a_removed_admin_can_no_longer_activate(self):
        self.state.add_admin(ADMIN, "Reza")
        await self.group_msg("!حذف‌ادمین", sender=OWNER, reply_to=Msg("hi", sender=ADMIN))
        await self.group_msg("!فعال 30", sender=ADMIN)
        self.assertFalse(self.state.is_active(G))


class AdminByIdTests(RouteBase):
    async def test_a_username_that_cannot_be_found_gets_a_helpful_answer(self):
        reply = await self.cmd("/addadmin @ghost")
        self.assertIn("❌", reply)
        self.assertNotIn("ValueError", reply)
        self.assertIn("!ادمین", reply)                         # points to the reply method
        self.assertIn("/addadmin 123456789", reply)
        self.assertEqual(self.state.admins, {})

    async def test_a_channel_is_not_a_user(self):
        reply = await self.cmd("/addadmin @news1")
        self.assertIn("این یک کاربر نیست", reply)

    async def test_the_confirmation_says_what_to_do_next(self):
        reply = await self.cmd("/addadmin 555123")
        self.assertIn("!فعال 30", reply)
        self.assertIn("555123", reply)
        reply = await self.cmd("/addadmin 555123")
        self.assertIn("از قبل", reply)

    async def test_the_persian_words_work_in_private_too(self):
        await self.cmd("!ادمین 555123")
        self.assertTrue(self.state.is_admin(555123))
        self.assertIn("555123", await self.cmd("!ادمین‌ها"))
        await self.cmd("!حذف‌ادمین 555123")
        self.assertFalse(self.state.is_admin(555123))

    async def test_a_hidden_forward_is_explained(self):
        fwd = Msg("hi", sender=OWNER, chat=OWNER, fwd_from=SimpleNamespace(from_id=None, from_name="Hidden"))
        _, ev = await self.private_msg("/addadmin", reply_to=fwd)
        self.assertIn("جلوی نمایش", ev.replies[0])
        self.assertEqual(self.state.admins, {})

    async def test_a_contact_card_works(self):
        class MessageMediaContact:
            user_id = 888333

        card = Msg("", sender=OWNER, chat=OWNER, media=MessageMediaContact())
        self.client.entities[888333] = types.User(888333, first_name="Sara", username="sara")
        _, ev = await self.private_msg("/addadmin", reply_to=card)
        self.assertTrue(self.state.is_admin(888333), ev.replies)
        self.assertEqual(self.state.admins[888333], "@sara")

    async def test_a_plain_reply_in_private_names_nobody(self):
        _, ev = await self.private_msg("/addadmin", reply_to=Msg("just text", sender=OWNER, chat=OWNER))
        self.assertIn("/addadmin", ev.replies[0])             # shows the code / ways, and adds nobody
        self.assertEqual(self.state.admins, {})

    async def test_remove_by_username_label_or_failure_text(self):
        self.state.add_admin(555123, "@reza")
        await self.cmd("/rmadmin @reza")
        self.assertFalse(self.state.is_admin(555123))
        reply = await self.cmd("/rmadmin @ghost")
        self.assertIn("❌", reply)
        self.assertIn("/rmadmin 123456789", reply)
        reply = await self.cmd("/rmadmin")
        self.assertIn("!حذف‌ادمین", reply)


class AdminByCodeTests(RouteBase):
    async def new_code(self):
        reply = await self.cmd("/addadmin")
        found = re.search(r"!پذیرش (\d{6})", reply)
        self.assertIsNotNone(found, reply)
        return found.group(1), reply

    async def test_the_command_without_arguments_gives_a_code_and_all_three_ways(self):
        code, reply = await self.new_code()
        for word in ("!ادمین", "/addadmin 123456789", "۳۰ دقیقه", "/help ادمین"):
            self.assertIn(word, reply, word)
        self.assertEqual(self.state.admins, {})               # nobody is appointed yet

    async def test_a_person_uses_the_code_in_a_group(self):
        code, _ = await self.new_code()
        _, ev = await self.group_msg(f"!پذیرش {code}", sender=ADMIN)
        self.assertTrue(self.state.is_admin(ADMIN), ev.replies)
        self.assertIn("ادمین ربات", ev.replies[0])
        self.assertIn("!فعال 30", ev.replies[0])
        await self.tick()
        self.assertTrue([t for t in self.client.texts(OWNER) if str(ADMIN) in t and "ادمین ربات شد" in t])
        _, ev = await self.group_msg("!فعال 30", sender=ADMIN)
        self.assertTrue(self.state.is_active(G))

    async def test_a_person_uses_the_code_in_private(self):
        code, _ = await self.new_code()
        _, ev = await self.private_msg(f"!پذیرش {code}", sender=ADMIN)
        self.assertTrue(self.state.is_admin(ADMIN), ev.replies)
        self.assertIn("ادمین ربات", ev.replies[0])

    async def test_persian_digits_and_other_spellings(self):
        code, _ = await self.new_code()
        persian = code.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
        await self.private_msg(f"/قبول {persian}", sender=ADMIN)
        self.assertTrue(self.state.is_admin(ADMIN))

    async def test_a_code_works_only_once(self):
        code, _ = await self.new_code()
        await self.private_msg(f"!پذیرش {code}", sender=ADMIN)
        _, ev = await self.private_msg(f"!پذیرش {code}", sender=MEMBER)
        self.assertFalse(self.state.is_admin(MEMBER))
        self.assertEqual(ev.replies, [])                      # nothing is outstanding any more: no reaction

    async def test_a_new_code_replaces_the_old_one(self):
        old, _ = await self.new_code()
        new, _ = await self.new_code()
        if old == new:                                        # (1 in a million) make sure they differ
            self.g._claim = ("000000" if old != "000000" else "000001", time.monotonic() + 100)
            old = old if old != "000000" else "000001"
        _, ev = await self.private_msg(f"!پذیرش {old}", sender=ADMIN)
        self.assertFalse(self.state.is_admin(ADMIN))

    async def test_a_wrong_code_is_told_so_and_does_not_use_up_the_real_one(self):
        code, _ = await self.new_code()
        wrong = "000000" if code != "000000" else "000001"
        _, ev = await self.private_msg(f"!پذیرش {wrong}", sender=ADMIN)
        self.assertIn("کد درست نیست", ev.replies[0])
        self.assertFalse(self.state.is_admin(ADMIN))
        self.throttles_off()
        _, ev = await self.private_msg(f"!پذیرش {code}", sender=ADMIN)
        self.assertTrue(self.state.is_admin(ADMIN))

    async def test_a_missing_code_counts_as_wrong(self):
        await self.new_code()
        _, ev = await self.private_msg("!پذیرش", sender=ADMIN)
        self.assertIn("کد درست نیست", ev.replies[0])
        self.assertFalse(self.state.is_admin(ADMIN))

    async def test_without_a_code_nothing_happens(self):
        _, ev = await self.private_msg("!پذیرش 123456", sender=ADMIN)
        self.assertEqual(ev.replies, [])
        _, ev = await self.group_msg("!پذیرش 123456", sender=ADMIN)
        self.assertEqual(ev.replies, [])
        self.assertEqual(self.state.admins, {})

    async def test_an_old_code_is_dead(self):
        code, _ = await self.new_code()
        self.g._claim = (code, time.monotonic() - 1)           # expired a second ago
        _, ev = await self.private_msg(f"!پذیرش {code}", sender=ADMIN)
        self.assertFalse(self.state.is_admin(ADMIN))
        self.assertEqual(ev.replies, [])
        self.assertIsNone(self.g._claim)

    async def test_guessing_is_stopped(self):
        code, _ = await self.new_code()
        wrong = "000000" if code != "000000" else "000001"
        for _ in range(10):
            self.throttles_off()
            await self.private_msg(f"!پذیرش {wrong}", sender=MEMBER)
        await self.tick()
        self.assertIsNone(self.g._claim)                        # the code was cancelled
        self.assertTrue([t for t in self.client.texts(OWNER) if "کدِ اشتباه" in t])
        _, ev = await self.private_msg(f"!پذیرش {code}", sender=ADMIN)      # even the real one is refused now
        self.assertFalse(self.state.is_admin(ADMIN))
        code2, _ = await self.new_code()                       # a new code is refused during the pause ...
        _, ev = await self.private_msg(f"!پذیرش {code2}", sender=ADMIN)
        self.assertFalse(self.state.is_admin(ADMIN))
        self.g._claim_lock_until = 0.0                          # ... and accepted after it
        _, ev = await self.private_msg(f"!پذیرش {code2}", sender=ADMIN)
        self.assertTrue(self.state.is_admin(ADMIN))

    async def test_the_owner_and_admins_cannot_use_a_code(self):
        code, _ = await self.new_code()
        self.state.add_admin(ADMIN, "Reza")
        _, ev = await self.private_msg(f"!پذیرش {code}", sender=ADMIN)
        self.assertEqual(ev.replies, [])
        self.assertIsNotNone(self.g._claim)                     # still unused

    async def test_a_code_typed_as_a_channel_or_service_account_is_ignored(self):
        code, _ = await self.new_code()
        for sender in (-1001000000999, 777000):
            await self.group_msg(f"!پذیرش {code}", sender=sender)
        self.assertEqual(self.state.admins, {})
        self.assertIsNotNone(self.g._claim)

    async def test_the_command_in_a_group_does_not_hand_out_a_code(self):
        _, ev = await self.group_msg("!ادمین", sender=OWNER)
        self.assertNotIn("!پذیرش", ev.replies[0])               # a code shown in a group would be public
        self.assertIsNone(self.g._claim)

    async def test_a_failed_code_is_still_a_normal_message_for_the_rules(self):
        """A wrong code in a group is not a free pass: it is screened like any message."""
        await self.new_code()
        self.activate(links=True)
        _, ev = await self.group_msg("!پذیرش 000000 t.me/spamchannel", sender=MEMBER)
        self.assertTrue(self.client.deleted)


class OwnerIsTheAccountTests(RouteBase):
    cfg_over = {"owner_id": ME}

    async def test_typing_in_a_group_from_the_own_account(self):
        theirs = Msg("hello", sender=ADMIN, name="Reza")
        m = Msg("!ادمین", sender=ME, chat=G, out=True)
        ev = Ev(self.client, m, "group", reply_to=theirs)
        await self.g.on_message(ev)
        self.assertTrue(self.state.is_admin(ADMIN), ev.replies)

    async def test_saved_messages(self):
        m = Msg("/addadmin", sender=ME, chat=ME, out=True)
        ev = Ev(self.client, m, "private")
        await self.g.on_message(ev)
        self.assertRegex(ev.replies[0], r"!پذیرش \d{6}")

    async def test_the_account_itself_cannot_claim_its_own_code(self):
        m = Msg("/addadmin", sender=ME, chat=ME, out=True)
        ev = Ev(self.client, m, "private")
        await self.g.on_message(ev)
        code = re.search(r"!پذیرش (\d{6})", ev.replies[0]).group(1)
        m = Msg(f"!پذیرش {code}", sender=ME, chat=G, out=True)
        await self.g.on_message(Ev(self.client, m, "group"))
        self.assertEqual(self.state.admins, {})
        self.assertIsNotNone(self.g._claim)


class ActivationAttemptTests(RouteBase):
    """Somebody who is not a bot admin types «!فعال 30»: silence in the group, a hint to the owner."""

    async def test_the_owner_is_told_who_tried(self):
        _, ev = await self.group_msg("!فعال 30", sender=ADMIN)
        await self.tick()
        self.assertEqual(ev.replies, [])                                 # nothing is said in the group
        self.assertFalse(self.state.is_active(G))
        told = [t for t in self.client.texts(OWNER) if str(ADMIN) in t]
        self.assertEqual(len(told), 1, self.client.texts(OWNER))
        self.assertIn("!ادمین", told[0])
        self.assertIn(f"/addadmin {ADMIN}", told[0])
        self.assertIn("Test group", told[0])

    async def test_only_once_per_person_and_group(self):
        await self.group_msg("!فعال 30", sender=ADMIN)
        await self.group_msg("!فعال 7", sender=ADMIN)
        await self.group_msg("!on 7", sender=ADMIN)
        await self.tick()
        self.assertEqual(len([t for t in self.client.texts(OWNER) if str(ADMIN) in t]), 1)

    async def test_it_is_not_a_way_to_flood_the_owner(self):
        for uid in range(9000, 9020):
            await self.group_msg("!فعال 30", sender=uid)
        await self.tick()
        self.assertLessEqual(len([t for t in self.client.texts(OWNER) if "ادمین ربات نیست" in t]), 1)

    async def test_the_group_creator_is_answered_and_the_owner_hears_about_it_too(self):
        self.client.perms[(G, 777)] = Perm(creator=True)
        _, ev = await self.group_msg("!فعال 30", sender=777)
        await self.tick()
        self.assertIn("فقط با مالک ربات", ev.replies[0])
        self.assertFalse(self.state.is_active(G))
        told = [t for t in self.client.texts(OWNER) if "777" in t]
        self.assertEqual(len(told), 1)
        self.assertIn("سازندهٔ گروه", told[0])

    async def test_admins_and_the_owner_cause_no_message(self):
        self.state.add_admin(ADMIN, "Reza")
        await self.group_msg("!فعال 30", sender=ADMIN)
        await self.group_msg("!فعال 30", sender=OWNER)
        await self.tick()
        self.assertEqual([t for t in self.client.texts(OWNER) if "ادمین ربات نیست" in t], [])

    async def test_other_commands_and_channels_do_not_count(self):
        await self.group_msg("!وضعیت", sender=MEMBER)
        await self.group_msg("!لینک روشن", sender=MEMBER)
        await self.group_msg("!فعال 30", sender=-1001000000999)          # a channel writing
        await self.tick()
        self.assertEqual(self.client.texts(OWNER), [])


# ============================================================ help
class HelpTopicBehaviourTests(RouteBase):
    async def test_topics_in_private(self):
        import texts
        for word, page in (("ادمین", texts.HELP_ADMIN), ("فوروارد", texts.HELP_FORWARD),
                           ("شروع", texts.HELP_START), ("مشکل", texts.HELP_PROBLEMS),
                           ("ربات‌ها", texts.HELP_BOTS), ("دستورها", texts.HELP_COMMANDS)):
            self.assertEqual(await self.cmd(f"/help {word}"), page, word)

    async def test_unknown_topic_shows_the_menu(self):
        reply = await self.cmd("/help چیزعجیب")
        self.assertIn("نمی‌شناسم", reply)
        self.assertIn("/help ادمین", reply)

    async def test_the_owner_can_ask_a_topic_inside_a_group(self):
        import texts
        _, ev = await self.group_msg("!راهنما ادمین", sender=OWNER)
        self.assertEqual(ev.replies[0], texts.HELP_ADMIN)
        _, ev = await self.group_msg("!راهنما", sender=OWNER)
        self.assertEqual(ev.replies[0], texts.HELP_GROUP)

    async def test_the_group_help_mentions_the_admin_commands(self):
        _, ev = await self.group_msg("!راهنما", sender=OWNER)
        self.assertIn("!ادمین", ev.replies[0])


if __name__ == "__main__":
    unittest.main(verbosity=1)
