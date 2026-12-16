"""HEMIS sync — fon rejimi (scheduler) va bir martalik fon ishga tushirish.

Prod'da uvicorn 4 worker bilan ishlaydi: har worker o'z loop'ini ochadi, lekin
Redis lock (`SET NX EX`) tufayli bir vaqtda faqat bittasi sync qiladi.

    HEMIS_SYNC_INTERVAL_MINUTES=360  -> har 6 soatda:
        to'liq akademik tuzilma + talabalar (inkremental) + xodimlar

CLI (cron yoki qo'lda):
    python -m app.integrations.hemis.scheduler all
    python -m app.integrations.hemis.scheduler students --incremental
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import uuid

from redis.asyncio import Redis

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logging import get_logger
from app.integrations.hemis.data_sync import SUPPORTED_SYNC_TYPES, SyncResult, run_sync

logger = get_logger(__name__)

LOCK_KEY = "hemis:sync:lock"
# Lock TTL — eng uzun sync'dan katta (worker yiqilsa lock o'zi bo'shaydi)
LOCK_TTL_SECONDS = 2 * 60 * 60

_RELEASE_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


async def _acquire(redis: Redis, token: str) -> bool:
    return bool(await redis.set(LOCK_KEY, token, nx=True, ex=LOCK_TTL_SECONDS))


async def _release(redis: Redis, token: str) -> None:
    with contextlib.suppress(Exception):
        await redis.eval(_RELEASE_LUA, 1, LOCK_KEY, token)


async def is_running(redis: Redis) -> bool:
    return bool(await redis.exists(LOCK_KEY))


async def run_locked(redis: Redis, entity: str, *, incremental: bool = False) -> SyncResult | None:
    """Lock ostida sync (o'z DB sessiyasi bilan). Boshqa sync ketayotgan bo'lsa — None."""
    token = uuid.uuid4().hex
    if not await _acquire(redis, token):
        logger.info("hemis_sync.locked", entity=entity)
        return None
    try:
        async with SessionLocal() as db:
            try:
                result = await run_sync(db, entity, incremental=incremental)
                await db.commit()
                return result
            except Exception:
                await db.rollback()
                raise
    finally:
        await _release(redis, token)


_background_tasks: set[asyncio.Task] = set()


async def start_background(redis: Redis, entity: str, *, incremental: bool = False) -> bool:
    """Admin so'rovi uchun: sync'ni fon task sifatida boshlash.

    Qaytaradi: True — boshlandi; False — boshqa sync allaqachon ketmoqda.
    """
    if await is_running(redis):
        return False

    async def _job() -> None:
        try:
            await run_locked(redis, entity, incremental=incremental)
        except Exception as exc:  # noqa: BLE001
            logger.error("hemis_sync.background_failed", entity=entity, error=str(exc))

    task = asyncio.create_task(_job(), name=f"hemis-sync-{entity}")
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return True


async def scheduler_loop(redis: Redis) -> None:
    """Davriy sync. `HEMIS_SYNC_INTERVAL_MINUTES <= 0` bo'lsa umuman ishga tushmaydi."""
    interval = settings.HEMIS_SYNC_INTERVAL_MINUTES * 60
    if interval <= 0 or not settings.HEMIS_SYNC_ENABLED:
        return
    # Deploy paytida barcha worker bir vaqtda urmasligi uchun kichik kechikish
    await asyncio.sleep(60)
    while True:
        try:
            result = await run_locked(redis, "all", incremental=True)
            if result is not None:
                logger.info(
                    "hemis_sync.scheduled",
                    status=result["status"],
                    upserted=result["upserted"],
                    failed=result["failed"],
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.error("hemis_sync.scheduled_failed", error=str(exc))
        await asyncio.sleep(interval)


def start_scheduler(redis: Redis) -> asyncio.Task | None:
    if settings.HEMIS_SYNC_INTERVAL_MINUTES <= 0 or not settings.HEMIS_SYNC_ENABLED:
        return None
    return asyncio.create_task(scheduler_loop(redis), name="hemis-sync-scheduler")


async def _cli(argv: list[str]) -> int:
    from app.core.redis import redis_client
    from app.db import models as _models  # noqa: F401 — barcha mapper'lar (FK'lar uchun)

    entity = argv[0] if argv else "all"
    incremental = "--incremental" in argv
    if entity not in {*SUPPORTED_SYNC_TYPES, "all"}:
        print(f"Noma'lum tur: {entity}. Mavjud: {', '.join((*SUPPORTED_SYNC_TYPES, 'all'))}")
        return 2
    result = await run_locked(redis_client, entity, incremental=incremental)
    if result is None:
        print("Boshqa HEMIS sync ketmoqda — keyinroq urinib ko'ring.")
        return 1
    print(dict(result))
    return 0 if result["status"] in ("success", "skipped") else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_cli(sys.argv[1:])))
