from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from vrchatapi.exceptions import ApiException

from kokuchi.cogs.auth import AuthCog
from kokuchi.common.messages import Messages
from kokuchi.common.models import OtpResponse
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


class TestOtpResponseFlow:
    @pytest.mark.asyncio
    async def test_request_otp_returns_handle_that_reacts_on_success_and_error(self):
        bot = MagicMock()
        prompt_msg = AsyncMock()
        prompt_msg.id = 999
        dm_channel = AsyncMock()
        dm_channel.send.return_value = prompt_msg
        user = AsyncMock()
        user.create_dm.return_value = dm_channel
        bot.fetch_user = AsyncMock(return_value=user)

        vrchat_api = MagicMock()
        cog = AuthCog(bot, {'discord': {'admin_id': '12345'}}, vrchat_api)

        reply_msg = AsyncMock()
        reply_msg.author = MagicMock(bot=False, id=12345)
        reply_msg.channel = MagicMock(spec=discord.DMChannel)
        reply_msg.reference = MagicMock(message_id=999)
        reply_msg.content = " 123456 "

        async def _send_reply():
            await asyncio.sleep(0)
            await cog.on_message(reply_msg)

        task = asyncio.create_task(_send_reply())
        response = await cog._request_otp("TOTP 2FA", retry_message=Messages.Discord.OTP_INVALID)
        await task

        assert response is not None
        assert response.code == "123456"
        sent_prompt = dm_channel.send.call_args[0][0]
        assert Messages.Discord.OTP_INVALID in sent_prompt
        assert "TOTP 2FA" in sent_prompt

        await response.on_result(True, None)
        reply_msg.add_reaction.assert_awaited_with("✅")
        reply_msg.reply.assert_not_awaited()

        reply_msg.add_reaction.reset_mock()
        await response.on_result(False, "TOTP 2FA failed: 500")
        reply_msg.add_reaction.assert_awaited_with("❌")
        reply_msg.reply.assert_awaited_once_with("TOTP 2FA failed: 500")

    @pytest.mark.asyncio
    async def test_run_otp_loop_400_retries_with_retry_message_and_reacts(self):
        api = _make_api('inkutech', None)
        first_cb = AsyncMock()
        second_cb = AsyncMock()
        api.otp_callback = AsyncMock(side_effect=[
            OtpResponse(code="000000", on_result=first_cb),
            OtpResponse(code="123456", on_result=second_cb),
        ])
        verify = MagicMock(side_effect=[ApiException(status=400, reason="Bad Request"), None])

        result = await api._run_otp_loop("TOTP 2FA", verify)

        assert result.success is True
        first_cb.assert_awaited_once_with(False, None)
        second_cb.assert_awaited_once_with(True, None)
        assert api.otp_callback.call_args_list[0].kwargs == {"retry_message": None}
        assert api.otp_callback.call_args_list[1].kwargs == {"retry_message": Messages.Discord.OTP_INVALID}

    @pytest.mark.asyncio
    async def test_run_otp_loop_non_400_reports_error_to_callback(self):
        api = _make_api('inkutech', None)
        cb = AsyncMock()
        api.otp_callback = AsyncMock(return_value=OtpResponse(code="123456", on_result=cb))
        verify = MagicMock(side_effect=ApiException(status=500, reason="Internal Error"))

        result = await api._run_otp_loop("TOTP 2FA", verify)

        assert result.success is False
        cb.assert_awaited_once()
        success_arg, err_arg = cb.call_args[0]
        assert success_arg is False
        assert "TOTP 2FA failed" in err_arg
