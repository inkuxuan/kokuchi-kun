from __future__ import annotations

import logging
import uuid
import asyncio
import discord
from discord.ext import commands
from kokuchi.common.messages import Messages
from typing import TYPE_CHECKING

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

        self.otp_requests: dict[str, dict] = {}  # request_id -> {'future': Future, 'message_id': int}
        self._last_otp_reply: discord.Message | None = None

        # Set up OTP callbacks for VRChat API
        self.vrchat_api.set_otp_callback(self._request_otp)
        self.vrchat_api.set_otp_result_callback(self._on_otp_result)

    async def _on_otp_result(self, success: bool) -> None:
        """React to the admin's OTP reply message and notify via DM on failure."""
        if self._last_otp_reply is None:
            return
        reply_msg = self._last_otp_reply
        self._last_otp_reply = None
        if success:
            try:
                await reply_msg.add_reaction("✅")
            except Exception as e:
                logger.warning(Messages.Log.OTP_REACTION_ERROR.format(e))
        else:
            try:
                await reply_msg.add_reaction("❌")
            except Exception as e:
                logger.warning(Messages.Log.OTP_REACTION_ERROR.format(e))
            try:
                await reply_msg.reply(Messages.Discord.OTP_INVALID)
            except Exception as e:
                logger.warning(Messages.Log.OTP_REACTION_ERROR.format(e))

    async def _request_otp(self, otp_type: str) -> str | None:
        """Request OTP from the configured admin user via DM"""
        if not self.admin_id:
            logger.error(Messages.Log.OTP_DM_USER_NOT_CONFIGURED)
            return None

        try:
            user = await self.bot.fetch_user(int(self.admin_id))
        except Exception:
            logger.error(Messages.Log.OTP_DM_USER_NOT_FOUND)
            return None

        # Create a unique request ID
        request_id = str(uuid.uuid4())

        # Create a future to wait for the response
        future: asyncio.Future[str] = asyncio.Future()

        # Open DM channel and send request
        dm_channel = await user.create_dm()
        message = await dm_channel.send(Messages.Discord.OTP_REQUEST_DM.format(otp_type=otp_type))

        # Store request with the sent message ID for reply-to verification
        self.otp_requests[request_id] = {'future': future, 'message_id': message.id}

        try:
            # Wait for response with timeout
            otp = await asyncio.wait_for(future, timeout=300)  # 5 minute timeout
            return otp
        except asyncio.TimeoutError:
            await message.edit(content=Messages.Discord.OTP_TIMEOUT_DM)
            return None
        finally:
            # Clean up
            if request_id in self.otp_requests:
                del self.otp_requests[request_id]

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """Handle DM messages for OTP responses (reply-to only)"""
        if message.author.bot:
            return

        # Only handle DMs from the configured admin
        if not isinstance(message.channel, discord.DMChannel):
            return

        if not self.admin_id or str(message.author.id) != self.admin_id:
            return

        # Only accept reply-to messages that match a pending OTP request
        if not message.reference or not message.reference.message_id:
            return

        for request_id, request in list(self.otp_requests.items()):
            if not request['future'].done() and message.reference.message_id == request['message_id']:
                self._last_otp_reply = message
                request['future'].set_result(message.content.strip())
                return
