"""Background task failures must be retrieved and logged by the shared supervisor."""
import asyncio

from fakes import Base


class BackgroundTaskTests(Base):
    async def _failing_task(self):
        raise RuntimeError("expected background failure")

    async def _assert_failure_is_logged(self, create_task):
        with self.assertLogs("groupguard", level="ERROR") as captured:
            task = create_task(self._failing_task())
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(0)
        self.assertTrue(any("background task failed" in line for line in captured.output))

    async def test_spawn_logs_unhandled_background_failure(self):
        await self._assert_failure_is_logged(self.g._spawn)

    async def test_delivery_tasks_use_the_shared_supervisor(self):
        await self._assert_failure_is_logged(self.g._task)
