"""Tenant-scoped lookup for the Headmaster SSO issuer."""

import re

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session


IDENTITY_LOOKUP = text(
    """
    SELECT u.user_id, u.tenant_id
    FROM users_masters AS u
    JOIN roles AS r
      ON r.tenant_id = u.tenant_id
     AND r.role_id = u.role_id
    WHERE u.tenant_id = :tenant_id
      AND r.role_name = 'Headmaster'
      AND u.is_active IS TRUE
      AND u.record_status = 'Active'
      AND (
        (:email IS NOT NULL AND LOWER(u.email_id) = :email)
        OR (
          :has_phone
          AND REGEXP_REPLACE(COALESCE(u.mobile_no, ''), '[^0-9+]', '', 'g')
              IN :phone_values
        )
      )
    LIMIT 2
    """
).bindparams(bindparam("phone_values", expanding=True))

IDENTITY_DB_ROLE_CHECK = text(
    """
    SELECT rolsuper, rolbypassrls
    FROM pg_roles
    WHERE rolname = current_user
    """
)

IDENTITY_TABLE_POLICY_CHECK = text(
    """
    SELECT COUNT(*) = 2
       AND BOOL_AND(
         c.relrowsecurity
         AND c.relforcerowsecurity
         AND EXISTS (
           SELECT 1
           FROM pg_policy p
           WHERE p.polrelid = c.oid
             AND p.polname = 'tenant_isolation'
         )
       )
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public'
      AND c.relname IN ('users_masters', 'roles')
    """
)

IDENTITY_PRIVILEGE_CHECK = text(
    """
    SELECT
      has_table_privilege(current_user, 'public.users_masters', 'SELECT')
      AND has_table_privilege(current_user, 'public.roles', 'SELECT')
      AND NOT has_table_privilege(current_user, 'public.users_masters', 'INSERT')
      AND NOT has_table_privilege(current_user, 'public.users_masters', 'UPDATE')
      AND NOT has_table_privilege(current_user, 'public.users_masters', 'DELETE')
      AND NOT has_table_privilege(current_user, 'public.users_masters', 'TRUNCATE')
      AND NOT has_table_privilege(current_user, 'public.users_masters', 'TRIGGER')
      AND NOT has_table_privilege(current_user, 'public.roles', 'INSERT')
      AND NOT has_table_privilege(current_user, 'public.roles', 'UPDATE')
      AND NOT has_table_privilege(current_user, 'public.roles', 'DELETE')
      AND NOT has_table_privilege(current_user, 'public.roles', 'TRUNCATE')
      AND NOT has_table_privilege(current_user, 'public.roles', 'TRIGGER')
    """
)


def identity_database_is_safe(db: Session) -> bool:
    role = db.execute(IDENTITY_DB_ROLE_CHECK).one_or_none()
    if role is None or role.rolsuper or role.rolbypassrls:
        return False
    policies_active = db.execute(IDENTITY_TABLE_POLICY_CHECK).scalar()
    read_only = db.execute(IDENTITY_PRIVILEGE_CHECK).scalar()
    return bool(policies_active and read_only)


def phone_lookup_values(phone: str | None) -> list[str]:
    cleaned = re.sub(r"[\s\-().]", "", phone or "")
    if not cleaned:
        return []

    values = [cleaned]
    if len(cleaned) == 10:
        values.append(f"+91{cleaned}")
    if cleaned.startswith("91") and len(cleaned) == 12:
        values.append(cleaned[2:])
    if cleaned.startswith("+91") and len(cleaned) == 13:
        values.append(cleaned[3:])
    return list(dict.fromkeys(values))


def find_active_headmaster(
    db: Session,
    tenant_id: str,
    email: str | None,
    phone: str | None,
) -> str | None:
    normalized_email = email.strip().lower() if email and email.strip() else None
    phone_values = phone_lookup_values(phone)
    rows = (
        db.execute(
            IDENTITY_LOOKUP,
            {
                "tenant_id": str(tenant_id),
                "email": normalized_email,
                "has_phone": bool(phone_values),
                "phone_values": phone_values,
            },
        )
        .mappings()
        .all()
    )
    if len(rows) != 1:
        return None
    return str(rows[0]["user_id"])
