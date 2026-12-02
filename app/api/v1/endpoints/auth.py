"""Service-authenticated SSO issuance for the Headmaster dashboard."""

import hmac
import logging

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, model_validator
from saraswati_tenant import current_school
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.deps import get_session
from app.core.config import settings
from app.core.security import create_headmaster_sso_token
from app.services.headmaster_identity import (
    find_active_headmaster,
    identity_database_is_safe,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["authentication"])


class HeadmasterSsoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=40)

    @model_validator(mode="after")
    def require_identity(self):
        if not (self.email and self.email.strip()) and not (self.phone and self.phone.strip()):
            raise ValueError("email or phone is required")
        return self


def validate_service_secret(provided: str | None, expected: str) -> bool:
    return bool(provided and expected) and hmac.compare_digest(provided, expected)


@router.post("/sso-token", summary="Issue a short-lived Headmaster SSO token")
def issue_headmaster_sso_token(
    body: HeadmasterSsoRequest,
    service_secret: str | None = Header(default=None, alias="X-Headmaster-SSO-Secret"),
    db: Session = Depends(get_session),
):
    expected_secret = settings.HEADMASTER_SSO_SERVICE_SECRET
    if not expected_secret or hmac.compare_digest(expected_secret, settings.SECRET_KEY):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Headmaster SSO is not configured",
        )
    if not validate_service_secret(service_secret, expected_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid service credentials",
        )
    if (
        settings.ALGORITHM != "HS256"
        or not settings.SECRET_KEY
        or settings.SECRET_KEY == "dev-syllabus-planner-secret"
        or not settings.HEADMASTER_SSO_ISSUER
        or not settings.HEADMASTER_SSO_AUDIENCE
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Headmaster SSO signing is not configured",
        )

    tenant_id = str(current_school().tenant_id)
    try:
        if not identity_database_is_safe(db):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Tenant-scoped read-only identity access is unavailable",
            )
        user_id = find_active_headmaster(db, tenant_id, body.email, body.phone)
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        log.error("Headmaster identity lookup failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Headmaster identity service is unavailable",
        ) from exc

    if user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No active Headmaster identity was found for this school",
        )

    token = create_headmaster_sso_token(user_id, tenant_id)
    return {
        "access_token": token,
        "token_type": "Bearer",
        "expires_in": settings.HEADMASTER_SSO_TOKEN_TTL_SECONDS,
    }
