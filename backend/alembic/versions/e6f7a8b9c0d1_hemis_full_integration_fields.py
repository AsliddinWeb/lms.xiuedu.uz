"""HEMIS to'liq integratsiya: talaba/xodim/akademik maydonlar

- users: xodim identifikatsiyasi alohida (`hemis_employee_id`, `employee_id_number`)
  — talaba va xodim HEMIS ID'lari to'qnashib, akkaunt almashib ketmasligi uchun.
  Mavjud xodim yozuvlari (hemis_id bor, hemis_login yo'q) ko'chiriladi.
- users: fakultet/yo'nalish/kafedra FK, kurs, ta'lim turi, GPA, shartnoma va h.k.
- profiles: fuqarolik, hudud turi
- departments/specialties/subjects/curricula/groups/semesters: HEMIS bog'lanishi
- specialties.department_id, subjects.department_id — ixtiyoriy (HEMIS'da
  yo'nalish fakultetga, fan katalogi esa kafedraga bog'lanmagan bo'ladi)

Revision ID: e6f7a8b9c0d1
Revises: d5e6f7a8b9c0
Create Date: 2026-12-16
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "e6f7a8b9c0d1"
down_revision = "d5e6f7a8b9c0"
branch_labels = None
depends_on = None


def _synced() -> sa.Column:
    return sa.Column("hemis_last_synced_at", sa.DateTime(timezone=True), nullable=True)


def upgrade() -> None:
    # ------------------------------------------------------------------ users
    op.add_column("users", sa.Column("hemis_employee_id", sa.BigInteger(), nullable=True))
    op.add_column("users", sa.Column("employee_id_number", sa.String(30), nullable=True))
    op.create_index("ix_users_hemis_employee_id", "users", ["hemis_employee_id"], unique=True)
    op.create_index("ix_users_employee_id_number", "users", ["employee_id_number"], unique=True)

    # Xodimlar (upsert_employee hech qachon hemis_login yozmagan) -> yangi ustun
    op.execute(
        "UPDATE users SET hemis_employee_id = hemis_id, hemis_id = NULL "
        "WHERE hemis_id IS NOT NULL AND hemis_login IS NULL"
    )

    op.add_column(
        "users",
        sa.Column(
            "faculty_id", sa.BigInteger(),
            sa.ForeignKey("faculties.id", ondelete="SET NULL"), nullable=True,
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "specialty_id", sa.BigInteger(),
            sa.ForeignKey("specialties.id", ondelete="SET NULL"), nullable=True,
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "department_id", sa.BigInteger(),
            sa.ForeignKey("departments.id", ondelete="SET NULL"), nullable=True,
        ),
    )
    op.create_index("ix_users_faculty_id", "users", ["faculty_id"])
    op.create_index("ix_users_specialty_id", "users", ["specialty_id"])
    op.create_index("ix_users_department_id", "users", ["department_id"])

    for name, type_ in (
        ("course_level", sa.SmallInteger()),
        ("education_type", sa.String(20)),
        ("student_type", sa.String(20)),
        ("education_year", sa.String(20)),
        ("curriculum_hemis_id", sa.Integer()),
        ("avg_gpa", sa.Numeric(4, 2)),
        ("avg_grade", sa.Numeric(5, 2)),
        ("total_credit", sa.Numeric(6, 1)),
        ("employee_status", sa.String(20)),
        ("employee_type", sa.String(20)),
        ("year_of_enter", sa.SmallInteger()),
        ("contract_number", sa.String(50)),
        ("contract_date", sa.Date()),
        ("decree_number", sa.String(50)),
        ("decree_date", sa.Date()),
        ("staff_specialty", sa.String(300)),
    ):
        op.add_column("users", sa.Column(name, type_, nullable=True))

    # --------------------------------------------------------------- profiles
    op.add_column("profiles", sa.Column("citizenship", sa.String(100), nullable=True))
    op.add_column("profiles", sa.Column("terrain", sa.String(50), nullable=True))

    # -------------------------------------------------------------- faculties
    op.add_column("faculties", _synced())

    # ------------------------------------------------------------ departments
    op.add_column("departments", sa.Column("hemis_id", sa.Integer(), nullable=True))
    op.add_column("departments", sa.Column("hemis_code", sa.String(50), nullable=True))
    op.add_column("departments", sa.Column("hemis_parent_id", sa.Integer(), nullable=True))
    op.add_column("departments", sa.Column("structure_type", sa.String(50), nullable=True))
    op.add_column("departments", _synced())
    op.create_index("ix_departments_hemis_id", "departments", ["hemis_id"], unique=True)

    # ------------------------------------------------------------ specialties
    op.alter_column("specialties", "department_id", existing_type=sa.BigInteger(), nullable=True)
    op.add_column(
        "specialties",
        sa.Column(
            "faculty_id", sa.BigInteger(),
            sa.ForeignKey("faculties.id", ondelete="SET NULL"), nullable=True,
        ),
    )
    op.create_index("ix_specialties_faculty_id", "specialties", ["faculty_id"])
    op.add_column("specialties", sa.Column("hemis_id", sa.Integer(), nullable=True))
    op.add_column("specialties", sa.Column("education_type", sa.String(20), nullable=True))
    op.add_column("specialties", sa.Column("locality_type", sa.String(50), nullable=True))
    op.add_column("specialties", _synced())
    op.create_index("ix_specialties_hemis_id", "specialties", ["hemis_id"], unique=True)
    # Mavjud yo'nalishlarga fakultetni kafedra orqali to'ldiramiz
    op.execute(
        "UPDATE specialties s SET faculty_id = d.faculty_id "
        "FROM departments d WHERE s.department_id = d.id AND s.faculty_id IS NULL"
    )

    # --------------------------------------------------------------- subjects
    op.alter_column("subjects", "department_id", existing_type=sa.BigInteger(), nullable=True)
    op.add_column("subjects", sa.Column("hemis_id", sa.Integer(), nullable=True))
    op.add_column("subjects", sa.Column("hemis_code", sa.String(50), nullable=True))
    op.add_column("subjects", sa.Column("subject_group", sa.String(50), nullable=True))
    op.add_column("subjects", sa.Column("education_type", sa.String(20), nullable=True))
    op.add_column("subjects", _synced())
    op.create_index("ix_subjects_hemis_id", "subjects", ["hemis_id"], unique=True)

    # --------------------------------------------------------------- curricula
    op.add_column(
        "curricula",
        sa.Column(
            "faculty_id", sa.BigInteger(),
            sa.ForeignKey("faculties.id", ondelete="SET NULL"), nullable=True,
        ),
    )
    op.create_index("ix_curricula_faculty_id", "curricula", ["faculty_id"])
    for name, type_ in (
        ("education_type", sa.String(20)),
        ("education_form", sa.String(20)),
        ("education_year", sa.String(20)),
        ("marking_system", sa.String(20)),
        ("semester_count", sa.Integer()),
        ("education_period", sa.Integer()),
    ):
        op.add_column("curricula", sa.Column(name, type_, nullable=True))
    op.add_column(
        "curricula",
        sa.Column("is_accepted", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("curricula", _synced())

    # --------------------------------------------------------- academic_groups
    op.add_column("academic_groups", sa.Column("curriculum_hemis_id", sa.Integer(), nullable=True))
    op.add_column("academic_groups", sa.Column("education_form", sa.String(20), nullable=True))
    op.add_column("academic_groups", sa.Column("education_type", sa.String(20), nullable=True))

    # ------------------------------------------------------ academic_semesters
    op.add_column(
        "academic_semesters", sa.Column("curriculum_hemis_id", sa.Integer(), nullable=True)
    )
    op.create_index(
        "ix_academic_semesters_curriculum_hemis_id",
        "academic_semesters",
        ["curriculum_hemis_id"],
    )
    op.add_column("academic_semesters", sa.Column("level_code", sa.String(10), nullable=True))
    op.add_column("academic_semesters", sa.Column("start_date", sa.Date(), nullable=True))
    op.add_column("academic_semesters", sa.Column("end_date", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("academic_semesters", "end_date")
    op.drop_column("academic_semesters", "start_date")
    op.drop_column("academic_semesters", "level_code")
    op.drop_index("ix_academic_semesters_curriculum_hemis_id", table_name="academic_semesters")
    op.drop_column("academic_semesters", "curriculum_hemis_id")

    for name in ("education_type", "education_form", "curriculum_hemis_id"):
        op.drop_column("academic_groups", name)

    op.drop_column("curricula", "hemis_last_synced_at")
    op.drop_column("curricula", "is_accepted")
    for name in (
        "education_period", "semester_count", "marking_system",
        "education_year", "education_form", "education_type",
    ):
        op.drop_column("curricula", name)
    op.drop_index("ix_curricula_faculty_id", table_name="curricula")
    op.drop_column("curricula", "faculty_id")

    op.drop_index("ix_subjects_hemis_id", table_name="subjects")
    for name in ("hemis_last_synced_at", "education_type", "subject_group", "hemis_code", "hemis_id"):
        op.drop_column("subjects", name)
    # NOT NULL qaytarish faqat HEMIS'dan kelgan kafedrasiz fanlar bo'lmasa ishlaydi
    op.alter_column("subjects", "department_id", existing_type=sa.BigInteger(), nullable=False)

    op.drop_index("ix_specialties_hemis_id", table_name="specialties")
    for name in ("hemis_last_synced_at", "locality_type", "education_type", "hemis_id"):
        op.drop_column("specialties", name)
    op.drop_index("ix_specialties_faculty_id", table_name="specialties")
    op.drop_column("specialties", "faculty_id")
    op.alter_column("specialties", "department_id", existing_type=sa.BigInteger(), nullable=False)

    op.drop_index("ix_departments_hemis_id", table_name="departments")
    for name in ("hemis_last_synced_at", "structure_type", "hemis_parent_id", "hemis_code", "hemis_id"):
        op.drop_column("departments", name)

    op.drop_column("faculties", "hemis_last_synced_at")

    op.drop_column("profiles", "terrain")
    op.drop_column("profiles", "citizenship")

    for name in (
        "staff_specialty", "decree_date", "decree_number", "contract_date",
        "contract_number", "year_of_enter", "employee_type", "employee_status",
        "total_credit", "avg_grade", "avg_gpa", "curriculum_hemis_id",
        "education_year", "student_type", "education_type", "course_level",
    ):
        op.drop_column("users", name)
    for idx, col in (
        ("ix_users_department_id", "department_id"),
        ("ix_users_specialty_id", "specialty_id"),
        ("ix_users_faculty_id", "faculty_id"),
    ):
        op.drop_index(idx, table_name="users")
        op.drop_column("users", col)

    op.execute(
        "UPDATE users SET hemis_id = hemis_employee_id "
        "WHERE hemis_employee_id IS NOT NULL AND hemis_id IS NULL"
    )
    op.drop_index("ix_users_employee_id_number", table_name="users")
    op.drop_index("ix_users_hemis_employee_id", table_name="users")
    op.drop_column("users", "employee_id_number")
    op.drop_column("users", "hemis_employee_id")
