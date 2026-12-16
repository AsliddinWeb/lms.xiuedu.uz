"""HEMIS Student/Employee -> User+Profile sync helpers.

`upsert_student(db, data)` — `/v1/account/me` (Student) yoki
`/v1/data/student-list` (StudentMeta) dict'ini qabul qiladi.
`upsert_employee(db, data)` — `/v1/data/employee-list` (EmployeeMeta),
tutor profili yoki OAuth userinfo (normallashtirilgan) dict'i.

Identifikatsiya (account takeover'dan himoya):
    - Talaba: `hemis_id` (Student.id) -> `hemis_login` (student_id_number) -> PINFL
    - Xodim:  `hemis_employee_id` -> `employee_id_number` -> PINFL
  Talaba va xodim ID'lari HEMIS'da alohida ketma-ketlik, shuning uchun ular
  hech qachon bitta ustunda solishtirilmaydi.

LMS'ga xos maydonlar (rollar, kurslar, bio, ...) o'zgartirilmaydi — faqat
HEMIS authoritative maydonlar yangilanadi. `hemis_data_hash` bilan o'zgarmagan
yozuvlar o'tkazib yuboriladi.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.hemis import academic_upsert as au
from app.modules.users.models import Profile, User

# ---------------------------------------------------------------------------
# Kichik helperlar (unit testlar ham ishlatadi)
# ---------------------------------------------------------------------------


def _hash(data: dict[str, Any]) -> str:
    """Stable SHA256 of dict — drift detection uchun."""
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _classifier_code(v: Any) -> str | None:
    """HEMIS Classifier (`{code, name}` yoki None) -> kod string."""
    if isinstance(v, dict):
        return v.get("code")
    return None


def _classifier_name(v: Any) -> str | None:
    if isinstance(v, dict):
        return v.get("name")
    return None


def _hemis_lang_to_local(code: str | None) -> str | None:
    """HEMIS educationLang.code -> LMS locale."""
    if not code:
        return None
    mapping = {
        "uz": "uz-lat",
        "uz-latn": "uz-lat",
        "uz-lat": "uz-lat",
        "uz-cyrl": "uz-cyr",
        "uz-cyr": "uz-cyr",
        "ru": "ru",
        "en": "en",
    }
    return mapping.get(code.lower().replace("_", "-"))


def _unix_to_date(ts: int | None) -> date | None:
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(int(ts), tz=UTC).date()
    except (ValueError, OverflowError, OSError, TypeError):
        return None


_GENDER = {"11": "male", "12": "female"}


def _gender(v: Any) -> str | None:
    code = au.code_of(v)
    if code in _GENDER:
        return _GENDER[code]
    name = (au.name_of(v) or "").lower()
    if name.startswith(("erkak", "male", "муж")):
        return "male"
    if name.startswith(("ayol", "female", "жен")):
        return "female"
    return None


def _clean(v: Any, max_len: int) -> str | None:
    if v in (None, ""):
        return None
    return str(v).strip()[:max_len] or None


def _split_pinfl(data: dict[str, Any]) -> str | None:
    pin = _clean(data.get("passport_pin") or data.get("pinfl"), 14)
    return pin if pin and pin.isdigit() and len(pin) == 14 else None


async def _profile_for(db: AsyncSession, user: User) -> Profile:
    if user.profile is None:
        p = Profile(user_id=user.id)
        db.add(p)
        user.profile = p
    return user.profile


async def _set_pinfl(db: AsyncSession, profile: Profile, pinfl: str | None, user_id: int) -> None:
    """PINFL unique — boshqa foydalanuvchida bo'lsa ustidan yozmaymiz."""
    if not pinfl or profile.pinfl == pinfl:
        return
    owner = (
        await db.execute(select(Profile.user_id).where(Profile.pinfl == pinfl))
    ).scalar_one_or_none()
    if owner is None or owner == user_id:
        profile.pinfl = pinfl


async def _find_by_pinfl(db: AsyncSession, pinfl: str | None) -> User | None:
    if not pinfl:
        return None
    uid = (
        await db.execute(select(Profile.user_id).where(Profile.pinfl == pinfl))
    ).scalar_one_or_none()
    return await db.get(User, uid) if uid else None


async def _claim_by_email(db: AsyncSession, email: str | None) -> User | None:
    """HEMIS bergan email bilan oldin oddiy ro'yxatdan o'tgan akkauntni bog'lash.

    Faqat HEMIS'ga hali bog'lanmagan akkaunt olinadi. Agar email tasdiqlanmagan
    bo'lsa — kimdir talaba emailini oldindan egallab qo'ygan bo'lishi mumkin
    (account pre-hijacking): parol va sessiyalar bekor qilinadi, akkaunt
    HEMIS egasiga o'tadi.
    """
    if not email:
        return None
    user = (
        await db.execute(select(User).where(User.email == email))
    ).scalar_one_or_none()
    if user is None or user.hemis_id is not None or user.hemis_employee_id is not None:
        return None
    if not user.is_verified:
        from app.modules.auth.models import UserSession

        user.password_hash = None
        user.is_2fa_enabled = False
        user.totp_secret = None
        await db.execute(delete(UserSession).where(UserSession.user_id == user.id))
    user.is_verified = True
    return user


def _apply_person(profile: Profile, data: dict[str, Any]) -> None:
    """Ism-familiya, tug'ilgan sana, manzil, ijtimoiy klassifikatorlar."""
    profile.first_name = _clean(data.get("first_name"), 100) or profile.first_name
    profile.last_name = _clean(data.get("second_name"), 100) or profile.last_name
    profile.middle_name = _clean(data.get("third_name"), 100) or profile.middle_name
    bd = _unix_to_date(data.get("birth_date"))
    if bd:
        profile.birthdate = bd
    profile.gender = _gender(data.get("gender")) or profile.gender
    if data.get("address"):
        profile.address = str(data["address"])
    profile.country = _clean(au.name_of(data.get("country")), 50) or profile.country
    profile.region = _clean(au.name_of(data.get("province")), 100) or profile.region
    profile.district = _clean(au.name_of(data.get("district")), 100) or profile.district
    profile.terrain = _clean(au.name_of(data.get("terrain")), 50) or profile.terrain
    profile.citizenship = _clean(au.name_of(data.get("citizenship")), 100) or profile.citizenship
    profile.social_category = au.code_of(data.get("socialCategory")) or profile.social_category
    profile.poverty_level = au.code_of(data.get("povertyLevel")) or profile.poverty_level
    profile.accommodation = au.code_of(data.get("accommodation")) or profile.accommodation


# ---------------------------------------------------------------------------
# Student
# ---------------------------------------------------------------------------


async def upsert_student(db: AsyncSession, data: dict[str, Any]) -> User:
    """HEMIS Student/StudentMeta dict -> User+Profile (idempotent).

    `id` bo'lmasa ham (OAuth userinfo) `student_id_number` bo'yicha ishlaydi.
    """
    hemis_id = au.to_int(data.get("id"))
    hemis_login = _clean(data.get("student_id_number"), 50)
    if hemis_id is None and not hemis_login:
        raise ValueError("HEMIS talaba ma'lumotida 'id' yoki 'student_id_number' bo'lishi kerak")
    pinfl = _split_pinfl(data)
    h = _hash(data)

    user: User | None = None
    if hemis_id is not None:
        user = (
            await db.execute(select(User).where(User.hemis_id == hemis_id))
        ).scalar_one_or_none()
    if user is None and hemis_login:
        user = (
            await db.execute(select(User).where(User.hemis_login == hemis_login))
        ).scalar_one_or_none()
    if user is None:
        candidate = await _find_by_pinfl(db, pinfl)
        # PINFL bo'yicha faqat HEMIS'ga hali bog'lanmagan (yoki shu talabaning)
        # akkauntini olamiz — xodim akkauntini talabaga aylantirib yubormaymiz.
        if candidate is not None and candidate.hemis_employee_id is None and (
            candidate.hemis_id in (None, hemis_id)
        ):
            user = candidate
    if user is None:
        user = await _claim_by_email(db, _clean(data.get("email"), 255))

    if user is None:
        user = User(
            hemis_id=hemis_id,
            hemis_login=hemis_login,
            email=_clean(data.get("email"), 255),
            full_name=_clean(data.get("full_name"), 200) or f"Talaba {hemis_login or hemis_id}",
            is_active=True,
            is_verified=True,  # HEMIS tasdiqlagan
        )
        user.profile = Profile()
        db.add(user)
        await db.flush()
    elif user.hemis_data_hash == h:
        return user

    if hemis_id is not None:
        user.hemis_id = hemis_id
    if hemis_login:
        user.hemis_login = hemis_login
    user.full_name = _clean(data.get("full_name"), 200) or user.full_name
    email = _clean(data.get("email"), 255)
    if email and email != user.email:
        clash = (
            await db.execute(select(User.id).where(User.email == email, User.id != user.id))
        ).scalar_one_or_none()
        if clash is None:
            user.email = email
    image = data.get("image_full") or data.get("image")
    if image:
        user.avatar_url = str(image)

    # Akademik holat
    user.education_form = au.code_of(data.get("educationForm")) or user.education_form
    user.education_type = au.code_of(data.get("educationType")) or user.education_type
    user.payment_form = au.code_of(data.get("paymentForm")) or user.payment_form
    user.student_status = au.code_of(data.get("studentStatus")) or user.student_status
    user.student_type = au.code_of(data.get("studentType")) or user.student_type
    user.course_level = au.level_to_course(data.get("level")) or user.course_level
    user.education_year = au.code_of(data.get("educationYear")) or user.education_year
    user.curriculum_hemis_id = au.to_int(data.get("_curriculum")) or user.curriculum_hemis_id
    for field in ("avg_gpa", "avg_grade", "total_credit"):
        val = au.to_float(data.get(field))
        if val is not None:
            setattr(user, field, val)

    # Fakultet (account/me: `faculty`, student-list: `department`)
    faculty_id, _ = await au.resolve_unit(db, data.get("faculty") or data.get("department"))
    if faculty_id is not None:
        user.faculty_id = faculty_id
    if isinstance(data.get("specialty"), dict):
        sp = await au.upsert_specialty(
            db, data["specialty"], faculty_id=faculty_id, education_type=user.education_type
        )
        if sp is not None:
            user.specialty_id = sp.id
    if isinstance(data.get("group"), dict):
        grp_data = dict(data["group"])
        grp_data.setdefault("department", data.get("faculty") or data.get("department"))
        grp_data.setdefault("specialty", data.get("specialty"))
        grp_data.setdefault("educationForm", data.get("educationForm"))
        grp_data.setdefault("educationType", data.get("educationType"))
        grp = await au.upsert_group(db, grp_data)
        if grp is not None:
            user.group_id = grp.id
    sem = data.get("semester")
    if isinstance(sem, dict) and sem.get("id") is not None:
        user.current_semester_id = au.to_int(sem.get("id"))

    profile = await _profile_for(db, user)
    _apply_person(profile, data)
    await _set_pinfl(db, profile, pinfl, user.id)
    lang = _hemis_lang_to_local(_classifier_code(data.get("educationLang")))
    if lang:
        profile.language = lang

    user.hemis_data_hash = h
    user.hemis_last_synced_at = datetime.now(UTC)
    await db.flush()
    await db.refresh(user)
    return user


# ---------------------------------------------------------------------------
# Employee / Tutor
# ---------------------------------------------------------------------------


async def upsert_employee(db: AsyncSession, data: dict[str, Any]) -> User:
    """HEMIS EmployeeMeta dict -> User+Profile (idempotent)."""
    emp_id = au.to_int(data.get("id"))
    emp_number = _clean(data.get("employee_id_number"), 30)
    if emp_id is None and not emp_number:
        raise ValueError("HEMIS xodim ma'lumotida 'id' yoki 'employee_id_number' bo'lishi kerak")
    pinfl = _split_pinfl(data)
    h = _hash(data)

    user: User | None = None
    if emp_id is not None:
        user = (
            await db.execute(select(User).where(User.hemis_employee_id == emp_id))
        ).scalar_one_or_none()
    if user is None and emp_number:
        user = (
            await db.execute(select(User).where(User.employee_id_number == emp_number))
        ).scalar_one_or_none()
    if user is None:
        candidate = await _find_by_pinfl(db, pinfl)
        # Talaba akkauntini xodimga bog'lamaymiz (rol eskalatsiyasi xavfi)
        if candidate is not None and candidate.hemis_id is None and (
            candidate.hemis_employee_id in (None, emp_id)
        ):
            user = candidate

    full_name = _clean(data.get("full_name") or data.get("name"), 200)
    if user is None:
        user = User(
            hemis_employee_id=emp_id,
            employee_id_number=emp_number,
            full_name=full_name or f"Xodim {emp_number or emp_id}",
            email=None,
            is_active=True,
            is_verified=True,
        )
        user.profile = Profile()
        db.add(user)
        await db.flush()
    elif user.hemis_data_hash == h:
        return user

    if emp_id is not None:
        user.hemis_employee_id = emp_id
    if emp_number and emp_number != user.employee_id_number:
        clash = (
            await db.execute(
                select(User.id).where(User.employee_id_number == emp_number, User.id != user.id)
            )
        ).scalar_one_or_none()
        if clash is None:
            user.employee_id_number = emp_number
    if full_name:
        user.full_name = full_name
    email = _clean(data.get("email"), 255)
    if email and email != user.email:
        clash = (
            await db.execute(select(User.id).where(User.email == email, User.id != user.id))
        ).scalar_one_or_none()
        if clash is None:
            user.email = email
    image = data.get("image_full") or data.get("image")
    if image:
        user.avatar_url = str(image)

    user.staff_position = au.code_of(data.get("staffPosition")) or user.staff_position
    user.employment_form = au.code_of(data.get("employmentForm")) or user.employment_form
    user.employment_staff = au.code_of(data.get("employmentStaff")) or user.employment_staff
    user.employee_status = au.code_of(data.get("employeeStatus")) or user.employee_status
    user.employee_type = au.code_of(data.get("employeeType")) or user.employee_type
    yoe = au.to_int(str(data.get("year_of_enter") or "")[:4])
    if yoe:
        user.year_of_enter = yoe
    user.contract_number = _clean(data.get("contract_number"), 50) or user.contract_number
    user.contract_date = au.unix_to_date(data.get("contract_date")) or user.contract_date
    user.decree_number = _clean(data.get("decree_number"), 50) or user.decree_number
    user.decree_date = au.unix_to_date(data.get("decree_date")) or user.decree_date
    user.staff_specialty = _clean(data.get("specialty"), 300) or user.staff_specialty

    faculty_id, department_id = await au.resolve_unit(db, data.get("department"))
    if faculty_id is not None:
        user.faculty_id = faculty_id
    if department_id is not None:
        user.department_id = department_id

    profile = await _profile_for(db, user)
    _apply_person(profile, data)
    await _set_pinfl(db, profile, pinfl, user.id)
    profile.academic_degree = au.code_of(data.get("academicDegree")) or profile.academic_degree
    profile.academic_title = (
        au.code_of(data.get("academicRank") or data.get("academicTitle"))
        or profile.academic_title
    )

    user.hemis_data_hash = h
    user.hemis_last_synced_at = datetime.now(UTC)
    await db.flush()
    await db.refresh(user)
    return user


def tutor_profile_to_employee(data: dict[str, Any]) -> dict[str, Any]:
    """Tutor profili (`/ver1/tutor/profile/index`) -> EmployeeMeta ko'rinishi.

    Tutor.id — HEMIS foydalanuvchi akkaunt ID'si (xodim ID emas). Xodim
    identifikatori `employee` obyektidan olinadi.
    """
    emp = data.get("employee") if isinstance(data.get("employee"), dict) else {}
    out: dict[str, Any] = dict(emp)
    out["id"] = emp.get("id")
    out["employee_id_number"] = emp.get("employee_id_number") or data.get("employee_id_number")
    out.setdefault("full_name", data.get("full_name") or data.get("name"))
    out.setdefault("email", data.get("email"))
    out.setdefault("image", data.get("image"))
    out.setdefault("department", data.get("department"))
    out.setdefault("academicDegree", data.get("academicDegree"))
    if out.get("id") is None and not out.get("employee_id_number"):
        # Xodim bog'lanmagan tutor akkaunti — login bilan barqaror identifikator
        login = data.get("login") or data.get("id")
        out["employee_id_number"] = f"tutor:{login}"
    return out


async def upsert_tutor(db: AsyncSession, data: dict[str, Any]) -> User:
    """HEMIS tutor profili -> User (xodim sifatida)."""
    return await upsert_employee(db, tutor_profile_to_employee(data))


# ---------------------------------------------------------------------------
# OAuth userinfo normalizatorlari
# ---------------------------------------------------------------------------


def _oauth_common(data: dict[str, Any]) -> dict[str, Any]:
    parts = [data.get("surname"), data.get("firstname"), data.get("patronymic")]
    full = data.get("name") or " ".join(p for p in parts if p)
    return {
        "full_name": full,
        "first_name": data.get("firstname"),
        "second_name": data.get("surname"),
        "third_name": data.get("patronymic"),
        "email": data.get("email"),
        "image": data.get("picture"),
        "passport_pin": data.get("passport_pin") or data.get("pinfl"),
        "birth_date": data.get("birth_date"),
    }


def oauth_userinfo_to_student(data: dict[str, Any]) -> dict[str, Any]:
    """OAuth `/oauth/api/user` -> Student ko'rinishi.

    OAuth `id` — HEMIS akkaunt ID'si, talaba ID'si emas; shuning uchun
    identifikator sifatida faqat `student_id_number` (login) ishlatiladi.
    """
    out = _oauth_common(data)
    out["student_id_number"] = data.get("student_id_number") or data.get("login")
    if isinstance(data.get("birth_date"), str):
        out.pop("birth_date")  # 'dd-mm-yyyy' formatini unix kutgan joyga bermaymiz
    return out


def oauth_userinfo_to_employee(data: dict[str, Any]) -> dict[str, Any]:
    out = _oauth_common(data)
    out["employee_id_number"] = data.get("employee_id_number") or (
        f"oauth:{data['login']}" if data.get("login") else None
    )
    if isinstance(data.get("birth_date"), str):
        out.pop("birth_date")
    return out
