import re
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from jose import jwt
from pydantic import ValidationError
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from app.api.v1.endpoints import auth as auth_endpoint
from app.api.v1.endpoints.auth import (
    HeadmasterSsoRequest,
    validate_service_secret,
)
from app.core import security
from app.services.headmaster_identity import (
    IDENTITY_PRIVILEGE_CHECK,
    find_active_headmaster,
    identity_database_is_safe,
)


class SafetyResult:
    def __init__(self, value):
        self.value = value

    def one_or_none(self):
        return self.value

    def scalar(self):
        return self.value


class SafetySession:
    def __init__(self, superuser=False, bypass=False, policies=True, privileges=True):
        self.values = [
            SimpleNamespace(rolsuper=superuser, rolbypassrls=bypass),
            policies,
            privileges,
        ]

    def execute(self, _statement):
        return SafetyResult(self.values.pop(0))


class HeadmasterSsoTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")

        @event.listens_for(self.engine, "connect")
        def add_regexp_replace(dbapi_connection, _):
            dbapi_connection.create_function(
                "REGEXP_REPLACE",
                4,
                lambda value, pattern, replacement, _flags: re.sub(
                    pattern, replacement, value or ""
                ),
            )

        with self.engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE roles (
                    role_id INTEGER,
                    tenant_id TEXT,
                    role_name TEXT
                )
            """))
            conn.execute(text("""
                CREATE TABLE users_masters (
                    user_id INTEGER,
                    tenant_id TEXT,
                    role_id INTEGER,
                    email_id TEXT,
                    mobile_no TEXT,
                    is_active BOOLEAN,
                    record_status TEXT
                )
            """))
            conn.execute(text("""
                INSERT INTO roles VALUES
                (1, 'tenant-a', 'Headmaster'),
                (2, 'tenant-a', 'School Admin'),
                (3, 'tenant-b', 'Headmaster')
            """))
            conn.execute(text("""
                INSERT INTO users_masters VALUES
                (101, 'tenant-a', 1, 'hm@example.test', '9876543210', 1, 'Active'),
                (102, 'tenant-a', 2, 'admin@example.test', '9876543211', 1, 'Active'),
                (103, 'tenant-b', 3, 'other-school@example.test', '9876543212', 1, 'Active'),
                (104, 'tenant-a', 1, 'inactive@example.test', '9876543213', 0, 'Active'),
                (105, 'tenant-a', 1, 'suspended@example.test', '9876543214', 1, 'Inactive')
            """))
        self.db = Session(self.engine)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_valid_headmaster_is_resolved_for_current_tenant(self):
        user_id = find_active_headmaster(
            self.db, "tenant-a", " HM@example.test ", None
        )
        self.assertEqual(user_id, "101")

    def test_ambiguous_active_headmaster_matches_are_rejected(self):
        with self.engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO users_masters VALUES
                (106, 'tenant-a', 1, 'hm@example.test', '9876543215', 1, 'Active')
            """))

        self.assertIsNone(
            find_active_headmaster(self.db, "tenant-a", "hm@example.test", None)
        )

    def test_wrong_role_wrong_tenant_and_inactive_accounts_are_refused(self):
        cases = (
            ("tenant-a", "admin@example.test"),
            ("tenant-a", "other-school@example.test"),
            ("tenant-a", "inactive@example.test"),
            ("tenant-a", "suspended@example.test"),
        )
        for tenant_id, email in cases:
            with self.subTest(tenant_id=tenant_id, email=email):
                self.assertIsNone(
                    find_active_headmaster(self.db, tenant_id, email, None)
                )

    def test_phone_lookup_accepts_known_number_formats(self):
        self.assertEqual(
            find_active_headmaster(self.db, "tenant-a", None, "+91 98765-43210"),
            "101",
        )

    def test_request_rejects_browser_supplied_identity_authority(self):
        with self.assertRaises(ValidationError):
            HeadmasterSsoRequest(
                email="hm@example.test",
                tenant_id="attacker-selected-tenant",
            )
        with self.assertRaises(ValidationError):
            HeadmasterSsoRequest(email="hm@example.test", role="Headmaster")
        with self.assertRaises(ValidationError):
            HeadmasterSsoRequest()

    def test_identity_database_requires_rls_non_bypass_and_safe_privileges(self):
        self.assertTrue(identity_database_is_safe(SafetySession()))
        self.assertFalse(identity_database_is_safe(SafetySession(superuser=True)))
        self.assertFalse(identity_database_is_safe(SafetySession(bypass=True)))
        self.assertFalse(identity_database_is_safe(SafetySession(policies=False)))
        self.assertFalse(identity_database_is_safe(SafetySession(privileges=False)))

    def test_tenant_kit_write_grants_are_not_part_of_the_safety_gate(self):
        for privilege in ("INSERT", "UPDATE", "DELETE"):
            self.assertNotIn(f"'{privilege}'", IDENTITY_PRIVILEGE_CHECK.text)
        self.assertIn("'SELECT'", IDENTITY_PRIVILEGE_CHECK.text)
        self.assertIn("'TRUNCATE'", IDENTITY_PRIVILEGE_CHECK.text)
        self.assertIn("'TRIGGER'", IDENTITY_PRIVILEGE_CHECK.text)

    def test_service_credential_is_required_and_compared(self):
        self.assertTrue(validate_service_secret("shared", "shared"))
        self.assertFalse(validate_service_secret(None, "shared"))
        self.assertFalse(validate_service_secret("wrong", "shared"))
        self.assertFalse(validate_service_secret("shared", ""))

    def test_endpoint_issues_token_only_after_service_and_identity_checks(self):
        body = HeadmasterSsoRequest(email="hm@example.test")
        db = object()
        with patch.object(auth_endpoint.settings, "HEADMASTER_SSO_SERVICE_SECRET", "service-secret"), \
             patch.object(auth_endpoint.settings, "SECRET_KEY", "unit-test-key"), \
             patch.object(auth_endpoint.settings, "ALGORITHM", "HS256"), \
             patch.object(auth_endpoint, "current_school", return_value=SimpleNamespace(tenant_id="tenant-a")), \
             patch.object(auth_endpoint, "identity_database_is_safe", return_value=True), \
             patch.object(auth_endpoint, "find_active_headmaster", return_value="101"):
            result = auth_endpoint.issue_headmaster_sso_token(body, "service-secret", db)

        claims = jwt.decode(
            result["access_token"],
            "unit-test-key",
            algorithms=["HS256"],
            issuer="saraswati-syllabus-planner",
            audience="sgs-headmaster",
        )
        self.assertEqual(claims["sub"], "101")
        self.assertEqual(claims["tenant_id"], "tenant-a")
        self.assertEqual(result["expires_in"], 120)

    def test_endpoint_rejects_missing_or_invalid_service_credentials(self):
        body = HeadmasterSsoRequest(email="hm@example.test")
        with patch.object(auth_endpoint.settings, "HEADMASTER_SSO_SERVICE_SECRET", "service-secret"):
            for supplied in (None, "wrong"):
                with self.subTest(supplied=supplied):
                    with self.assertRaises(HTTPException) as raised:
                        auth_endpoint.issue_headmaster_sso_token(body, supplied, object())
                    self.assertEqual(raised.exception.status_code, 401)

    def test_sso_token_has_short_lived_required_claims(self):
        with patch.object(security.settings, "SECRET_KEY", "unit-test-key"), \
             patch.object(security.settings, "HEADMASTER_SSO_ISSUER", "planner-test"), \
             patch.object(security.settings, "HEADMASTER_SSO_AUDIENCE", "headmaster-test"), \
             patch.object(security.settings, "HEADMASTER_SSO_TOKEN_TTL_SECONDS", 120):
            token = security.create_headmaster_sso_token("101", "tenant-a")

        claims = jwt.decode(
            token,
            "unit-test-key",
            algorithms=["HS256"],
            issuer="planner-test",
            audience="headmaster-test",
        )
        self.assertEqual(claims["sub"], "101")
        self.assertEqual(claims["tenant_id"], "tenant-a")
        self.assertEqual(claims["role"], "Headmaster")
        self.assertTrue(claims["jti"])
        self.assertEqual(claims["exp"] - claims["iat"], 120)

    def test_decode_token_accepts_sso_and_ordinary_planner_tokens(self):
        with patch.object(security.settings, "SECRET_KEY", "unit-test-key"), \
             patch.object(security.settings, "HEADMASTER_SSO_ISSUER", "planner-test"), \
             patch.object(security.settings, "HEADMASTER_SSO_AUDIENCE", "headmaster-test"), \
             patch.object(security.settings, "ALGORITHM", "HS256"):
            sso_token = security.create_headmaster_sso_token("101", "tenant-a")
            sso_claims = security.decode_token(sso_token)
            self.assertEqual(sso_claims["sub"], "101")
            self.assertEqual(sso_claims["aud"], "headmaster-test")
            self.assertEqual(sso_claims["iss"], "planner-test")

            ordinary_token = security.create_access_token(
                "Faculty", "teacher-1", "tenant-a"
            )
            ordinary_claims = security.decode_token(ordinary_token)
            self.assertEqual(ordinary_claims["sub"], "teacher-1")
            self.assertEqual(ordinary_claims["role"], "Faculty")
            self.assertNotIn("aud", ordinary_claims)

    def test_decode_token_rejects_bad_signature_expiry_algorithm_and_audience(self):
        with patch.object(security.settings, "SECRET_KEY", "unit-test-key"), \
             patch.object(security.settings, "HEADMASTER_SSO_ISSUER", "planner-test"), \
             patch.object(security.settings, "HEADMASTER_SSO_AUDIENCE", "headmaster-test"), \
             patch.object(security.settings, "ALGORITHM", "HS256"):
            now = int(datetime.now(timezone.utc).timestamp())
            valid_payload = {
                "sub": "101",
                "role": "Headmaster",
                "tenant_id": "tenant-a",
                "iss": "planner-test",
                "aud": "headmaster-test",
                "iat": now,
                "exp": now + 60,
            }
            invalid_tokens = (
                jwt.encode(valid_payload, "wrong-key", algorithm="HS256"),
                jwt.encode({**valid_payload, "exp": now - 1}, "unit-test-key", algorithm="HS256"),
                jwt.encode(valid_payload, "unit-test-key", algorithm="HS384"),
                jwt.encode({**valid_payload, "aud": "wrong-audience"}, "unit-test-key", algorithm="HS256"),
                jwt.encode({**valid_payload, "iss": "wrong-issuer"}, "unit-test-key", algorithm="HS256"),
            )

            for token in invalid_tokens:
                with self.subTest(token=token):
                    self.assertIsNone(security.decode_token(token))


if __name__ == "__main__":
    unittest.main()
