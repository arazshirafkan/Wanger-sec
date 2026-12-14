"""Queue limits must provide bounded memory without permanently losing replayable source posts."""
from fakes import Base, G, SRC, BOT, Msg
from delivery import QUEUE_LIMIT
from pressing import PRESS_QUEUE_LIMIT


class QueueBackpressureTests(Base):
    async def test_full_router_queue_does_not_consume_mirror_cursor(self):
        for i in range(QUEUE_LIMIT):
            self.g._enqueue("publish", G, [Msg(f"queued {i}", chat=G)])

        dropped = Msg("source post", chat=SRC)
        key = (SRC, dropped.id)
        self.g._enqueue("mirror", SRC, [dropped])

        self.assertEqual(self.g.queue.qsize(), QUEUE_LIMIT)
        self.assertEqual(self.state.settings.get("cur", {}).get(str(SRC), 0), 0)
        self.assertNotIn(key, self.g._seen_set)

        # Once capacity returns, the same source post can be accepted and its
        # cursor advances normally.
        self.g.queue.get_nowait()
        self.g.queue.task_done()
        self.g._enqueue("mirror", SRC, [dropped])

        self.assertEqual(self.g.queue.qsize(), QUEUE_LIMIT)
        self.assertEqual(self.state.settings["cur"][str(SRC)], dropped.id)
        self.assertIn(key, self.g._seen_set)

    async def test_press_queue_stays_within_its_capacity(self):
        for i in range(PRESS_QUEUE_LIMIT + 25):
            self.g._press_enqueue(BOT, Msg(f"button post {i}", chat=BOT))

        self.assertEqual(self.g.press_queue.qsize(), PRESS_QUEUE_LIMIT)
        self.assertEqual(len(self.g._press_pending), PRESS_QUEUE_LIMIT)


if __name__ == "__main__":
    import unittest
    unittest.main()
