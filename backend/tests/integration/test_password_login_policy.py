"""Kirish siyosati: parol bilan faqat administratorlar, qolganlar HEMIS orqali."""

from __future__ import annotations

import secrets

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.redis import redis_client
from app.core.security import hash_password
from app.modules.rbac.models import Role, UserRole
from app.modules.users.models import Profile, User

PASSWORD = "Str0ng!Password"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def prod_policy(monkeypatch):
    monkeypatch.setattr(settings, "PASSWORD_LOGIN_ROLES", "super_admin")
    monkeypatch.setattr(settings, "SELF_REGISTRATION_ENABLED", False)
    monkeypatch.setattr(settings, "HEMIS_PASSWORD_LOGIN_ENABLED", False)
    async for key in redis_client.scan_iter("*login*"):
        await redis_client.delete(key)
    yield


async def _make_user(role_code: str) -> str:
    email = f"policy_{role_code}_{secrets.token_hex(4)}@example.com"
    async with SessionLocal() as db:
        role_id = (
            await db.execute(select(Role.id).where(Role.code == role_code))
        ).scalar_one()
        user = User(
            email=email,
            full_name=f"Policy {role_code}",
            password_hash=hash_password(PASSWORD),
            is_active=True,
            is_verified=True,
        )
        user.profile = Profile()
        db.add(user)
        await db.flush()
        db.add(UserRole(user_id=user.id, role_id=role_id, scope_type="global"))
        await db.commit()
    return email


async def _cleanup(email: str) -> None:
    async with SessionLocal() as db:
        uid = (await db.execute(select(User.id).where(User.email == email))).scalar_one()
        await db.execute(delete(UserRole).where(UserRole.user_id == uid))
        await db.execute(delete(Profile).where(Profile.user_id == uid))
        await db.execute(delete(User).where(User.id == uid))
        await db.commit()


async def test_admin_can_login_with_password(client: AsyncClient) -> None:
    email = await _make_user("super_admin")
    try:
        r = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        assert r.status_code == 200, r.text
        assert r.json()["access_token"]
    finally:
        await _cleanup(email)


@pytest.mark.parametrize("role_code", ["student", "teacher", "dean"])
async def test_non_admin_password_login_blocked(client: AsyncClient, role_code: str) -> None:
    email = await _make_user(role_code)
    try:
        r = await client.post("/api/v1/auth/login", json={"email": email, "password": PASSWORD})
        assert r.status_code == 403, r.text
        assert "HEMIS orqali" in r.json()["detail"]
    finally:
        await _cleanup(email)


async def test_wrong_password_still_generic_401(client: AsyncClient) -> None:
    """Rol tekshiruvi paroldan keyin — noto'g'ri parolda rol fosh qilinmaydi."""
    email = await _make_user("student")
    try:
        r = await client.post("/api/v1/auth/login", json={"email": email, "password": "wrong-pass-1"})
        assert r.status_code == 401
    finally:
        await _cleanup(email)


async def test_self_registration_disabled(client: AsyncClient) -> None:
    r = await client.post(
        "/api/v1/auth/register",
        json={"email": f"reg_{secrets.token_hex(4)}@example.com", "password": PASSWORD, "full_name": "X Y"},
    )
    assert r.status_code == 403
    assert "yopilgan" in r.json()["detail"]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/v1/auth/login/hemis", {"login": "999999999", "password": "password"}),
        ("/api/v1/auth/login/hemis-tutor", {"login": "admin", "password": "x", "recaptcha": "abc"}),
    ],
)
async def test_hemis_password_proxy_disabled(client: AsyncClient, path: str, body: dict) -> None:
    """Pentest'dagi aynan shu so'rovlar — endi umuman HEMIS'ga yuborilmaydi."""
    r = await client.post(path, json=body)
    assert r.status_code == 403
    assert "OAuth" in r.json()["detail"]
