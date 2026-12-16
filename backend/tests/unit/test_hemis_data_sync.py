"""HEMIS data sync — dispatcher va helper unit testlari (DB'siz)."""

from __future__ import annotations

import pytest

from app.integrations.hemis import academic_upsert as au
from app.integrations.hemis.data_sync import SUPPORTED_SYNC_TYPES, SYNC_ORDER, run_sync
from app.modules.users.hemis_sync import (
    oauth_userinfo_to_employee,
    oauth_userinfo_to_student,
    tutor_profile_to_employee,
)


def test_supported_sync_types_complete():
    assert set(SUPPORTED_SYNC_TYPES) == {
        "classifiers", "departments", "specialties", "groups", "curricula",
        "semesters", "subjects", "students", "employees",
    }


def test_sync_order_respects_dependencies():
    order = list(SYNC_ORDER)
    assert order.index("departments") < order.index("specialties") < order.index("groups")
    assert order.index("groups") < order.index("students")
    assert order.index("departments") < order.index("employees")


@pytest.mark.asyncio
async def test_run_sync_rejects_unknown_entity():
    with pytest.raises(ValueError, match="Unknown sync entity"):
        await run_sync(None, "unknown_entity")  # type: ignore[arg-type]


def test_supported_entities_lowercase():
    for e in SUPPORTED_SYNC_TYPES:
        assert e.islower()


def test_level_to_course():
    assert au.level_to_course({"code": "11", "name": "1-kurs"}) == 1
    assert au.level_to_course({"code": "14", "name": "4-kurs"}) == 4
    assert au.level_to_course({"code": "x", "name": "3-kurs"}) == 3
    assert au.level_to_course(None) is None


def test_education_level_mapping():
    assert au.education_level("11") == "bachelor"
    assert au.education_level("12") == "master"
    assert au.education_level(None) == "bachelor"


def test_id_and_code_parsers():
    assert au.id_of({"id": "5"}) == 5
    assert au.id_of(7) == 7
    assert au.id_of(None) is None
    assert au.code_of({"code": 11}) == "11"
    assert au.code_of({"code": ""}) is None


def test_tutor_profile_uses_employee_identity():
    """Tutor.id (akkaunt) emas, xodim ID ishlatilishi kerak."""
    out = tutor_profile_to_employee(
        {"id": 501, "login": "bk", "full_name": "B K",
         "employee": {"id": 7001, "employee_id_number": "301"}}
    )
    assert out["id"] == 7001
    assert out["employee_id_number"] == "301"


def test_tutor_without_employee_gets_stable_key():
    out = tutor_profile_to_employee({"id": 501, "login": "bk", "full_name": "B K"})
    assert out["id"] is None
    assert out["employee_id_number"] == "tutor:bk"


def test_oauth_student_does_not_trust_account_id():
    out = oauth_userinfo_to_student(
        {"id": 999, "login": "301201100123", "firstname": "A", "surname": "B"}
    )
    assert "id" not in out
    assert out["student_id_number"] == "301201100123"
    assert out["full_name"] == "B A"


def test_oauth_employee_identity():
    out = oauth_userinfo_to_employee({"id": 5, "employee_id_number": "4455", "name": "X Y"})
    assert out["employee_id_number"] == "4455"
    assert "id" not in out
