"""Startup must fail closed instead of overwriting an unreadable saved state."""
import asyncio
import unittest

import main
from state import State


class Store:
    def __init__(self, raw):
        self.raw = raw

    async def load(self):
        return self.raw


class StartupStateTests(unittest.TestCase):
    def test_unreadable_json_is_not_replaced_with_empty_state(self):
        async def run():
            stop = asyncio.Event()
            with self.assertRaisesRegex(RuntimeError, "refusing to start with an empty state"):
                await main._load_state(Store("{not-json"), stop, State, lambda _e: False)

        asyncio.run(run())

    def test_empty_state_file_is_not_treated_as_missing(self):
        async def run():
            stop = asyncio.Event()
            with self.assertRaisesRegex(RuntimeError, "refusing to start with an empty state"):
                await main._load_state(Store(""), stop, State, lambda _e: False)

        asyncio.run(run())

    def test_invalid_state_shape_is_not_replaced_with_empty_state(self):
        async def run():
            stop = asyncio.Event()
            with self.assertRaisesRegex(RuntimeError, "refusing to start with an empty state"):
                await main._load_state(Store('{"groups": {"-10": null}}'), stop, State,
                                       lambda _e: False)

        asyncio.run(run())

    def test_missing_state_still_starts_fresh(self):
        async def run():
            stop = asyncio.Event()
            state = await main._load_state(Store(None), stop, State, lambda _e: False)
            self.assertIsInstance(state, State)
            self.assertEqual(state.groups, {})

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
