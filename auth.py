"""Partner credentials and JWT access tokens for ingest APIs."""

from __future__ import annotations

import json
import os
import secrets as std_secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import HTTPException, status

JWT_ALGORITHM = "HS256"
INGEST_SCOPE = "acmesales-touch:ingest"


def _parse_utc_dt(raw: str) -> datetime:
    s = (raw or "").strip()
    if not s:
        raise ValueError("empty datetime")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _seconds(n: int) -> timedelta:
    return timedelta(seconds=int(n))


@dataclass(frozen=True)
class PartnerCredential:
    client_secret: str
    expires_at: datetime | None  # None = no expiry (no rotation required)


@dataclass(frozen=True)
class PartnerStore:
    partners: dict[str, PartnerCredential]
    grace_seconds: int

    def verify(self, client_id: str, client_secret: str) -> None:
        cid = (client_id or "").strip()
        secret = (client_secret or "").strip()
        if not cid or not secret:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid client_id or client_secret.",
            )

        cred = self.partners.get(cid)
        if cred is None or not std_secrets.compare_digest(secret, cred.client_secret):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid client_id or client_secret.",
            )

        if cred.expires_at is not None:
            now = datetime.now(timezone.utc)
            if now > (cred.expires_at + _seconds(self.grace_seconds)):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Partner credentials expired. Request new credentials from the platform team.",
                )


def load_partner_store() -> PartnerStore:
    raw = os.environ.get("PARTNER_CREDENTIALS_JSON", "").strip()
    if not raw:
        raise RuntimeError("PARTNER_CREDENTIALS_JSON must be set")

    try:
        mapping = json.loads(raw)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError("PARTNER_CREDENTIALS_JSON must be valid JSON") from e

    if not isinstance(mapping, dict) or not mapping:
        raise RuntimeError(
            "PARTNER_CREDENTIALS_JSON must be a non-empty object: "
            '{ "client_id": { "client_secret": "..." } } '
            '(optional "expires_at": "<UTC ISO>" only if you want credential expiry)'
        )

    partners: dict[str, PartnerCredential] = {}
    for client_id, entry in mapping.items():
        if not isinstance(client_id, str) or not client_id.strip():
            raise RuntimeError("PARTNER_CREDENTIALS_JSON keys must be non-empty client_id strings")
        if not isinstance(entry, dict):
            raise RuntimeError(f"PARTNER_CREDENTIALS_JSON['{client_id}'] must be an object")
        secret = entry.get("client_secret")
        expires_raw = entry.get("expires_at")
        if not isinstance(secret, str) or not secret.strip():
            raise RuntimeError(f"PARTNER_CREDENTIALS_JSON['{client_id}'].client_secret must be a non-empty string")
        expires_at: datetime | None = None
        if expires_raw is not None and str(expires_raw).strip():
            if not isinstance(expires_raw, str):
                raise RuntimeError(f"PARTNER_CREDENTIALS_JSON['{client_id}'].expires_at must be a datetime string")
            try:
                expires_at = _parse_utc_dt(expires_raw)
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(f"Invalid expires_at for client_id '{client_id}'") from e
        partners[client_id.strip()] = PartnerCredential(client_secret=secret, expires_at=expires_at)

    grace = int(os.environ.get("PARTNER_CREDENTIAL_GRACE_SECONDS", "300") or "300")
    if grace < 0 or grace > 86400:
        raise RuntimeError("PARTNER_CREDENTIAL_GRACE_SECONDS must be between 0 and 86400")

    return PartnerStore(partners=partners, grace_seconds=grace)


def jwt_secret() -> str:
    secret = (os.environ.get("JWT_SECRET") or "").strip()
    if len(secret) < 32:
        raise RuntimeError("JWT_SECRET must be set and at least 32 characters")
    return secret


def jwt_access_token_expire_seconds() -> int:
    raw = (os.environ.get("JWT_ACCESS_TOKEN_EXPIRE_SECONDS") or "3600").strip()
    try:
        seconds = int(raw)
    except ValueError as e:
        raise RuntimeError("JWT_ACCESS_TOKEN_EXPIRE_SECONDS must be an integer") from e
    if seconds < 60 or seconds > 86400:
        raise RuntimeError("JWT_ACCESS_TOKEN_EXPIRE_SECONDS must be between 60 and 86400")
    return seconds


def issue_access_token(client_id: str) -> tuple[str, int]:
    expire_seconds = jwt_access_token_expire_seconds()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": client_id,
        "scope": INGEST_SCOPE,
        "iat": int(now.timestamp()),
        "exp": int((now + _seconds(expire_seconds)).timestamp()),
    }
    token = jwt.encode(payload, jwt_secret(), algorithm=JWT_ALGORITHM)
    return token, expire_seconds


def verify_bearer_token(authorization: str | None) -> str:
    raw = (authorization or "").strip()
    if not raw.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization header. Use: Authorization: Bearer <access_token>",
        )
    token = raw[7:].strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization header. Use: Authorization: Bearer <access_token>",
        )

    try:
        payload = jwt.decode(token, jwt_secret(), algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Access token expired.") from None
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid access token.") from None

    client_id = payload.get("sub")
    if not isinstance(client_id, str) or not client_id.strip():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid access token.")

    if payload.get("scope") != INGEST_SCOPE:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid access token.")

    return client_id
