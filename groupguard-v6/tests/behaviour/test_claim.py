"""Security tests for the one-time bot-admin claim code."""
import re

from fakes import MEMBER, OWNER, Base


class ClaimCodeTests(Base):
    async def issue_code(self):
        _, event = await self.private_msg("/addadmin", OWNER)
        match = re.search(r"!پذیرش (\d{6})", event.replies[0])
        self.assertIsNotNone(match)
        return match.group(1)

    async def test_claim_code_is_accepted_in_private_chat(self):
        code = await self.issue_code()

        _, event = await self.private_msg(f"!پذیرش {code}", sender=MEMBER)

        self.assertIn("ادمین ربات هستی", event.replies[0])
        self.assertIn(MEMBER, self.state.admins)
        self.assertIsNone(self.g._claim)

    async def test_exposed_group_claim_code_is_revoked_without_granting_admin(self):
        code = await self.issue_code()

        _, event = await self.group_msg(f"!پذیرش {code}", sender=MEMBER)

        self.assertNotIn(MEMBER, self.state.admins)
        self.assertIsNone(self.g._claim)
        self.assertIn("باطل شد", event.replies[0])
        self.assertIn("پیوی", event.replies[0])

    async def test_wrong_code_in_group_does_not_revoke_the_real_code(self):
        code = await self.issue_code()
        wrong = ("1" if code[0] != "1" else "2") + code[1:]

        await self.group_msg(f"!پذیرش {wrong}", sender=MEMBER)

        self.assertNotIn(MEMBER, self.state.admins)
        self.assertIsNotNone(self.g._claim)
