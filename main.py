"""
ACMESALES ingest API for Cloud Run.

- Partner calls POST /v1/auth/token with client_id + client_secret to obtain a JWT.
- Partner calls an ingest endpoint with Authorization: Bearer <access_token>:
    POST /v1/acmesales-touch             -> GCS_INGEST_PREFIX  (ACMESALES touch / eval data)
    POST /v1/pjp-productive-calls  -> GCS_PJP_PREFIX     (PJP productive calls, daily file)
- Body is stored under gs://<GCS_INGEST_BUCKET>/<prefix>/YYYY/MM/DD/<ingest_id>[.<ext>]
  (with Idempotency-Key: path omits format-specific extension so retries keep the same object name)
- Both feeds share the same bucket and the same partner credentials / JWT scope; only the
  prefix differs, so each feed can have its own GCS Object Finalize notification and
  downstream processing Cloud Function.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated

from dotenv import load_dotenv
from fastapi import FastAPI, File, Header, HTTPException, Request, Response, UploadFile, status
from google.cloud import storage
from google.oauth2 import service_account
from pydantic import BaseModel, Field

from auth import PartnerStore, issue_access_token, load_partner_store, verify_bearer_token

_SAFE_INGEST_ID = re.compile(r"^[a-zA-Z0-9._-]{1,128}$")

# Load env for local dev (Cloud Run uses service env vars)
load_dotenv()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _require_config()
    _storage_client()  # fail fast if env-based GCP credentials are misconfigured
    yield


app = FastAPI(title="ACMESALES ingest", version="1.2.0", lifespan=_lifespan)

_BUCKET = os.environ.get("GCS_INGEST_BUCKET", "")
_PREFIX = os.environ.get("GCS_INGEST_PREFIX", "chanakya/acmesales_touch").strip("/")
_PJP_PREFIX = os.environ.get("GCS_PJP_PREFIX", "chanakya-pjp-dev").strip("/")
_PARTNER_STORE: PartnerStore | None = None
_STORAGE_CLIENT: storage.Client | None = None


def _storage_client() -> storage.Client:
    """
    GCS auth (first match wins):
    1. GOOGLE_APPLICATION_CREDENTIALS_JSON_B64 — base64 of the service account JSON (safe for .env / secrets).
    2. GOOGLE_APPLICATION_CREDENTIALS_JSON — raw JSON string (minified; awkward in .env).
    3. Default Application Credentials — GOOGLE_APPLICATION_CREDENTIALS file path, gcloud ADC, or Cloud Run metadata.

    Optional: GOOGLE_CLOUD_PROJECT or GCP_PROJECT if JSON omits project_id (rare).
    """
    global _STORAGE_CLIENT
    if _STORAGE_CLIENT is not None:
        return _STORAGE_CLIENT

    b64 = (os.environ.get("GOOGLE_APPLICATION_CREDENTIALS_JSON_B64") or "").strip()
    raw = (os.environ.get("GOOGLE_APPLICATION_CREDENTIALS_JSON") or "").strip()

    if b64:
        try:
            decoded = base64.b64decode(b64, validate=True)
            info = json.loads(decoded.decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            raise RuntimeError("GOOGLE_APPLICATION_CREDENTIALS_JSON_B64 must be valid base64 of JSON") from e
    elif raw:
        try:
            info = json.loads(raw)
        except Exception as e:  # noqa: BLE001
            raise RuntimeError("GOOGLE_APPLICATION_CREDENTIALS_JSON must be valid JSON") from e
    else:
        _STORAGE_CLIENT = storage.Client()
        return _STORAGE_CLIENT

    if not isinstance(info, dict) or info.get("type") != "service_account":
        raise RuntimeError("Credentials JSON must be a service account key (type: service_account)")

    creds = service_account.Credentials.from_service_account_info(info)
    project = (
        info.get("project_id")
        or (os.environ.get("GOOGLE_CLOUD_PROJECT") or "").strip()
        or (os.environ.get("GCP_PROJECT") or "").strip()
        or None
    )
    _STORAGE_CLIENT = storage.Client(credentials=creds, project=project)
    return _STORAGE_CLIENT


def _require_config() -> None:
    global _PARTNER_STORE
    from auth import jwt_secret  # noqa: PLC0415 — load after dotenv

    jwt_secret()
    _PARTNER_STORE = load_partner_store()


def _safe_segment(raw: str) -> str:
    if _SAFE_INGEST_ID.match(raw):
        return raw
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def _object_name(prefix: str, ingest_id: str, content_type: str | None, *, idempotent: bool) -> str:
    now = datetime.now(timezone.utc)
    y, m, d = now.year, f"{now.month:02d}", f"{now.day:02d}"
    safe = _safe_segment(ingest_id)
    base = f"{prefix}/{y}/{m}/{d}/{safe}"
    # Idempotency-Key must pin one object name regardless of Content-Type (JSON vs CSV retry, etc.).
    if idempotent:
        return base
    ct = (content_type or "").lower()
    if "csv" in ct:
        return f"{base}.csv"
    if "ndjson" in ct or "x-ndjson" in ct:
        return f"{base}.ndjson"
    return f"{base}.json"


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "Bearer"
    expires_in: int = Field(description="Access token lifetime in seconds.")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


def _require_grant_type(raw: object) -> str:
    if raw is None or not str(raw).strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="grant_type is required. Use client_credentials.",
        )
    grant_type = str(raw).strip()
    if grant_type != "client_credentials":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported grant_type. Use client_credentials.",
        )
    return grant_type


async def _parse_token_credentials(request: Request) -> tuple[str, str]:
    ct = (request.headers.get("content-type") or "").lower()
    if "application/json" in ct:
        try:
            data = await request.json()
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON body.") from e
        if not isinstance(data, dict):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON body.")
        client_id = str(data.get("client_id") or "").strip()
        client_secret = str(data.get("client_secret") or "").strip()
        grant_type = _require_grant_type(data.get("grant_type"))
    elif "application/x-www-form-urlencoded" in ct or "multipart/form-data" in ct:
        form = await request.form()
        client_id = str(form.get("client_id") or "").strip()
        client_secret = str(form.get("client_secret") or "").strip()
        grant_type = _require_grant_type(form.get("grant_type"))
    else:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=(
                "Content-Type must be application/x-www-form-urlencoded, "
                "multipart/form-data, or application/json."
            ),
        )

    if not client_id or not client_secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="client_id and client_secret are required.",
        )
    return client_id, client_secret


@app.post("/v1/auth/token", response_model=TokenResponse)
async def issue_token(request: Request) -> TokenResponse:
    """
    Exchange long-lived partner credentials for a short-lived JWT access token.
    Use the token on ingest calls: Authorization: Bearer <access_token>
    """
    if _PARTNER_STORE is None:
        _require_config()
    client_id, client_secret = await _parse_token_credentials(request)
    _PARTNER_STORE.verify(client_id, client_secret)
    access_token, expires_in = issue_access_token(client_id)
    return TokenResponse(access_token=access_token, expires_in=expires_in)


async def _read_body_from_request(request: Request, file: UploadFile | None) -> tuple[bytes, str | None]:
    """
    Supports either:
    - multipart/form-data with a single field `file`
    - raw body (JSON/CSV/NDJSON/etc)
    """
    if file is not None:
        data = await file.read()
        ct = file.content_type or "application/octet-stream"
        return data, ct

    # Starlette parses the body as a form for both multipart/form-data and
    # application/x-www-form-urlencoded, which consumes the stream before we get here.
    # request.body() would then raise RuntimeError("Stream consumed") -> 500, so both
    # cases need a clean error instead. The original bytes are unrecoverable either way.
    req_ct = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in req_ct:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Multipart request missing `file` upload. Please attach a file in the `file` field.",
        )
    if "application/x-www-form-urlencoded" in req_ct:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=(
                "application/x-www-form-urlencoded is not accepted for ingest. Either send the "
                "file as multipart/form-data with a `file` field, or send the raw bytes with a "
                "matching Content-Type (application/json, text/csv, application/x-ndjson). "
                "Some HTTP clients set this Content-Type by default when a body is posted "
                "without one -- set it explicitly."
            ),
        )

    data = await request.body()
    ct = request.headers.get("content-type")
    return data, ct


async def _ingest_to_gcs(
    request: Request,
    response: Response,
    authorization: Annotated[str | None, Header()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    file: UploadFile | None = File(default=None),
    *,
    prefix: str,
) -> dict[str, str]:
    """
    Accept either a multipart file upload (field name `file`) or a raw body (JSON/CSV/NDJSON).
    Store in GCS under `prefix`; downstream pipeline triggered by bucket notification.
    Requires Authorization: Bearer <access_token> from POST /v1/auth/token.
    """
    if not _BUCKET:
        raise RuntimeError("GCS_INGEST_BUCKET must be set")
    if not prefix:
        raise RuntimeError("Ingest prefix must be set")

    verify_bearer_token(authorization)

    body, ct = await _read_body_from_request(request, file)
    if not body:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Empty body.")

    raw_idem = (idempotency_key or "").strip()
    if raw_idem:
        ingest_id = raw_idem
        idempotent = True
    else:
        ingest_id = str(uuid.uuid4())
        idempotent = False

    object_name = _object_name(prefix, ingest_id, ct, idempotent=idempotent)

    client = _storage_client()
    blob = client.bucket(_BUCKET).blob(object_name)
    blob.upload_from_string(
        body,
        content_type=ct or "application/octet-stream",
    )

    gs_uri = f"gs://{_BUCKET}/{object_name}"
    response.headers["Location"] = gs_uri
    return {
        "ingest_id": ingest_id,
        "gcs_uri": gs_uri,
        "bucket": _BUCKET,
        "object": object_name,
    }


@app.post("/v1/acmesales-touch")
async def ingest_acmesales_touch(
    request: Request,
    response: Response,
    authorization: Annotated[str | None, Header()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    file: UploadFile | None = File(default=None),
) -> dict[str, str]:
    return await _ingest_to_gcs(
        request, response, authorization, idempotency_key, file, prefix=_PREFIX
    )


@app.post("/v1/pjp-productive-calls")
async def ingest_pjp_productive_calls(
    request: Request,
    response: Response,
    authorization: Annotated[str | None, Header()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    file: UploadFile | None = File(default=None),
) -> dict[str, str]:
    """
    Daily PJP productive-calls drop. Same auth, body handling and idempotency semantics as
    /v1/acmesales-touch; lands in the GCS_PJP_PREFIX folder of the same bucket.
    """
    return await _ingest_to_gcs(
        request, response, authorization, idempotency_key, file, prefix=_PJP_PREFIX
    )
