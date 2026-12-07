"""One-time per-chat release announcements and restart status messages."""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Iterable

from release_info import UPDATE_COMPLETE_MESSAGE, UPDATE_IN_PROGRESS_MESSAGE

logger = logging.getLogger("foxy.update_notifications")
Sender = Callable[[str], Awaitable[object]]


def _delivery_chat_id(platform: str, chat_id: str | int) -> str:
    value = str(chat_id).strip()
    if platform in {"telegram", "rubika"} and not value.startswith(f"{platform}:"):
        return f"{platform}:{value}"
    return value


def _safe_delivery_error_code(exc: BaseException) -> str:
    """Translate provider exceptions into short, non-sensitive diagnostic codes."""
    detail = str(exc).casefold()
    if "private" in detail and ("permission" in detail or "access" in detail):
        return "SOUROUSH_CHAT_ACCESS_DENIED"
    if "timeout" in detail or isinstance(exc, asyncio.TimeoutError):
        return "TimeoutError"
    raw = str(exc)
    if re.fullmatch(r"[A-Z0-9_ -]{1,100}", raw or ""):
        return raw
    return type(exc).__name__


async def _record_delivery_error(platform: str, exc: BaseException) -> None:
    """Store a safe per-platform error code without chat IDs or message content."""
    detail = _safe_delivery_error_code(exc)
    try:
        from storage import record_platform_event
        await asyncio.to_thread(
            record_platform_event,
            platform,
            "error",
            status="error",
            error_code=detail,
        )
    except Exception as telemetry_exc:
        logger.debug(
            "Platform delivery error telemetry unavailable: platform=%s error_type=%s",
            platform, type(telemetry_exc).__name__,
        )


async def send_release_notice_once(
    platform: str,
    chat_id: str | int,
    sender: Sender,
    *,
    timeout: float = 12.0,
) -> bool:
    """Send the installed-release message once per platform/chat/release."""
    from release_info import current_release_id
    from storage import claim_release_notice, unclaim_release_notice

    delivery_id = _delivery_chat_id(platform, chat_id)
    release_id = current_release_id()
    try:
        if not claim_release_notice(platform, delivery_id, release_id):
            return False
    except Exception as exc:
        await _record_delivery_error(platform, exc)
        logger.warning(
            "Release notice reservation failed: platform=%s error_type=%s",
            platform, type(exc).__name__,
        )
        return False

    try:
        await asyncio.wait_for(sender(UPDATE_COMPLETE_MESSAGE), timeout=timeout)
        return True
    except Exception as exc:
        try:
            unclaim_release_notice(platform, delivery_id, release_id)
        except Exception as cleanup_exc:
            logger.warning(
                "Release notice retry marker cleanup failed: platform=%s error_type=%s",
                platform, type(cleanup_exc).__name__,
            )
        safe_detail = _safe_delivery_error_code(exc)
        await _record_delivery_error(platform, exc)
        logger.warning(
            "Release notice delivery failed: platform=%s reason=%s",
            platform, safe_detail,
        )
        return False
    except asyncio.CancelledError:
        try:
            unclaim_release_notice(platform, delivery_id, release_id)
        except Exception:
            pass
        raise


async def send_update_in_progress(
    platform: str,
    chat_id: str | int,
    sender: Sender,
    *,
    timeout: float = 4.0,
) -> bool:
    """Best-effort notice immediately before the current process stops."""
    try:
        await asyncio.wait_for(sender(UPDATE_IN_PROGRESS_MESSAGE), timeout=timeout)
        return True
    except Exception as exc:
        logger.info(
            "Update-in-progress notice unavailable: platform=%s error_type=%s",
            platform, type(exc).__name__,
        )
        return False


async def notify_release_targets(
    platform: str,
    chat_ids: Iterable[str | int],
    send_message: Callable[[str, str], Awaitable[object]],
    *,
    max_concurrency: int = 1,
) -> tuple[int, int]:
    """Notify known groups/admin chats after a deployment, without duplicates."""
    semaphore = asyncio.Semaphore(max(1, max_concurrency))
    unique_ids = list(dict.fromkeys(str(item).strip() for item in chat_ids if str(item).strip()))

    async def deliver(chat_id: str) -> bool:
        async with semaphore:
            return await send_release_notice_once(
                platform,
                chat_id,
                lambda text: send_message(chat_id, text),
            )

    results = await asyncio.gather(*(deliver(chat_id) for chat_id in unique_ids))
    return sum(results), len(results) - sum(results)


async def notify_update_in_progress_targets(
    platform: str,
    chat_ids: Iterable[str | int],
    send_message: Callable[[str, str], Awaitable[object]],
    *,
    max_concurrency: int = 10,
) -> tuple[int, int]:
    """Tell active chats the service is about to restart or be redeployed."""
    semaphore = asyncio.Semaphore(max(1, max_concurrency))
    unique_ids = list(dict.fromkeys(str(item).strip() for item in chat_ids if str(item).strip()))

    async def deliver(chat_id: str) -> bool:
        async with semaphore:
            return await send_update_in_progress(
                platform,
                chat_id,
                lambda text: send_message(chat_id, text),
            )

    results = await asyncio.gather(*(deliver(chat_id) for chat_id in unique_ids))
    return sum(results), len(results) - sum(results)


async def send_manual_broadcast(
    message: str,
    groups_by_platform: dict[str, Iterable[str | int]],
    senders_by_platform: dict[str, Callable[[str, str], Awaitable[object]]],
    *,
    max_concurrency: int = 4,
    timeout: float = 15.0,
) -> dict[str, dict[str, int | bool]]:
    """Send an owner-authored message only to the supplied group chat IDs."""
    text = str(message or "").strip()
    if not text:
        raise ValueError("Broadcast message cannot be empty")

    semaphore = asyncio.Semaphore(max(1, int(max_concurrency)))
    report: dict[str, dict[str, int | bool]] = {}

    async def deliver(platform: str, chat_id: str, sender: Sender) -> bool:
        async with semaphore:
            try:
                await asyncio.wait_for(sender(chat_id, text), timeout=timeout)
                return True
            except Exception as exc:
                logger.warning(
                    "Manual group broadcast failed: platform=%s error_type=%s",
                    platform, type(exc).__name__,
                )
                return False

    for platform, raw_chat_ids in groups_by_platform.items():
        chat_ids = list(dict.fromkeys(
            str(item).strip() for item in raw_chat_ids if str(item).strip()
        ))
        sender = senders_by_platform.get(platform)
        if sender is None:
            report[platform] = {
                "targets": len(chat_ids),
                "sent": 0,
                "failed": 0,
                "unavailable": bool(chat_ids),
            }
            continue

        results = await asyncio.gather(
            *(deliver(platform, chat_id, sender) for chat_id in chat_ids)
        )
        sent = sum(results)
        report[platform] = {
            "targets": len(chat_ids),
            "sent": sent,
            "failed": len(results) - sent,
            "unavailable": False,
        }

    return report
