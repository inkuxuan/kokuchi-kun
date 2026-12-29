from __future__ import annotations

import asyncio
import logging
import uuid
from typing import TYPE_CHECKING

import discord
from discord.ext import commands
from kokuchi.common.messages import Messages
from kokuchi.common.models import OtpResponse

if TYPE_CHECKING:
    from kokuchi.services.vrchat_api import VRChatAPI

logger = logging.getLogger(__name__)


class AuthCog(commands.Cog):
    """Handles VRChat authentication concerns (OTP requests via DM).

    This cog is responsible for bot-level admin interactions — specifically,
    relaying OTP codes from the configured admin user to the VRChat API.
    It is separate from AdminCog, which handles per-guild server admin commands.
    """

    def __init__(self, bot: commands.Bot, config: dict, vrchat_api: VRChatAPI) -> None:
        self.bot = bot
        self.vrchat_api = vrchat_api

        # Bot-level admin user ID (receives OTP DMs)
        self.admin_id: str | None = config['discord'].get('admin_id')

        self.otp_requests: dict[str, dict] = {}  # request_id -> {'future': Future[Message], 'message_id': int}

        # Set up OTP callback for VRChat API
        self.vrchat_api.set_otp_callback(self._request_otp)

    async def _request_otp(
        self, otp_type: str, *, retry_message: str | None = None
    ) -> OtpResponse | None:
        """Request OTP from the configured admin user via DM."""
        if not self.admin_id:
            logger.error(Messages.Log.OTP_DM_USER_NOT_CONFIGURED)
            return None

        try:
            user = await self.bot.fetch_user(int(self.admin_id))
        except Exception:
            logger.error(Messages.Log.OTP_DM_USER_NOT_FOUND)
            return None

        request_id = str(uuid.uuid4())
        future: asyncio.Future[discord.Message] = asyncio.Future()

        prompt = Messages.Discord.OTP_REQUEST_DM.format(otp_type=otp_type)
        if retry_message:
            prompt = f"{retry_message}\n{prompt}"

        dm_channel = await user.create_dm()
        prompt_message = await dm_channel.send(prompt)

        self.otp_requests[request_id] = {'future': future, 'message_id': prompt_message.id}

        try:
            reply_msg = await asyncio.wait_for(future, timeout=300)  # 5 minute timeout
        except asyncio.TimeoutError:
            await prompt_message.edit(content=Messages.Discord.OTP_TIMEOUT_DM)
            return None
        finally:
            self.otp_requests.pop(request_id, None)

        async def _on_result(success: bool, error: str | None = None) -> None:
            emoji = "✅" if success else "❌"
            try:
                await reply_msg.add_reaction(emoji)
            except Exception as e:
                logger.warning(Messages.Log.OTP_REACTION_ERROR.format(e))
            if not success and error:
                try:
                    await reply_msg.reply(error)
                except Exception as e:
                    logger.warning(Messages.Log.OTP_REACTION_ERROR.format(e))

        return OtpResponse(code=reply_msg.content.strip(), on_result=_on_result)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Handle DM messages for OTP responses (reply-to only)."""
        if message.author.bot:
            return

        if not isinstance(message.channel, discord.DMChannel):
            return

        if not self.admin_id or str(message.author.id) != self.admin_id:
            return

        if not message.reference or not message.reference.message_id:
            return

        for request in list(self.otp_requests.values()):
            if not request['future'].done() and message.reference.message_id == request['message_id']:
                request['future'].set_result(message)
                return
