# ACMESALES ingest API — usage (plain language)

> **QA:** See **[QA_TESTING.md](QA_TESTING.md)** for end-to-end test cases, environments, and sign-off checklist.

**Auth model:** You receive long-lived **client_id** + **client_secret** (no scheduled expiry unless the platform sets one). You exchange them for a short-lived **JWT** and send that JWT on each ingest call. You do **not** send the client secret on ingest requests.

Base URL depends on the environment:

| Environment | Base URL |
|-------------|----------|
| Local | `http://127.0.0.1:8000` |
| Dev | `https://api.example.com` |
| UAT | `https://api.example.com` |

**Ingest endpoints:** one token works for both. They behave identically — only the destination folder differs.

| Endpoint | Data | GCS folder |
|----------|------|------------|
| `POST /v1/acmesales-touch` | ACMESALES touch / eval data | `chanakya-eval-dev/` |
| `POST /v1/pjp-productive-calls` | PJP productive calls (daily file) | `chanakya-pjp-dev/` |

---

## Flow (two steps)

```mermaid
sequenceDiagram
    participant Partner
    participant API
    participant GCS

    Partner->>API: POST /v1/auth/token (client_id, client_secret)
    API-->>Partner: access_token (JWT), expires_in
    Partner->>API: POST /v1/acmesales-touch OR /v1/pjp-productive-calls (Bearer, body)
    API->>GCS: upload object to that feed's folder
    API-->>Partner: ingest_id, gcs_uri, ...
```

1. **Get token** — `POST /v1/auth/token`
2. **Upload data** — `POST /v1/acmesales-touch` or `POST /v1/pjp-productive-calls` with `Authorization: Bearer <access_token>`

Refresh the token when it expires (default 1 hour) by calling step 1 again.

---

## `GET /healthz`

| | |
|--|--|
| **Parameters** | None |
| **200** | `{"status": "ok"}` |

Liveness only; does not check GCS or credentials.

---

## `POST /v1/auth/token`

Exchange **client_id** + **client_secret** for a JWT.

### Request

**Content-Type:** `application/json` **or** `application/x-www-form-urlencoded`

| Field | Required | Description |
|--------|----------|-------------|
| `client_id` | Yes | Partner id issued by the platform |
| `client_secret` | Yes | Secret paired with that client_id |
| `grant_type` | Yes | Must be `client_credentials` |

**JSON example:**

```json
{
  "client_id": "your-partner-id",
  "client_secret": "your-long-lived-secret"
}
```

**Form example:** `grant_type=client_credentials&client_id=...&client_secret=...`

### Success (200)

```json
{
  "access_token": "<jwt>",
  "token_type": "Bearer",
  "expires_in": 3600
}
```

| Field | Meaning |
|--------|---------|
| `access_token` | JWT to send on ingest (see below) |
| `token_type` | Always `Bearer` |
| `expires_in` | Seconds until the JWT expires |

### Errors

| Code | Typical cause |
|------|----------------|
| **400** | Missing `client_id` / `client_secret`, or wrong `grant_type` |
| **401** | Wrong credentials, or credentials past optional `expires_at` (+ grace) if configured |
| **415** | Wrong `Content-Type` (JSON and form-urlencoded are supported) |

---

## `POST /v1/acmesales-touch` and `POST /v1/pjp-productive-calls`

Upload a payload to GCS. **Both endpoints take exactly the same headers, body formats, responses and error codes** — described once below. The only difference is the folder the object lands in:

| Endpoint | Object path |
|----------|-------------|
| `/v1/acmesales-touch` | `chanakya-eval-dev/{YYYY}/{MM}/{DD}/{ingest_id}` |
| `/v1/pjp-productive-calls` | `chanakya-pjp-dev/{YYYY}/{MM}/{DD}/{ingest_id}` |

### Header: `Authorization` (required)

```
Authorization: Bearer <access_token>
```

Use the `access_token` from `POST /v1/auth/token`. Do not send `client_secret` here.

| Problem | Response |
|---------|----------|
| Missing / not `Bearer` | **401** |
| Expired JWT | **401** “Access token expired.” |
| Invalid JWT | **401** “Invalid access token.” |

### Header: `Idempotency-Key` (optional)

| If set | If omitted |
|--------|------------|
| Retries with the same key overwrite the same GCS object; value is returned as `ingest_id` | New UUID as `ingest_id` each call |

### Request body

**Either:**

1. **Multipart** — field name **`file`** with the bytes, **or**
2. **Raw body** — bytes directly, with correct **`Content-Type`**

| Situation | Response |
|-----------|----------|
| Empty body | **400** |
| Multipart without a `file` field | **400** |
| `Content-Type: application/x-www-form-urlencoded` | **415** — not accepted for ingest |
| No `Content-Type` at all | **200**, stored with the `.json` default extension |

> Set `Content-Type` explicitly. Several HTTP clients (Python's `urllib`, some integration platforms) fall back to `application/x-www-form-urlencoded` when you post a body without one, and that is rejected with **415** — the form parser consumes the body before it can be stored.

### Success (200)

```json
{
  "ingest_id": "...",
  "gcs_uri": "gs://bucket/path/...",
  "bucket": "...",
  "object": "..."
}
```

Response header **`Location`** matches `gcs_uri`.

**GCS object path:** `{prefix}/{YYYY}/{MM}/{DD}/{ingest_id}.json` (or `.csv` / `.ndjson` by file type), where `{prefix}` is the folder for the endpoint you called. With **`Idempotency-Key`**, the path has **no extension** so retries overwrite the same object.

### Daily drops (PJP)

**Expected file** — the API does **not** validate any of this. It accepts any non-empty body and stores it byte-for-byte. This is what the pipeline is built around, not a filter:

| Property | Expected |
|----------|----------|
| Source | Salesforce **Visit Data** export |
| Filename | `Visit Data-24_8_2026.csv` (`D_M_YYYY`, not zero-padded) |
| Format | CSV, UTF-8, **no BOM**, CRLF line endings, every field quoted |
| Columns (8) | `_`, `Id`, `Account_Name__c`, `Dealer_Code__c`, `ActualVisitEndTime`, `Responsible_Name__c`, `ResponsibleEmail__c`, `Responsible_Role__c` |
| Volume | ~5,500 rows / ~1 MB per day |
| Date format in `ActualVisitEndTime` | `24/08/2026, 11:38 am` (DD/MM/YYYY) |

Send it as `Content-Type: text/csv` (raw body) or as a multipart `file` field. A ~1 MB file is well within limits; both paths were verified byte-exact.

**Object naming.** The date folders come from the **server's UTC date at upload time**, so a daily job needs no path handling. For a once-a-day file use a date-stamped `Idempotency-Key`, so a re-run of the same day's job overwrites that day's object instead of creating a second one:

```
Idempotency-Key: visit-data-2026-08-24
```

→ `gs://sales-ml-bucket/chanakya-pjp-dev/2026/08/26/visit-data-2026-08-24`

Two things worth knowing about that example:

1. **Keep the key free of spaces.** Only `A-Z a-z 0-9 . _ -` survive into the object name; anything else makes the whole key hash to an opaque 40-character SHA-256 prefix. Passing the filename as-is gives `Visit Data-24_8_2026.csv` → `68485156391e43a8…` — still stable and still idempotent, just unreadable in the bucket. `Visit_Data-24_8_2026.csv` (underscore) is kept verbatim.
2. **The folder date is the upload date, not the data date.** A file of 24/08 data uploaded on 26/08 lands under `2026/08/26/`. If downstream needs to partition by data date, put that date in the `Idempotency-Key` (as above) — it is returned as `ingest_id` and is the only place the data date survives.

The same key on the two endpoints does **not** collide — the folders differ.

---

## Platform configuration (ops)

| Variable | Purpose |
|----------|---------|
| `JWT_SECRET` | Signs JWTs (min 32 characters; store in Secret Manager) |
| `JWT_ACCESS_TOKEN_EXPIRE_SECONDS` | JWT lifetime (default `3600`, min 60, max 86400) |
| `PARTNER_CREDENTIALS_JSON` | `{"client_id": {"client_secret": "..."}}` — optional `expires_at` only if you want credential expiry |
| `PARTNER_CREDENTIAL_GRACE_SECONDS` | Grace after optional `expires_at` (default `300`) |
| `GCS_INGEST_BUCKET` | Bucket for both feeds (`sales-ml-bucket`) |
| `GCS_INGEST_PREFIX` | Folder for `/v1/acmesales-touch` (`chanakya-eval-dev`) |
| `GCS_PJP_PREFIX` | Folder for `/v1/pjp-productive-calls` (`chanakya-pjp-dev`, default) |

**Migration from old `X-API-Key`:** Replace `API_KEYS_JSON` with `PARTNER_CREDENTIALS_JSON`, add `JWT_SECRET`, and have partners use the two-step flow above.

**Postman:** One collection per environment — `base_url` is pre-set, nothing to configure. Send the file for the environment the partner should hit:

| Environment | Base URL | Collection file |
|-------------|----------|-----------------|
| **Local** | `http://127.0.0.1:8000` | `postman/ACMESALES-Ingest-Local.postman_collection.json` |
| **Dev** | `https://api.example.com` | `postman/ACMESALES-Ingest-Dev.postman_collection.json` |
| **UAT** | `https://api.example.com` | `postman/ACMESALES-Ingest-UAT.postman_collection.json` |

Each has five requests: health → openapi build check → token → acmesales-touch upload → pjp-productive-calls upload. Requests 4 and 5 ship with an inline sample body so the collection runs with one click; their descriptions explain how to switch to a real file upload.

---

## Example (curl)

```bash
# 1) Token
TOKEN=$(curl -sS -X POST "$BASE/v1/auth/token" \
  -H "Content-Type: application/json" \
  -d '{"client_id":"partner-a","client_secret":"..."}' \
  | jq -r .access_token)

# 2a) ACMESALES touch ingest (raw JSON body)
curl -sS -X POST "$BASE/v1/acmesales-touch" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: batch-2026-05-20-001" \
  --data-binary @payload.json

# 2b) PJP productive calls — daily file, multipart upload
curl -sS -X POST "$BASE/v1/pjp-productive-calls" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: pjp-$(date -u +%Y-%m-%d)" \
  -F "file=@pjp_productive_calls.csv"
```
