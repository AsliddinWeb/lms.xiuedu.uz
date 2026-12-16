"""HEMIS data sync — HEMIS Backend API (`/v1/data/*`) -> LMS DB.

Sync turlari (bog'liqlik tartibida):
    classifiers  — /v1/data/classifier-list   -> hemis_classifiers
    departments  — /v1/data/department-list   -> faculties (11) + departments (12)
    specialties  — /v1/data/specialty-list    -> specialties
    groups       — /v1/data/group-list        -> academic_groups
    curricula    — /v1/data/curriculum-list   -> curricula
    semesters    — /v1/data/semester-list     -> academic_semesters
    subjects     — /v1/data/subject-meta-list -> subjects
    students     — /v1/data/student-list      -> users+profiles (+ 'student' roli)
    employees    — /v1/data/employee-list     -> users+profiles (o'qituvchilarga 'teacher')

Har sync:
  1. `hemis_sync_log` yozuvi (status='pending')
  2. Barcha sahifalar o'qiladi (HEMIS limit 200)
  3. Har element alohida SAVEPOINT ichida upsert qilinadi — bitta buzuq yozuv
     butun sync'ni to'xtatmaydi
  4. Natija: success / partial / failed / skipped

`HEMIS_SYNC_ENABLED=False` bo'lsa log 'skipped' bilan yoziladi.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, TypedDict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.logging import get_logger
from app.integrations.hemis import academic_upsert as au
from app.integrations.hemis.client import HemisClient, HemisError
from app.integrations.hemis.models import HemisSyncLog
from app.modules.rbac.models import Role, UserRole
from app.modules.users.hemis_sync import upsert_employee, upsert_student
from app.modules.users.models import User

logger = get_logger(__name__)


class SyncResult(TypedDict):
    log_id: int
    sync_type: str
    status: str  # 'success' | 'partial' | 'failed' | 'skipped'
    upserted: int
    failed: int
    total: int
    last_error: str | None


# entity -> hemis_sync_log.sync_type
_LOG_TYPES: dict[str, str] = {
    "classifiers": "classifier_list",
    "departments": "department_list",
    "specialties": "specialty_list",
    "groups": "group_list",
    "curricula": "curriculum_list",
    "semesters": "semester_list",
    "subjects": "subject_list",
    "students": "student_list",
    "employees": "employee_list",
}

# `all` uchun tartib — FK bog'liqliklari bo'yicha
SYNC_ORDER: tuple[str, ...] = tuple(_LOG_TYPES)
SUPPORTED_SYNC_TYPES: tuple[str, ...] = SYNC_ORDER

# Bitta yozuv upsert funksiyasi: (db, item) -> True (yozildi) / False (o'tkazildi)
ItemHandler = Callable[[AsyncSession, dict[str, Any]], Awaitable[bool]]
PageFetcher = Callable[[HemisClient, int, int], Awaitable[dict[str, Any]]]


# ============================================================================
# Log helpers
# ============================================================================


async def _create_log(
    db: AsyncSession, sync_type: str, payload: dict | None = None
) -> HemisSyncLog:
    log = HemisSyncLog(
        sync_type=sync_type,
        target_id=None,
        status="pending",
        attempts=0,
        payload=payload,
    )
    db.add(log)
    await db.flush()
    return log


async def _finalize_log(
    log: HemisSyncLog,
    *,
    status: str,
    upserted: int,
    failed: int,
    total: int,
    last_error: str | None = None,
    skipped: int = 0,
) -> None:
    log.status = status
    log.attempts = (log.attempts or 0) + 1
    log.response = {
        "upserted": upserted,
        "failed": failed,
        "skipped": skipped,
        "total": total,
    }
    log.last_error = (last_error or None) and last_error[:2000]
    log.completed_at = datetime.now(UTC)


def _build_result(
    log: HemisSyncLog,
    *,
    upserted: int = 0,
    failed: int = 0,
    total: int = 0,
    last_error: str | None = None,
) -> SyncResult:
    return {
        "log_id": log.id,
        "sync_type": log.sync_type,
        "status": log.status,
        "upserted": upserted,
        "failed": failed,
        "total": total,
        "last_error": last_error,
    }


# ============================================================================
# Generic paginated runner
# ============================================================================


async def _run_paged(
    db: AsyncSession,
    entity: str,
    fetch: PageFetcher,
    handle: ItemHandler,
    *,
    payload: dict | None = None,
    max_pages: int = 500,
) -> SyncResult:
    log = await _create_log(db, _LOG_TYPES[entity], payload)

    if not settings.HEMIS_SYNC_ENABLED:
        await _finalize_log(
            log, status="skipped", upserted=0, failed=0, total=0,
            last_error="HEMIS_SYNC_ENABLED=False",
        )
        await db.flush()
        return _build_result(log, last_error="sync disabled")

    upserted = failed = skipped = total = 0
    last_error: str | None = None
    page_size = max(1, min(settings.HEMIS_SYNC_PAGE_SIZE, 200))

    try:
        async with HemisClient() as client:
            for page in range(1, max_pages + 1):
                resp = await fetch(client, page, page_size)
                items: list[dict[str, Any]] = resp.get("items") or []
                if not items:
                    break
                total += len(items)
                for item in items:
                    if not isinstance(item, dict):
                        skipped += 1
                        continue
                    try:
                        async with db.begin_nested():
                            ok = await handle(db, item)
                        if ok:
                            upserted += 1
                        else:
                            skipped += 1
                    except Exception as exc:  # noqa: BLE001 — har yozuv mustaqil
                        failed += 1
                        last_error = f"item id={item.get('id')}: {exc}"
                        logger.warning(
                            "hemis_sync.item_failed",
                            entity=entity,
                            item_id=item.get("id"),
                            error=str(exc)[:300],
                        )
                pagination = resp.get("pagination") or {}
                page_count = au.to_int(pagination.get("pageCount"))
                if page_count is None or page >= page_count:
                    break
        if failed and not upserted:
            status = "failed"
        elif failed:
            status = "partial"
        else:
            status = "success"
        await _finalize_log(
            log, status=status, upserted=upserted, failed=failed, total=total,
            last_error=last_error, skipped=skipped,
        )
    except HemisError as exc:
        last_error = f"HEMIS error: {exc}"
        await _finalize_log(
            log, status="failed", upserted=upserted, failed=failed, total=total,
            last_error=last_error, skipped=skipped,
        )
        logger.error("hemis_sync.fatal", entity=entity, error=str(exc))

    await db.flush()
    logger.info(
        "hemis_sync.done",
        entity=entity,
        status=log.status,
        upserted=upserted,
        failed=failed,
        skipped=skipped,
        total=total,
    )
    return _build_result(
        log, upserted=upserted, failed=failed, total=total, last_error=last_error
    )


# ============================================================================
# Roles
# ============================================================================


async def _role_id(db: AsyncSession, code: str, cache: dict[str, int | None]) -> int | None:
    if code not in cache:
        cache[code] = (
            await db.execute(select(Role.id).where(Role.code == code))
        ).scalar_one_or_none()
    return cache[code]


async def _ensure_global_role(
    db: AsyncSession, user: User, code: str, cache: dict[str, int | None]
) -> None:
    role_id = await _role_id(db, code, cache)
    if role_id is None:
        return
    exists = (
        await db.execute(
            select(UserRole.id).where(
                UserRole.user_id == user.id,
                UserRole.role_id == role_id,
                UserRole.scope_type == "global",
            )
        )
    ).scalar_one_or_none()
    if exists is None:
        db.add(UserRole(user_id=user.id, role_id=role_id, scope_type="global"))
        await db.flush()


# ============================================================================
# Entity syncs
# ============================================================================


async def sync_classifiers(db: AsyncSession) -> SyncResult:
    async def handle(db: AsyncSession, item: dict[str, Any]) -> bool:
        return await au.upsert_classifier_options(db, item) > 0

    return await _run_paged(
        db, "classifiers",
        lambda c, p, n: c.classifier_list(page=p, limit=n),
        handle,
    )


async def sync_departments(db: AsyncSession) -> SyncResult:
    """Avval fakultetlar, keyin kafedralar (kafedra ota fakultetga bog'lanadi)."""
    fac_codes = ",".join(sorted(au.faculty_structure_codes()))
    dep_codes = au.department_structure_codes()

    async def fetch(c: HemisClient, page: int, n: int) -> dict[str, Any]:
        resp = await c.department_list(page=page, limit=n, params={"active": "all"})
        # Fakultetlar birinchi bo'lishi uchun sahifa ichida saralaymiz
        items = sorted(
            resp.get("items") or [],
            key=lambda d: 0 if au.code_of(d.get("structureType")) not in dep_codes else 1,
        )
        return {**resp, "items": items}

    orphans: list[int] = []

    async def handle(db: AsyncSession, item: dict[str, Any]) -> bool:
        kind = await au.upsert_structure_unit(db, item)
        if kind == "skipped" and au.code_of(item.get("structureType")) in dep_codes:
            orphans.append(au.id_of(item) or 0)
        return kind != "skipped"

    result = await _run_paged(
        db, "departments", fetch, handle, payload={"faculty_structure_types": fac_codes}
    )
    # Kafedra o'z fakultetidan oldingi sahifada kelgan bo'lsa ota topilmagan —
    # faqat shunday holatda ikkinchi o'tish qilamiz.
    if orphans and result["status"] in ("success", "partial"):
        second = await _run_paged(
            db, "departments",
            lambda c, p, n: c.department_list(page=p, limit=n, params={"active": "all"}),
            lambda db, item: _second_pass_department(db, item, set(orphans)),
            payload={"pass": 2, "orphans": len(orphans)},
        )
        result["upserted"] += second["upserted"]
    return result


async def _second_pass_department(
    db: AsyncSession, item: dict[str, Any], orphan_ids: set[int]
) -> bool:
    if au.id_of(item) not in orphan_ids:
        return False
    return await au.upsert_department(db, item) is not None


async def sync_specialties(db: AsyncSession) -> SyncResult:
    async def handle(db: AsyncSession, item: dict[str, Any]) -> bool:
        return await au.upsert_specialty(db, item) is not None

    return await _run_paged(
        db, "specialties", lambda c, p, n: c.specialty_list(page=p, limit=n), handle
    )


async def sync_groups(db: AsyncSession) -> SyncResult:
    async def handle(db: AsyncSession, item: dict[str, Any]) -> bool:
        return await au.upsert_group(db, item) is not None

    return await _run_paged(
        db, "groups", lambda c, p, n: c.group_list(page=p, limit=n), handle
    )


async def sync_curricula(db: AsyncSession) -> SyncResult:
    async def handle(db: AsyncSession, item: dict[str, Any]) -> bool:
        return await au.upsert_curriculum(db, item) is not None

    return await _run_paged(
        db, "curricula", lambda c, p, n: c.curriculum_list(page=p, limit=n), handle
    )


async def sync_semesters(db: AsyncSession) -> SyncResult:
    async def handle(db: AsyncSession, item: dict[str, Any]) -> bool:
        return await au.upsert_semester(db, item) is not None

    return await _run_paged(
        db, "semesters", lambda c, p, n: c.semester_list(page=p, limit=n), handle
    )


async def sync_subjects(db: AsyncSession) -> SyncResult:
    async def handle(db: AsyncSession, item: dict[str, Any]) -> bool:
        return await au.upsert_subject(db, item) is not None

    return await _run_paged(
        db, "subjects", lambda c, p, n: c.subject_meta_list(page=p, limit=n), handle
    )


async def _last_success_at(db: AsyncSession, sync_type: str) -> datetime | None:
    return (
        await db.execute(
            select(HemisSyncLog.completed_at)
            .where(
                HemisSyncLog.sync_type == sync_type,
                HemisSyncLog.status == "success",
                HemisSyncLog.completed_at.is_not(None),
            )
            .order_by(HemisSyncLog.completed_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def sync_students(db: AsyncSession, *, incremental: bool = False) -> SyncResult:
    """Talabalar. `incremental=True` — faqat oxirgi muvaffaqiyatli sync'dan keyin
    o'zgarganlar (`updated_at_from`, 1 soat zaxira bilan)."""
    params: dict[str, Any] = {}
    if incremental:
        last = await _last_success_at(db, _LOG_TYPES["students"])
        if last is not None:
            params["updated_at_from"] = int((last - timedelta(hours=1)).timestamp())
    roles: dict[str, int | None] = {}

    async def handle(db: AsyncSession, item: dict[str, Any]) -> bool:
        user = await upsert_student(db, item)
        await _ensure_global_role(db, user, "student", roles)
        return True

    return await _run_paged(
        db, "students",
        lambda c, p, n: c.student_list(page=p, limit=n, params=params),
        handle,
        payload={"incremental": incremental, **params},
    )


async def sync_employees(db: AsyncSession) -> SyncResult:
    """Barcha xodimlar; HEMIS 'teacher' ro'yxatidagilarga `teacher` roli."""
    roles: dict[str, int | None] = {}
    teacher_ids: set[int] = set()

    async def fetch_teachers(c: HemisClient, page: int, n: int) -> dict[str, Any]:
        return await c.employee_list(page=page, limit=n, type_="teacher")

    async def handle_teacher(db: AsyncSession, item: dict[str, Any]) -> bool:
        user = await upsert_employee(db, item)
        await _ensure_global_role(db, user, "teacher", roles)
        teacher_ids.add(user.id)
        return True

    result = await _run_paged(
        db, "employees", fetch_teachers, handle_teacher, payload={"type": "teacher"}
    )
    if result["status"] == "failed":
        return result

    async def fetch_staff(c: HemisClient, page: int, n: int) -> dict[str, Any]:
        return await c.employee_list(page=page, limit=n, type_="employee")

    async def handle_staff(db: AsyncSession, item: dict[str, Any]) -> bool:
        await upsert_employee(db, item)
        return True

    staff = await _run_paged(
        db, "employees", fetch_staff, handle_staff, payload={"type": "employee"}
    )
    result["upserted"] += staff["upserted"]
    result["failed"] += staff["failed"]
    result["total"] += staff["total"]
    result["last_error"] = staff["last_error"] or result["last_error"]
    return result


# ============================================================================
# Public dispatcher
# ============================================================================


_SYNCERS: dict[str, Callable[[AsyncSession], Awaitable[SyncResult]]] = {
    "classifiers": sync_classifiers,
    "departments": sync_departments,
    "specialties": sync_specialties,
    "groups": sync_groups,
    "curricula": sync_curricula,
    "semesters": sync_semesters,
    "subjects": sync_subjects,
    "students": sync_students,
    "employees": sync_employees,
}


async def run_sync(
    db: AsyncSession, entity: str, *, incremental: bool = False
) -> SyncResult:
    """Universal dispatcher — admin API, CLI va scheduler ishlatadi.

    `all` — SYNC_ORDER bo'yicha hammasi; natija yig'indisi qaytadi
    (log_id — oxirgi bosqichniki).
    """
    if entity == "all":
        agg: SyncResult | None = None
        for e in SYNC_ORDER:
            r = await run_sync(db, e, incremental=incremental)
            if agg is None:
                agg = {**r, "sync_type": "all"}
            else:
                agg["upserted"] += r["upserted"]
                agg["failed"] += r["failed"]
                agg["total"] += r["total"]
                agg["log_id"] = r["log_id"]
                agg["last_error"] = r["last_error"] or agg["last_error"]
                if r["status"] in ("failed", "partial") and agg["status"] != "failed":
                    agg["status"] = "partial"
                elif r["status"] == "skipped":
                    agg["status"] = "skipped"
        assert agg is not None
        return agg
    if entity == "students":
        return await sync_students(db, incremental=incremental)
    fn = _SYNCERS.get(entity)
    if fn is None:
        raise ValueError(f"Unknown sync entity: {entity}")
    return await fn(db)
