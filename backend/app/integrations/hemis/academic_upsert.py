"""HEMIS akademik obyektlari -> LMS jadvallari (upsert helperlar).

Bu helperlar ham login oqimida (talaba birinchi marta kirganda fakultet/
yo'nalish hali sync qilinmagan bo'lishi mumkin), ham `data_sync` ichida
ishlatiladi. Hammasi idempotent: kalit — `hemis_id`.

HEMIS strukturasi:
    Department(structureType=11 'Fakultet')  -> faculties
    Department(structureType=12 'Kafedra')   -> departments (parent = fakultet)
    Specialty (department = fakultet)        -> specialties
    SubjectMeta                              -> subjects
    Curriculum                               -> curricula
    Semester                                 -> academic_semesters
    SystemClassifier (options)               -> hemis_classifiers
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.academic.models import (
    AcademicGroup,
    AcademicSemester,
    Curriculum,
    Department,
    Faculty,
    HemisClassifier,
    Specialty,
    Subject,
)

# ---------------------------------------------------------------------------
# Kichik parserlar
# ---------------------------------------------------------------------------


def now() -> datetime:
    return datetime.now(UTC)


def code_of(v: Any) -> str | None:
    """HEMIS Classifier `{code, name}` -> code (str)."""
    if isinstance(v, dict):
        c = v.get("code")
        return str(c) if c not in (None, "") else None
    return None


def name_of(v: Any) -> str | None:
    if isinstance(v, dict):
        return v.get("name") or None
    return None


def id_of(v: Any) -> int | None:
    """`{id: ..}` obyekt yoki to'g'ridan-to'g'ri int -> int."""
    if isinstance(v, dict):
        v = v.get("id")
    try:
        return int(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def unix_to_date(ts: Any) -> date | None:
    if ts in (None, "", 0):
        return None
    try:
        return datetime.fromtimestamp(int(ts), tz=UTC).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def to_int(v: Any) -> int | None:
    try:
        return int(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def to_float(v: Any) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def level_to_course(level: Any) -> int | None:
    """HEMIS level.code '11' -> 1-kurs, '12' -> 2-kurs ... Nomdan ham urinadi."""
    code = code_of(level)
    n = to_int(code)
    if n is not None and 11 <= n <= 19:
        return n - 10
    name = name_of(level) or ""
    digits = "".join(ch for ch in name if ch.isdigit())
    n = to_int(digits[:1]) if digits else None
    return n if n and 1 <= n <= 9 else None


def _csv_codes(raw: str) -> set[str]:
    return {c.strip() for c in (raw or "").split(",") if c.strip()}


def faculty_structure_codes() -> set[str]:
    return _csv_codes(settings.HEMIS_FACULTY_STRUCTURE_TYPES)


def department_structure_codes() -> set[str]:
    return _csv_codes(settings.HEMIS_DEPARTMENT_STRUCTURE_TYPES)


# Specialty / Curriculum educationType kodi -> bizning daraja
_EDU_TYPE_LEVEL = {"11": "bachelor", "12": "master", "13": "phd", "14": "phd"}
_EDU_FORM_LOCAL = {"11": "fulltime", "12": "parttime", "13": "evening", "16": "distance"}


def education_level(edu_type_code: str | None) -> str:
    return _EDU_TYPE_LEVEL.get(edu_type_code or "", "bachelor")


async def _free_code(
    db: AsyncSession, model: type, column: Any, base: str, max_len: int, **scope: Any
) -> str:
    """Unique code: `base` band bo'lsa `base-2`, `base-3`... (max_len ichida)."""
    base = (base or "x")[:max_len]
    candidate = base
    n = 1
    while True:
        stmt = select(model.id).where(column == candidate)
        for k, v in scope.items():
            stmt = stmt.where(getattr(model, k) == v)
        if (await db.execute(stmt.limit(1))).scalar_one_or_none() is None:
            return candidate
        n += 1
        suffix = f"-{n}"
        candidate = base[: max_len - len(suffix)] + suffix


# ---------------------------------------------------------------------------
# Faculty / Department
# ---------------------------------------------------------------------------


async def upsert_faculty(db: AsyncSession, data: dict[str, Any]) -> Faculty | None:
    """HEMIS Department (fakultet) -> Faculty."""
    hemis_id = id_of(data)
    if hemis_id is None or not data.get("name"):
        return None
    fac = (
        await db.execute(select(Faculty).where(Faculty.hemis_id == hemis_id))
    ).scalar_one_or_none()
    if fac is None:
        from app.core.tenant import get_xiu_org_id

        org_id = await get_xiu_org_id(db)
        code = await _free_code(
            db, Faculty, Faculty.code, str(data.get("code") or f"H{hemis_id}"), 20,
            organization_id=org_id,
        )
        fac = Faculty(organization_id=org_id, code=code, name=data["name"], hemis_id=hemis_id)
        db.add(fac)
    fac.name = data["name"][:200]
    fac.hemis_code = data.get("code") or fac.hemis_code
    fac.hemis_parent_id = id_of(data.get("parent"))
    fac.structure_type = code_of(data.get("structureType")) or fac.structure_type
    fac.locality_type = code_of(data.get("localityType")) or fac.locality_type
    if "active" in data:
        fac.is_active = bool(data.get("active"))
    fac.hemis_last_synced_at = now()
    await db.flush()
    return fac


async def upsert_department(db: AsyncSession, data: dict[str, Any]) -> Department | None:
    """HEMIS Department (kafedra) -> Department. Ota fakultet topilmasa — None."""
    hemis_id = id_of(data)
    if hemis_id is None or not data.get("name"):
        return None
    parent_hemis_id = id_of(data.get("parent"))
    faculty = None
    if parent_hemis_id is not None:
        faculty = (
            await db.execute(select(Faculty).where(Faculty.hemis_id == parent_hemis_id))
        ).scalar_one_or_none()
    dep = (
        await db.execute(select(Department).where(Department.hemis_id == hemis_id))
    ).scalar_one_or_none()
    if dep is None:
        if faculty is None:
            return None
        code = await _free_code(
            db, Department, Department.code, str(data.get("code") or f"H{hemis_id}"), 20,
            faculty_id=faculty.id,
        )
        dep = Department(faculty_id=faculty.id, code=code, name=data["name"], hemis_id=hemis_id)
        db.add(dep)
    elif faculty is not None:
        dep.faculty_id = faculty.id
    dep.name = data["name"][:200]
    dep.hemis_code = data.get("code") or dep.hemis_code
    dep.hemis_parent_id = parent_hemis_id
    dep.structure_type = code_of(data.get("structureType")) or dep.structure_type
    if "active" in data:
        dep.is_active = bool(data.get("active"))
    dep.hemis_last_synced_at = now()
    await db.flush()
    return dep


async def upsert_structure_unit(db: AsyncSession, data: dict[str, Any]) -> str:
    """structureType bo'yicha yo'naltirish. Natija: 'faculty'|'department'|'skipped'."""
    st = code_of(data.get("structureType"))
    if st in faculty_structure_codes():
        return "faculty" if await upsert_faculty(db, data) else "skipped"
    if st in department_structure_codes():
        return "department" if await upsert_department(db, data) else "skipped"
    return "skipped"


async def resolve_unit(
    db: AsyncSession, data: Any
) -> tuple[int | None, int | None]:
    """HEMIS department obyekti -> (faculty_id, department_id).

    Talaba/guruh/yo'nalishda `department` = fakultet; xodimda kafedra yoki fakultet.
    Hali sync qilinmagan fakultet bo'lsa — yaratiladi.
    """
    hid = id_of(data)
    if hid is None:
        return None, None
    dep = (
        await db.execute(select(Department).where(Department.hemis_id == hid))
    ).scalar_one_or_none()
    if dep is not None:
        return dep.faculty_id, dep.id
    fac = (
        await db.execute(select(Faculty).where(Faculty.hemis_id == hid))
    ).scalar_one_or_none()
    if fac is None and isinstance(data, dict) and data.get("name"):
        st = code_of(data.get("structureType"))
        if st is None or st in faculty_structure_codes():
            fac = await upsert_faculty(db, data)
    return (fac.id if fac else None), None


# ---------------------------------------------------------------------------
# Specialty / Group
# ---------------------------------------------------------------------------


async def upsert_specialty(
    db: AsyncSession,
    data: dict[str, Any],
    *,
    faculty_id: int | None = None,
    education_type: str | None = None,
) -> Specialty | None:
    hemis_id = id_of(data)
    if hemis_id is None or not data.get("name"):
        return None
    if faculty_id is None and data.get("department") is not None:
        faculty_id, _ = await resolve_unit(db, data.get("department"))
    edu_type = code_of(data.get("educationType")) or education_type
    sp = (
        await db.execute(select(Specialty).where(Specialty.hemis_id == hemis_id))
    ).scalar_one_or_none()
    if sp is None:
        level = education_level(edu_type)
        code = await _free_code(
            db, Specialty, Specialty.code, str(data.get("code") or f"H{hemis_id}"), 50
        )
        sp = Specialty(
            code=code,
            name=data["name"][:300],
            level=level,
            duration_years=2 if level == "master" else 4,
            education_form="fulltime",
            language="uz-lat",
            hemis_id=hemis_id,
        )
        db.add(sp)
    sp.name = data["name"][:300]
    sp.hemis_code = data.get("code") or sp.hemis_code
    if faculty_id is not None:
        sp.faculty_id = faculty_id
    if edu_type:
        sp.education_type = edu_type
        sp.level = education_level(edu_type)
    sp.locality_type = code_of(data.get("localityType")) or sp.locality_type
    sp.hemis_last_synced_at = now()
    await db.flush()
    return sp


async def upsert_group(db: AsyncSession, data: dict[str, Any]) -> AcademicGroup | None:
    hemis_id = id_of(data)
    if hemis_id is None:
        return None
    faculty_id, _ = await resolve_unit(db, data.get("department"))
    edu_type = code_of(data.get("educationType"))
    specialty_id = None
    if isinstance(data.get("specialty"), dict):
        sp = await upsert_specialty(
            db, data["specialty"], faculty_id=faculty_id, education_type=edu_type
        )
        specialty_id = sp.id if sp else None
    grp = (
        await db.execute(select(AcademicGroup).where(AcademicGroup.hemis_id == hemis_id))
    ).scalar_one_or_none()
    if grp is None:
        grp = AcademicGroup(hemis_id=hemis_id, name=str(data.get("name") or f"group-{hemis_id}")[:50])
        db.add(grp)
    if data.get("name"):
        grp.name = str(data["name"])[:50]
    grp.education_lang = code_of(data.get("educationLang")) or grp.education_lang
    grp.education_form = code_of(data.get("educationForm")) or grp.education_form
    grp.education_type = edu_type or grp.education_type
    grp.curriculum_hemis_id = to_int(data.get("_curriculum")) or id_of(data.get("curriculum")) or grp.curriculum_hemis_id
    if faculty_id is not None:
        grp.faculty_id = faculty_id
    if specialty_id is not None:
        grp.specialty_id = specialty_id
    if "active" in data:
        grp.is_active = bool(data.get("active"))
    grp.hemis_last_synced_at = now()
    await db.flush()
    return grp


# ---------------------------------------------------------------------------
# Subject / Curriculum / Semester
# ---------------------------------------------------------------------------


async def upsert_subject(db: AsyncSession, data: dict[str, Any]) -> Subject | None:
    hemis_id = id_of(data)
    if hemis_id is None or not data.get("name"):
        return None
    subj = (
        await db.execute(select(Subject).where(Subject.hemis_id == hemis_id))
    ).scalar_one_or_none()
    if subj is None:
        code = await _free_code(
            db, Subject, Subject.code, str(data.get("code") or f"H{hemis_id}"), 20
        )
        subj = Subject(code=code, name=data["name"][:200], credits=0, hemis_id=hemis_id)
        db.add(subj)
    subj.name = data["name"][:200]
    subj.hemis_code = data.get("code") or subj.hemis_code
    subj.subject_group = code_of(data.get("subjectGroup")) or subj.subject_group
    subj.education_type = code_of(data.get("educationType")) or subj.education_type
    if "active" in data:
        subj.is_active = bool(data.get("active"))
    subj.hemis_last_synced_at = now()
    await db.flush()
    return subj


def _education_year_start(edu_year: Any) -> date | None:
    """educationYear `{code: '2024', name: '2024-2025'}` -> 2024-09-01."""
    code = code_of(edu_year) if isinstance(edu_year, dict) else edu_year
    y = to_int(str(code)[:4]) if code else None
    return date(y, 9, 1) if y and 2000 <= y <= 2100 else None


async def upsert_curriculum(db: AsyncSession, data: dict[str, Any]) -> Curriculum | None:
    """HEMIS Curriculum -> curricula. Yo'nalish topilmasa yaratiladi; bo'lmasa — None."""
    hemis_id = id_of(data)
    if hemis_id is None or not data.get("name"):
        return None
    faculty_id, _ = await resolve_unit(db, data.get("department"))
    edu_type = code_of(data.get("educationType"))
    specialty = None
    if isinstance(data.get("specialty"), dict):
        specialty = await upsert_specialty(
            db, data["specialty"], faculty_id=faculty_id, education_type=edu_type
        )
    cur = (
        await db.execute(select(Curriculum).where(Curriculum.hemis_id == hemis_id))
    ).scalar_one_or_none()
    edu_year = data.get("educationYear")
    if cur is None:
        if specialty is None:
            return None
        cur = Curriculum(
            specialty_id=specialty.id,
            name=data["name"][:200],
            valid_from=_education_year_start(edu_year) or date.today(),
            total_credits=0,
            based_on="DTS",
            hemis_id=hemis_id,
        )
        db.add(cur)
    elif specialty is not None:
        cur.specialty_id = specialty.id
    cur.name = data["name"][:200]
    cur.faculty_id = faculty_id or cur.faculty_id
    cur.education_type = edu_type or cur.education_type
    cur.education_form = code_of(data.get("educationForm")) or cur.education_form
    cur.education_year = code_of(edu_year) or cur.education_year
    cur.marking_system = code_of(data.get("markingSystem")) or cur.marking_system
    cur.semester_count = to_int(data.get("semester_count")) or cur.semester_count
    cur.education_period = to_int(data.get("education_period")) or cur.education_period
    cur.is_accepted = bool(data.get("accepted", cur.is_accepted))
    if "active" in data:
        cur.is_active = bool(data.get("active"))
    cur.hemis_last_synced_at = now()
    await db.flush()
    return cur


async def upsert_semester(db: AsyncSession, data: dict[str, Any]) -> AcademicSemester | None:
    hemis_id = id_of(data)
    if hemis_id is None:
        return None
    sem = (
        await db.execute(select(AcademicSemester).where(AcademicSemester.hemis_id == hemis_id))
    ).scalar_one_or_none()
    if sem is None:
        sem = AcademicSemester(hemis_id=hemis_id, name=str(data.get("name") or hemis_id)[:100])
        db.add(sem)
    if data.get("name"):
        sem.name = str(data["name"])[:100]
    sem.code = str(data["code"]) if data.get("code") not in (None, "") else sem.code
    ey = data.get("educationYear") or data.get("education_year")
    if isinstance(ey, dict):
        sem.education_year_code = code_of(ey) or sem.education_year_code
        sem.education_year_name = name_of(ey) or sem.education_year_name
    sem.curriculum_hemis_id = to_int(data.get("_curriculum")) or sem.curriculum_hemis_id
    sem.level_code = code_of(data.get("level")) or sem.level_code
    weeks = data.get("weeks")
    if isinstance(weeks, list) and weeks:
        starts = [unix_to_date(w.get("start_date")) for w in weeks if isinstance(w, dict)]
        ends = [unix_to_date(w.get("end_date")) for w in weeks if isinstance(w, dict)]
        starts = [d for d in starts if d]
        ends = [d for d in ends if d]
        if starts:
            sem.start_date = min(starts)
        if ends:
            sem.end_date = max(ends)
    if "current" in data:
        sem.is_current = bool(data.get("current"))
    sem.hemis_last_synced_at = now()
    await db.flush()
    return sem


# ---------------------------------------------------------------------------
# Classifiers
# ---------------------------------------------------------------------------


async def upsert_classifier_options(db: AsyncSession, data: dict[str, Any]) -> int:
    """SystemClassifier `{classifier: 'h_education_form', options: [{code,name}]}`.

    `type` sifatida `h_` prefiksisiz nom saqlanadi ('education_form').
    Qaytaradi: yozilgan option soni.
    """
    ctype = str(data.get("classifier") or "").strip()
    if not ctype:
        return 0
    if ctype.startswith("h_"):
        ctype = ctype[2:]
    ctype = ctype[:50]
    n = 0
    ts = now()
    for opt in data.get("options") or []:
        if not isinstance(opt, dict) or opt.get("code") in (None, ""):
            continue
        stmt = pg_insert(HemisClassifier).values(
            type=ctype,
            code=str(opt["code"])[:50],
            name=str(opt.get("name") or opt["code"])[:200],
            active=True,
            hemis_last_synced_at=ts,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[HemisClassifier.type, HemisClassifier.code],
            set_={"name": stmt.excluded.name, "active": True, "hemis_last_synced_at": ts},
        )
        await db.execute(stmt)
        n += 1
    return n
