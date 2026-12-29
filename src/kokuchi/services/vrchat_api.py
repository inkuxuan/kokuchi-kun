from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from datetime import datetime
from typing import Any, TYPE_CHECKING

import pytz
import vrchatapi
from urllib3.exceptions import ProtocolError
from vrchatapi.api.authentication_api import AuthenticationApi
from vrchatapi.api.groups_api import GroupsApi
from vrchatapi.exceptions import UnauthorizedException, ApiException
from vrchatapi.models.create_calendar_event_request import CreateCalendarEventRequest
from vrchatapi.models.two_factor_auth_code import TwoFactorAuthCode
from vrchatapi.models.two_factor_email_code import TwoFactorEmailCode
from kokuchi.common.messages import Messages
from kokuchi.common.models import AuthResult, ApiResult, OtpResponse

if TYPE_CHECKING:
    from kokuchi.state.persistence import Persistence

logger = logging.getLogger(__name__)

class VRChatAPI:
    def __init__(self, config: dict, persistence: Persistence) -> None:
        """Initialize with configuration but don't connect yet"""
        self.username: str = config['username']
        self.password: str = config['password']
        self.authenticated: bool = False
        self.api_client: vrchatapi.ApiClient | None = None
        self.current_user: Any = None
        self.persistence = persistence
        self.failed_posts: list[dict[str, str]] = []  # Store failed posts for retry
        self.otp_callback: Callable[..., Any] | None = None  # Callback function to request OTP

    def set_otp_callback(self, callback: Callable[..., Any]) -> None:
        """Set the callback function to request OTP"""
        self.otp_callback = callback

    def _matches_configured_account(self) -> bool:
        """Check whether self.current_user matches the configured username or email."""
        if not self.current_user:
            return False
        current_username = getattr(self.current_user, 'username', None)
        if isinstance(current_username, str) and current_username.lower() == self.username.lower():
            return True
        if '@' in self.username:
            obfuscated = getattr(self.current_user, 'obfuscated_email', None)
            if isinstance(obfuscated, str) and obfuscated:
                pattern = re.escape(obfuscated)
                pattern = re.sub(r'(\\\*)+', '.*', pattern)
                if re.fullmatch(pattern, self.username, flags=re.IGNORECASE):
                    return True
        return False

    async def initialize(self) -> AuthResult:
        """Initialize and authenticate with VRChat"""
        # Try to authenticate with saved cookies first
        if await self._try_cookie_auth():
            # Verify the cached session belongs to the configured account
            if not self._matches_configured_account():
                logger.warning(Messages.Log.USERNAME_MISMATCH.format(
                    self.current_user.username, self.username))
                await self._invalidate_cookies()
            else:
                return AuthResult(
                    success=True,
                    user_id=self.current_user.id,
                    username=self.current_user.username,
                    display_name=self.current_user.display_name,
                    method="cookie",
                )

        # Fall back to username/password auth with OTP
        return await self._authenticate_with_credentials()

    async def _try_cookie_auth(self) -> bool:
        """Try to authenticate using saved cookies from Firestore"""
        logger.info(Messages.Log.COOKIE_AUTH_ATTEMPT)

        try:
            cookie_data = await self.persistence.load_shared('vrchat_session', {})

            if not cookie_data:
                logger.warning(Messages.Log.NO_SESSION_FILE)
                return False

            auth_cookie = cookie_data.get('authCookie')
            two_factor_cookie = cookie_data.get('twoFactorAuthCookie')

            if not auth_cookie:
                logger.warning(Messages.Log.NO_AUTH_COOKIE)
                return False

            # Create a basic configuration
            configuration = vrchatapi.Configuration()

            # Create a new API client
            self.api_client = vrchatapi.ApiClient(configuration)
            self.api_client.user_agent = Messages.Const.VRC_USER_AGENT

            # Create and set cookies directly in the cookie jar
            from http.cookiejar import Cookie

            def make_cookie(name: str, value: str) -> Cookie:
                return Cookie(
                    0,                  # version
                    name,               # name
                    value,              # value
                    None,               # port
                    False,              # port_specified
                    "api.vrchat.cloud", # domain (important!)
                    True,               # domain_specified
                    False,              # domain_initial_dot
                    "/",                # path (important!)
                    False,              # path_specified
                    False,              # secure
                    173106866300,       # expires (doesn't matter much)
                    False,              # discard
                    None,               # comment
                    None,               # comment_url
                    {}                  # rest
                )

            # Set the auth cookie
            self.api_client.rest_client.cookie_jar.set_cookie(
                make_cookie("auth", auth_cookie)
            )

            # Set the 2FA cookie if available
            if two_factor_cookie:
                self.api_client.rest_client.cookie_jar.set_cookie(
                    make_cookie("twoFactorAuth", two_factor_cookie)
                )

            # Try to get current user to validate cookie
            auth_api = AuthenticationApi(self.api_client)

            try:
                self.current_user = auth_api.get_current_user()
                self.authenticated = True

                logger.info(Messages.Log.COOKIE_AUTH_SUCCESS.format(self.current_user.display_name))
                return True
            except UnauthorizedException as e:
                logger.warning(Messages.Log.COOKIE_AUTH_FAIL_UNAUTH.format(e.reason))
                return False
            except ApiException as e:
                logger.warning(Messages.Log.COOKIE_AUTH_FAIL_API.format(str(e)))
                return False

        except Exception as e:
            logger.warning(Messages.Log.COOKIE_AUTH_FAIL.format(str(e)))
            # Clean up if cookie auth failed
            if self.api_client:
                self.api_client.close()
                self.api_client = None
            self.authenticated = False
            self.current_user = None
            return False

    async def _save_cookies(self) -> bool:
        """Save authentication cookies to Firestore"""
        if not self.api_client or not self.authenticated:
            return False

        try:
            cookies: dict[str, str] = {}

            # Extract cookies properly from the cookie jar
            # This matches how the official example accesses cookies
            if hasattr(self.api_client.rest_client, 'cookie_jar') and hasattr(self.api_client.rest_client.cookie_jar, '_cookies'):
                cookie_jar = self.api_client.rest_client.cookie_jar._cookies

                # Check if the VRChat domain exists
                if "api.vrchat.cloud" in cookie_jar and "/" in cookie_jar["api.vrchat.cloud"]:
                    domain_cookies = cookie_jar["api.vrchat.cloud"]["/"]

                    if "auth" in domain_cookies:
                        cookies['authCookie'] = domain_cookies["auth"].value

                    if "twoFactorAuth" in domain_cookies:
                        cookies['twoFactorAuthCookie'] = domain_cookies["twoFactorAuth"].value

            # Verify we have the auth cookie before saving
            if 'authCookie' not in cookies:
                logger.warning(Messages.Log.NO_AUTH_COOKIE_SAVE)
                return False

            # Save to Firestore
            await self.persistence.save_shared('vrchat_session', cookies)

            logger.info(Messages.Log.COOKIES_SAVED.format('Firestore'))
            return True

        except Exception as e:
            logger.error(Messages.Log.COOKIE_SAVE_FAIL.format(str(e)))
            return False

    async def _invalidate_cookies(self) -> None:
        """Invalidate cached session cookies in Firestore and reset auth state"""
        await self.persistence.save_shared('vrchat_session', {})
        if self.api_client:
            self.api_client.close()
            self.api_client = None
        self.authenticated = False
        self.current_user = None
        logger.info(Messages.Log.COOKIES_INVALIDATED)

    async def _authenticate_with_credentials(self) -> AuthResult:
        """Authenticate with username and password"""
        # Create configuration with credentials
        configuration = vrchatapi.Configuration(
            username=self.username,
            password=self.password,
        )

        # Create a new API client
        self.api_client = vrchatapi.ApiClient(configuration)

        # Set User-Agent as required by VRChat
        self.api_client.user_agent = Messages.Const.VRC_USER_AGENT

        # Try to authenticate
        result = await self._authenticate()

        # Save cookies if authentication was successful
        if result.success and self.authenticated:
            await self._save_cookies()

        return result

    async def _authenticate(self) -> AuthResult:
        """Internal method to authenticate with VRChat - interactive for 2FA"""
        if not self.api_client:
            return AuthResult(success=False, error=Messages.Error.API_CLIENT_NOT_INIT)

        try:
            auth_api = AuthenticationApi(self.api_client)

            try:
                self.current_user = auth_api.get_current_user()
                self.authenticated = True
                logger.info(Messages.Log.AUTH_SUCCESS.format(self.current_user.display_name))
                await self._save_cookies()
                return AuthResult(
                    success=True,
                    user_id=self.current_user.id,
                    username=self.current_user.username,
                    display_name=self.current_user.display_name,
                    method="password",
                )

            except UnauthorizedException as e:
                if e.status != 200:
                    logger.error(Messages.Log.AUTH_ERROR.format(e.reason))
                    return AuthResult(success=False, error=Messages.Error.AUTH_FAIL.format(e.reason))

                return await self._handle_2fa(auth_api, e)

            except ApiException as e:
                logger.error(Messages.Log.AUTH_API_ERROR.format(str(e)))
                return AuthResult(success=False, error=Messages.Error.API_ERROR.format(str(e)))

        except Exception as e:
            logger.error(Messages.Log.AUTH_UNEXPECTED_ERROR.format(str(e)))
            return AuthResult(success=False, error=Messages.Error.UNEXPECTED_ERROR.format(str(e)))

    async def _handle_2fa(self, auth_api: AuthenticationApi, exc: UnauthorizedException) -> AuthResult:
        """Handle 2FA challenge during authentication."""
        otp_type, verify_method = self._detect_2fa_type(auth_api, exc)

        if otp_type:
            result = await self._run_otp_loop(otp_type, verify_method)
            if not result.success:
                return result

        return self._verify_after_2fa(auth_api)

    def _detect_2fa_type(
        self, auth_api: AuthenticationApi, exc: UnauthorizedException
    ) -> tuple[str | None, Callable | None]:
        """Detect 2FA type from the UnauthorizedException and return (otp_type, verify_method)."""
        if "Email 2 Factor Authentication" in exc.reason:
            return "Email 2FA", auth_api.verify2_fa_email_code
        elif "2 Factor Authentication" in exc.reason:
            return "TOTP 2FA", auth_api.verify2_fa
        return None, None

    async def _run_otp_loop(self, otp_type: str, verify_method: Callable) -> AuthResult:
        """Request and verify OTP in a retry loop."""
        if not self.otp_callback:
            return AuthResult(success=False, error=Messages.Error.OTP_CALLBACK_NOT_SET)

        retry_message: str | None = None
        while True:
            otp_response: OtpResponse | None = await self.otp_callback(
                otp_type, retry_message=retry_message
            )
            if not otp_response or not otp_response.code:
                return AuthResult(success=False, error=Messages.Error.NO_OTP_PROVIDED)

            try:
                if otp_type == "Email 2FA":
                    verify_method(two_factor_email_code=TwoFactorEmailCode(code=otp_response.code))
                else:
                    verify_method(two_factor_auth_code=TwoFactorAuthCode(code=otp_response.code))

                logger.info(Messages.Log.TOTP_2FA_SUCCESS if otp_type == "TOTP 2FA" else Messages.Log.EMAIL_2FA_SUCCESS)
                if otp_response.on_result:
                    await otp_response.on_result(True, None)
                return AuthResult(success=True)
            except ApiException as e:
                if e.status == 400:
                    logger.warning(Messages.Log.TOTP_INVALID)
                    if otp_response.on_result:
                        await otp_response.on_result(False, None)
                    retry_message = Messages.Discord.OTP_INVALID
                    continue
                log_msg = Messages.Log.TOTP_2FA_FAIL if otp_type == "TOTP 2FA" else Messages.Log.EMAIL_2FA_FAIL
                err_msg = Messages.Error.TOTP_2FA_FAIL if otp_type == "TOTP 2FA" else Messages.Error.EMAIL_2FA_FAIL
                formatted_err = err_msg.format(str(e))
                logger.error(log_msg.format(str(e)))
                if otp_response.on_result:
                    await otp_response.on_result(False, formatted_err)
                return AuthResult(success=False, error=formatted_err)
            except Exception as e:
                log_msg = Messages.Log.TOTP_2FA_FAIL if otp_type == "TOTP 2FA" else Messages.Log.EMAIL_2FA_FAIL
                err_msg = Messages.Error.TOTP_2FA_FAIL if otp_type == "TOTP 2FA" else Messages.Error.EMAIL_2FA_FAIL
                formatted_err = err_msg.format(str(e))
                logger.error(log_msg.format(str(e)))
                if otp_response.on_result:
                    await otp_response.on_result(False, formatted_err)
                return AuthResult(success=False, error=formatted_err)

    def _verify_after_2fa(self, auth_api: AuthenticationApi) -> AuthResult:
        """After completing 2FA, verify the user is authenticated."""
        try:
            self.current_user = auth_api.get_current_user()
            self.authenticated = True
            logger.info(Messages.Log.AUTH_2FA_SUCCESS.format(self.current_user.display_name))
            return AuthResult(
                success=True,
                user_id=self.current_user.id,
                username=self.current_user.username,
                display_name=self.current_user.display_name,
            )
        except ApiException as e:
            logger.error(Messages.Log.ERROR_AFTER_2FA.format(str(e)))
            return AuthResult(success=False, error=Messages.Error.AUTH_FAIL_AFTER_2FA.format(str(e)))

    async def authenticate(self) -> AuthResult:
        """Public method to authenticate or re-authenticate"""
        return await self._authenticate()

    async def check_auth_status(self) -> AuthResult:
        """Check if the current session is valid"""
        if not self.api_client:
            return AuthResult(success=False, error=Messages.Error.API_CLIENT_NOT_INIT)

        try:
            logger.info(Messages.Log.HEARTBEAT_CHECK)
            auth_api = AuthenticationApi(self.api_client)
            self.current_user = auth_api.get_current_user()
            self.authenticated = True

            # Verify the session belongs to the configured account
            if not self._matches_configured_account():
                logger.warning(Messages.Log.USERNAME_MISMATCH.format(
                    self.current_user.username, self.username))
                await self._invalidate_cookies()
                logger.info(Messages.Log.REAUTH_TRIGGERED.format("Username mismatch"))
                result = await self._authenticate_with_credentials()
                if result.success:
                    return AuthResult(
                        success=True,
                        username=result.username,
                        reauthenticated=True,
                    )
                return result

            logger.info(Messages.Log.HEARTBEAT_SUCCESS)
            return AuthResult(success=True, username=self.current_user.username)
        except UnauthorizedException:
            logger.warning(Messages.Log.HEARTBEAT_FAIL.format("Unauthorized"))
            # Trigger re-auth
            logger.info(Messages.Log.REAUTH_TRIGGERED.format("Heartbeat"))
            result = await self._authenticate()
            if result.success:
                logger.info(Messages.Log.HEARTBEAT_REAUTH_SUCCESS)
                return AuthResult(success=True, username=result.username, reauthenticated=True)
            else:
                logger.error(Messages.Log.HEARTBEAT_REAUTH_FAIL.format(result.error))
                return result
        except Exception as e:
            logger.error(Messages.Log.HEARTBEAT_FAIL.format(e))
            return AuthResult(success=False, error=str(e))

    async def _with_auth_retry(
        self, operation_name: str, fn: Callable[[], ApiResult], *, retry_connection: bool = False
    ) -> ApiResult:
        """Execute fn with re-auth and optional one-time connection retry."""
        if not self.authenticated or not self.api_client:
            return ApiResult(success=False, error=Messages.Error.NOT_AUTHENTICATED)

        connection_retried = False

        async def run() -> ApiResult:
            nonlocal connection_retried
            try:
                return fn()
            except (ConnectionError, ProtocolError) as e:
                if not retry_connection or connection_retried:
                    raise
                connection_retried = True
                logger.warning("Connection error in %s; retrying in 3 seconds: %s", operation_name, e)
                await asyncio.sleep(3)
                return fn()

        try:
            return await run()
        except UnauthorizedException as e:
            logger.warning(f"Auth error in {operation_name}: {e}")
            logger.info(Messages.Log.REAUTH_TRIGGERED.format(operation_name))
            auth_result = await self._authenticate()
            if auth_result.success:
                try:
                    return await run()
                except Exception as retry_e:
                    logger.error(f"Error in {operation_name} after reauth: {retry_e}")
                    return ApiResult(success=False, error=str(retry_e))
            else:
                return ApiResult(success=False, error=Messages.Error.AUTH_FAIL_RETRY)
        except Exception as e:
            logger.error(f"Error in {operation_name}: {e}")
            return ApiResult(success=False, error=str(e))

    async def get_group(self, group_id: str) -> ApiResult:
        """Get group info by ID"""
        def _do_get() -> ApiResult:
            groups_api = GroupsApi(self.api_client)
            group = groups_api.get_group(group_id=group_id)
            return ApiResult(success=True, data={"group": group, "name": group.name})

        return await self._with_auth_retry("Get Group", _do_get)

    async def post_announcement(self, group_id: str | None, title: str, content: str) -> ApiResult:
        """Post in the group with notification"""
        def _do_post() -> ApiResult:
            groups_api = GroupsApi(self.api_client)
            logger.info(Messages.Log.POST_GROUP.format(group_id))
            group_post = groups_api.add_group_post(
                group_id=group_id,
                create_group_post_request={
                    "title": title,
                    "text": content,
                    "sendNotification": True
                }
            )
            return ApiResult(success=True, data={"group_post": group_post})

        result = await self._with_auth_retry("Post Announcement", _do_post, retry_connection=True)

        # Queue for retry if auth failed
        if not result.success and result.error == Messages.Error.AUTH_FAIL_RETRY:
            self.failed_posts.append({"group_id": group_id, "title": title, "content": content})

        return result

    async def create_group_calendar_event(
        self,
        group_id: str,
        title: str,
        content: str,
        start_at: float | datetime,
        end_at: float | datetime,
    ) -> ApiResult:
        """Create a group calendar event"""
        from vrchatapi.api.calendar_api import CalendarApi
        from vrchatapi.models.calendar_event_access import CalendarEventAccess
        from vrchatapi.models.calendar_event_category import CalendarEventCategory

        # Ensure start_at and end_at are datetime objects
        if isinstance(start_at, (int, float)):
            start_at = datetime.fromtimestamp(start_at, tz=pytz.utc)
        if isinstance(end_at, (int, float)):
            end_at = datetime.fromtimestamp(end_at, tz=pytz.utc)

        start_at_str = start_at.strftime('%Y-%m-%dT%H:%M:%SZ')
        end_at_str = end_at.strftime('%Y-%m-%dT%H:%M:%SZ')

        logger.info(f"Creating calendar event: {title} ({start_at_str} - {end_at_str})")

        request = CreateCalendarEventRequest(
            access_type=CalendarEventAccess.PUBLIC,
            category=CalendarEventCategory.OTHER,
            title=title,
            description=content,
            starts_at=start_at_str,
            ends_at=end_at_str,
            featured=False,
            image_id=None,
            is_draft=False,
            send_creation_notification=False,
        )

        def _do_create() -> ApiResult:
            calendar_api = CalendarApi(self.api_client)
            event = calendar_api.create_group_calendar_event(
                group_id=group_id,
                create_calendar_event_request=request
            )
            return ApiResult(success=True, data={"event": event, "event_id": event.id})

        return await self._with_auth_retry("Create Calendar Event", _do_create, retry_connection=True)

    async def delete_group_calendar_event(self, group_id: str, calendar_event_id: str) -> ApiResult:
        """Delete a group calendar event"""
        from vrchatapi.api.calendar_api import CalendarApi

        logger.info(f"Deleting calendar event: {calendar_event_id}")

        def _do_delete() -> ApiResult:
            calendar_api = CalendarApi(self.api_client)
            calendar_api.delete_group_calendar_event(
                group_id=group_id,
                calendar_id=calendar_event_id
            )
            return ApiResult(success=True)

        return await self._with_auth_retry("Delete Calendar Event", _do_delete)

    async def retry_failed_posts(self) -> list[ApiResult]:
        """Retry all failed posts"""
        if not self.failed_posts:
            return []

        results: list[ApiResult] = []
        for post in self.failed_posts:
            result = await self.post_announcement(post["group_id"], post["title"], post["content"])
            results.append(result)

        # Clear failed posts after retry
        self.failed_posts = []
        return results

    async def delete_post(self, group_id: str, notification_id: str) -> ApiResult:
        """Delete a post"""
        if not self.authenticated or not self.api_client:
            return ApiResult(success=False, error=Messages.Error.NOT_AUTHENTICATED)

        try:
            groups_api = GroupsApi(self.api_client)

            groups_api.delete_group_post(
                group_id=group_id,
                notification_id=notification_id
            )

            return ApiResult(success=True, data={"message": "Post deleted successfully"})
        except UnauthorizedException as e:
            logger.error(Messages.Log.DELETE_POST_ERROR.format(e))
            return ApiResult(success=False, error=str(e))
        except Exception as e:
            logger.error(Messages.Log.DELETE_POST_ERROR.format(e))
            return ApiResult(success=False, error=str(e))

    def close(self) -> None:
        """Close the API client"""
        if self.api_client:
            self.api_client.close()
            self.api_client = None
            self.authenticated = False
            self.current_user = None
