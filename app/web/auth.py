import hashlib
import hmac
import secrets

from fastapi import Request
from sqlalchemy import select

from app.models import Staff

ITERATIONS = 240_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), ITERATIONS).hex()
    return f"pbkdf2${ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iterations, salt, digest = stored.split("$")
    except ValueError:
        return False
    check = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(iterations)).hex()
    return hmac.compare_digest(check, digest)


class LoginRequired(Exception):
    pass


class OwnerRequired(Exception):
    pass


async def current_staff(request: Request, session) -> Staff:
    staff_id = request.session.get("staff_id")
    staff = await session.get(Staff, staff_id) if staff_id else None
    if staff is None or not staff.active:
        raise LoginRequired()
    return staff


def require_owner(staff: Staff) -> None:
    if staff.role != "owner":
        raise OwnerRequired()


async def authenticate(session, login: str, password: str) -> Staff | None:
    staff = await session.scalar(select(Staff).where(Staff.login == login.strip().lower()))
    if staff and staff.active and verify_password(password, staff.password_hash):
        return staff
    return None
