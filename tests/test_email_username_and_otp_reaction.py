from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kokuchi.cogs.auth import AuthCog
from kokuchi.services.vrchat_api import VRChatAPI


def _make_api(configured_username: str, current_user) -> VRChatAPI:
    persistence = MagicMock()
    api = VRChatAPI({'username': configured_username, 'password': 'pw'}, persistence)
    api.current_user = current_user
    return api


class TestMatchesConfiguredAccount:
    def test_exact_username_case_insensitive(self):
        user = SimpleNamespace(username='InkuTech', obfuscated_email='m***@inkutech.jp')
        assert _make_api('inkutech', user)._matches_configured_account() is True

    def test_email_matches_obfuscated_email(self):
        user = SimpleNamespace(username='inkutech', obfuscated_email='m***@inkutech.jp')
        assert _make_api('mail@inkutech.jp', user)._matches_configured_account() is True

    def test_email_matches_obfuscated_email_case_insensitive(self):
        user = SimpleNamespace(username='inkutech', obfuscated_email='M***@InkuTech.jp')
        assert _make_api('mail@inkutech.jp', user)._matches_configured_account() is True

    def test_email_mismatch_rejected(self):
        user = SimpleNamespace(username='inkutech', obfuscated_email='m***@inkutech.jp')
        assert _make_api('other@example.com', user)._matches_configured_account() is False

    def test_username_mismatch_rejected(self):
        user = SimpleNamespace(username='inkutech', obfuscated_email='m***@inkutech.jp')
        assert _make_api('someone_else', user)._matches_configured_account() is False


class TestOtpSuccessReaction:
    @pytest.mark.asyncio
    async def test_adds_checkmark_reaction_on_otp_success(self):
        bot = MagicMock()
        config = {'discord': {'admin_id': '12345'}}
        vrchat_api = MagicMock()
        cog = AuthCog(bot, config, vrchat_api)

        reply_msg = AsyncMock()
        cog._last_otp_reply = reply_msg

        await cog._on_otp_result(True)

        reply_msg.add_reaction.assert_awaited_once_with("✅")
        assert cog._last_otp_reply is None

    @pytest.mark.asyncio
    async def test_failure_reacts_and_replies_with_invalid_message(self):
        bot = MagicMock()
        config = {'discord': {'admin_id': '12345'}}
        vrchat_api = MagicMock()
        cog = AuthCog(bot, config, vrchat_api)

        reply_msg = AsyncMock()
        cog._last_otp_reply = reply_msg

        await cog._on_otp_result(False)

        reply_msg.add_reaction.assert_awaited_once_with("❌")
        reply_msg.reply.assert_awaited_once()
        assert cog._last_otp_reply is None
