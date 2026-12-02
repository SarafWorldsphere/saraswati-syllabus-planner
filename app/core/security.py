"""Bearer tokens. The role on the token is decided at login; this module only reads it."""

from datetime import datetime, timedelta, timezone
import secrets
from typing import Optional

from jose import JWTError, jwt

from app.core.config import settings

# Login uses these names. "Admin" is the same person as "School Admin".
# "Teacher" is the same person as "Faculty". Class scope is not on the token yet.
ROLE_ALIASES = {
    "Admin": "School Admin",
    "Teacher": "Faculty",
}

PLAN_WRITERS = {"School Admin", "Headmaster"}
FACULTY = {"Faculty"}
KNOWN_ROLES = PLAN_WRITERS | FACULTY


def canonical_role(role: str | None) -> str | None:
    if not role:
        return None
    cleaned = role.strip()
    return ROLE_ALIASES.get(cleaned, cleaned)


def create_access_token(role: str, user_id: str, tenant_id: str) -> str:
    """Mint a token this service can check. Login will do this later."""
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    payload = {
        "role": canonical_role(role),
        "sub": user_id,
        "tenant_id": tenant_id,
        "exp": expire,
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def create_headmaster_sso_token(user_id: str, tenant_id: str) -> str:
    now = datetime.now(timezone.utc)
    issued_at = int(now.timestamp())
    expires_at = issued_at + settings.HEADMASTER_SSO_TOKEN_TTL_SECONDS
    payload = {
        "sub": str(user_id),
        "role": "Headmaster",
        "tenant_id": str(tenant_id),
        "iss": settings.HEADMASTER_SSO_ISSUER,
        "aud": settings.HEADMASTER_SSO_AUDIENCE,
        "iat": issued_at,
        "exp": expires_at,
        "jti": secrets.token_urlsafe(18),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm="HS256")


def decode_token(token: str) -> Optional[dict]:
    try:
        claims = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
            options={"verify_aud": False},
        )
        if "aud" not in claims:
            return claims

        return jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
            audience=settings.HEADMASTER_SSO_AUDIENCE,
            issuer=settings.HEADMASTER_SSO_ISSUER,
        )
    except JWTError:
        return None
