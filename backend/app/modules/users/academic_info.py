"""Foydalanuvchining HEMIS akademik/kadrlar ma'lumotlari — o'qiladigan ko'rinishda.

`User`da HEMIS klassifikator kodlari ('11', '12', ...) va FK id'lar saqlanadi.
Bu modul ularni nomlar bilan birga bitta `HemisAcademicInfo` bloki qilib beradi
(profil sahifasi va admin foydalanuvchi kartochkasi uchun).

Klassifikator nomlari `hemis_classifiers` jadvalidan olinadi (HEMIS
`/v1/data/classifier-list` sync'i to'ldiradi). Nom topilmasa — faqat kod.
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel
from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.academic.models import (
    AcademicGroup,
    Department,
    Faculty,
    HemisClassifier,
    Specialty,
)
from app.modules.users.models import User


class CodeName(BaseModel):
    code: str
    name: str | None = None


class RefName(BaseModel):
    id: int
    name: str


class HemisAcademicInfo(BaseModel):
    """HEMIS'dan kelgan akademik (talaba) va kadrlar (xodim) ma'lumotlari."""

    kind: str  # 'student' | 'employee' | 'none'
    hemis_id: int | None = None
    hemis_employee_id: int | None = None
    student_id_number: str | None = None
    employee_id_number: str | None = None
    hemis_last_synced_at: datetime | None = None

    # Talaba
    faculty: RefName | None = None
    specialty: RefName | None = None
    group: RefName | None = None
    course_level: int | None = None
    education_form: CodeName | None = None
    education_type: CodeName | None = None
    payment_form: CodeName | None = None
    student_status: CodeName | None = None
    student_type: CodeName | None = None
    education_year: str | None = None
    avg_gpa: float | None = None
    avg_grade: float | None = None
    total_credit: float | None = None

    # Xodim
    department: RefName | None = None
    staff_position: CodeName | None = None
    employment_form: CodeName | None = None
    employment_staff: CodeName | None = None
    employee_status: CodeName | None = None
    employee_type: CodeName | None = None
    year_of_enter: int | None = None
    contract_number: str | None = None
    contract_date: date | None = None
    decree_number: str | None = None
    decree_date: date | None = None
    staff_specialty: str | None = None


# User maydoni -> hemis_classifiers.type (HEMIS classifier nomi, `h_` prefiksisiz)
_CLASSIFIER_FIELDS: dict[str, str] = {
    "education_form": "education_form",
    "education_type": "education_type",
    "payment_form": "payment_form",
    "student_status": "student_status",
    "student_type": "student_type",
    "staff_position": "teacher_position_type",
    "employment_form": "employment_form",
    "employment_staff": "employment_staff",
    "employee_status": "teacher_status",
    "employee_type": "employee_type",
}


async def _classifier_names(
    db: AsyncSession, pairs: set[tuple[str, str]]
) -> dict[tuple[str, str], str]:
    if not pairs:
        return {}
    rows = await db.execute(
        select(HemisClassifier.type, HemisClassifier.code, HemisClassifier.name).where(
            tuple_(HemisClassifier.type, HemisClassifier.code).in_(list(pairs))
        )
    )
    return {(t, c): n for t, c, n in rows.all()}


async def _ref(db: AsyncSession, model: type, pk: int | None) -> RefName | None:
    if pk is None:
        return None
    obj = await db.get(model, pk)
    if obj is None:
        return None
    return RefName(id=obj.id, name=obj.name)


def _num(v: object) -> float | None:
    return float(v) if v is not None else None  # Decimal -> float


async def build_academic_info(db: AsyncSession, user: User) -> HemisAcademicInfo:
    if user.hemis_id is not None or user.group_id is not None:
        kind = "student"
    elif user.hemis_employee_id is not None or user.employee_id_number:
        kind = "employee"
    else:
        kind = "none"

    pairs = {
        (ctype, getattr(user, field))
        for field, ctype in _CLASSIFIER_FIELDS.items()
        if getattr(user, field)
    }
    names = await _classifier_names(db, pairs)

    def cn(field: str) -> CodeName | None:
        code = getattr(user, field)
        if not code:
            return None
        return CodeName(code=code, name=names.get((_CLASSIFIER_FIELDS[field], code)))

    return HemisAcademicInfo(
        kind=kind,
        hemis_id=user.hemis_id,
        hemis_employee_id=user.hemis_employee_id,
        student_id_number=user.hemis_login if kind == "student" else None,
        employee_id_number=user.employee_id_number,
        hemis_last_synced_at=user.hemis_last_synced_at,
        faculty=await _ref(db, Faculty, user.faculty_id),
        specialty=await _ref(db, Specialty, user.specialty_id),
        group=await _ref(db, AcademicGroup, user.group_id),
        course_level=user.course_level,
        education_form=cn("education_form"),
        education_type=cn("education_type"),
        payment_form=cn("payment_form"),
        student_status=cn("student_status"),
        student_type=cn("student_type"),
        education_year=user.education_year,
        avg_gpa=_num(user.avg_gpa),
        avg_grade=_num(user.avg_grade),
        total_credit=_num(user.total_credit),
        department=await _ref(db, Department, user.department_id),
        staff_position=cn("staff_position"),
        employment_form=cn("employment_form"),
        employment_staff=cn("employment_staff"),
        employee_status=cn("employee_status"),
        employee_type=cn("employee_type"),
        year_of_enter=user.year_of_enter,
        contract_number=user.contract_number,
        contract_date=user.contract_date,
        decree_number=user.decree_number,
        decree_date=user.decree_date,
        staff_specialty=user.staff_specialty,
    )
