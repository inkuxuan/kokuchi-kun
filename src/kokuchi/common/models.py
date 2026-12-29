from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, asdict
from typing import Any


@dataclass
class OtpResponse:
    code: str
    on_result: Callable[[bool, str | None], Awaitable[None]] | None = None


@dataclass
class AuthResult:
    success: bool
    error: str | None = None
    user_id: str | None = None
    username: str | None = None
    display_name: str | None = None
    method: str | None = None
    reauthenticated: bool = False


@dataclass
class ApiResult:
    success: bool
    error: str | None = None
    data: dict[str, Any] | None = None


@dataclass
class AIProcessingResult:
    success: bool
    error: str | None = None
    timestamp: int | None = None
    announcement_timestamp: int | None = None
    event_start_timestamp: int | None = None
    event_end_timestamp: int | None = None
    formatted_date_time: str | None = None
    title: str | None = None
    event_title: str | None = None
    content: str | None = None


@dataclass
class JobData:
    id: str
    message_id: str
    timestamp: float
    title: str
    content: str
    guild_id: str
    status: str = "pending"
    group_id: str | None = None
    channel_id: str | None = None
    event_start_timestamp: float | None = None
    event_end_timestamp: float | None = None
    event_title: str | None = None
    formatted_date_time: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "JobData":
        return cls(
            id=d["id"],
            message_id=d["message_id"],
            timestamp=d["timestamp"],
            title=d["title"],
            content=d["content"],
            guild_id=d["guild_id"],
            status=d.get("status", "pending"),
            group_id=d.get("group_id"),
            channel_id=d.get("channel_id"),
            event_start_timestamp=d.get("event_start_timestamp"),
            event_end_timestamp=d.get("event_end_timestamp"),
            event_title=d.get("event_title"),
            formatted_date_time=d.get("formatted_date_time"),
        )
