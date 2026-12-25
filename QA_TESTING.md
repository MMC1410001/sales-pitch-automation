# ACMESALES Ingest API — QA end-to-end testing guide

**Version:** 1.2.0  
**Audience:** QA  
**Purpose:** Verify the full partner flow: authenticate → upload file → confirm object stored in GCS, for **both** ingest feeds.

**What is new in 1.2.0:** a second ingest endpoint `POST /v1/pjp-productive-calls` (PJP productive calls, daily drop). Same auth and same request/response contract as `/v1/acmesales-touch`; only the GCS folder differs. Test cases marked **(both)** must be run against each endpoint.

---

## 1. Summary

| Item | Detail |
|------|--------|
| **Service** | ACMESALES ingest API (FastAPI on Cloud Run or local uvicorn) |
| **Auth** | `client_id` + `client_secret` → JWT → `Authorization: Bearer` on ingest (**one token works for both endpoints**) |
| **Ingest** | Multipart upload, form field name **`file`** (raw body also supported) |
| **Downstream** | File lands in GCS; processing is triggered outside this API (bucket notification) |

### Ingest feeds

| Endpoint | Data | GCS bucket | GCS folder |
|----------|------|------------|------------|
| `POST /v1/acmesales-touch` | ACMESALES touch / eval data | `sales-ml-bucket` | `chanakya-eval-dev` |
| `POST /v1/pjp-productive-calls` | PJP productive calls (daily file) | `sales-ml-bucket` | `chanakya-pjp-dev` |

Both endpoints share one contract — headers, body formats, success body, error codes. Anything that passes on one must pass on the other.

**Out of scope for this API (do not expect in responses):** payload schema validation, billing rules, callback to partner, processing status.

---

## 2. Environments

| Environment | Base URL | When to use |
|-------------|----------|-------------|
| **Local** | `http://127.0.0.1:8000` | Dev/QA against machine running `uvicorn main:app --reload` |
| **Dev** | `https://api.example.com` | Shared dev deploy — first environment to get a new build |
| **UAT** | `https://api.example.com` | Shared UAT deploy — sign-off environment |

A ready-made Postman collection exists per environment with `base_url` pre-set (§3.3). "Local" means the **API process** is local; uploads still write to the real GCS bucket in your `.env`.

**Check UAT has the right build:** open `{base_url}/openapi.json`.

| You see | Build | Consequence |
|---------|-------|-------------|
| `/v1/auth/token` **and** `/v1/pjp-productive-calls` | 1.2.0 (current) | Run all test cases |
| `/v1/auth/token` but no `/v1/pjp-productive-calls` | 1.1.0 | PJP calls return **404** — block PJP sign-off, ask devops to deploy |
| Only `/healthz` and `/v1/acmesales-touch` with `X-API-Key` | old build | Auth returns **404** |

---

## 3. Prerequisites

### 3.1 Test credentials (from platform team)

| Variable | Example (UAT) | Used on |
|----------|----------------|---------|
| `client_id` | `aethereus` | `POST /v1/auth/token` only |
| `client_secret` | *(issued by platform)* | `POST /v1/auth/token` only |

Credentials do **not** expire unless ops adds optional `expires_at` in server config.

### 3.2 JWT lifetime

- Default in config: **`JWT_ACCESS_TOKEN_EXPIRE_SECONDS=7200`** (2 hours)
- After expiry, ingest returns **401** until token is requested again

### 3.3 Postman (recommended)

Import the collection for your target environment — `base_url` is already set, nothing to configure:

| Environment | Base URL | Collection file |
|-------------|----------|-----------------|
| **Local** | `http://127.0.0.1:8000` | `postman/ACMESALES-Ingest-Local.postman_collection.json` |
| **Dev** | `https://api.example.com` | `postman/ACMESALES-Ingest-Dev.postman_collection.json` |
| **UAT** | `https://api.example.com` | `postman/ACMESALES-Ingest-UAT.postman_collection.json` |

- **Set the `client_secret` collection variable first** — it ships empty so the secret is not stored in the repo. Request 3 stops with a reminder if it is blank; get the value for your environment from the platform team
- Run requests **1 → 2 → 3 → 4 → 5** in order, or use **Run collection** to run all five at once
- Request 3 saves the JWT automatically; requests 4 and 5 both reuse it
- Requests 4 and 5 carry an inline sample body, so the collection runs with **no file picking**. To upload a real file: Body → **form-data** → key `file` → type **File** → pick the file, then remove the `Content-Type` header
- Request 5 stamps `Idempotency-Key` with today's UTC date automatically (`pjp-YYYY-MM-DD`)
- **UAT only:** fill the `expected_acmesales_prefix` / `expected_pjp_prefix` collection variables with the GCS folders ops configured for UAT. While blank, the folder assertions are skipped and the object path is only logged to the Postman console

**Requests 4 and 5 write real objects to GCS.** Requests 1–3 do not.

### 3.4 Local server (if testing local)

```powershell
cd c:\Users\atrn2\Downloads\acmesales_ingest_api
.\venv\Scripts\activate
uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Confirm startup has no errors (missing `JWT_SECRET`, `PARTNER_CREDENTIALS_JSON`, or GCS config will fail at startup).

### 3.5 Test payload files

**ACMESALES touch** — use `qa/test-payload.json` from the repo, or save the following as `test-payload.json`:

```json
{
  "batch_id": "qa-test-001",
  "source": "aethereus",
  "submitted_at": "2026-05-20T12:00:00Z",
  "records": [
    {
      "dealer_code": "QA001",
      "touch_type": "visit",
      "touch_date": "2026-05-19",
      "notes": "QA connectivity test"
    }
  ]
}
```

**PJP productive calls** — use `qa/pjp-sample.csv` from the repo. It carries the real export's header with **synthetic rows** (the production file contains employee names and email addresses, so it is not checked into the repo):

```csv
"_","Id","Account_Name__c","Dealer_Code__c","ActualVisitEndTime","Responsible_Name__c","ResponsibleEmail__c","Responsible_Role__c"
"[Visit]","0Z5S300000QAA01KAD","M/S SAMPLE HARDWARE & SONS","+91 90000 00000","24/08/2026, 11:38 am","QA Sample User One","qa.user.one@example.com","Territory Sales Executive ( Trade )"
```

The production file this feed is built around:

| Property | Expected |
|----------|----------|
| Source | Salesforce **Visit Data** export |
| Filename | `Visit Data-24_8_2026.csv` (`D_M_YYYY`, not zero-padded) |
| Format | CSV, UTF-8, **no BOM**, CRLF line endings, every field quoted |
| Columns (8) | `_`, `Id`, `Account_Name__c`, `Dealer_Code__c`, `ActualVisitEndTime`, `Responsible_Name__c`, `ResponsibleEmail__c`, `Responsible_Role__c` |
| Volume | ~5,500 rows / ~1 MB per day |
| Date format in `ActualVisitEndTime` | `24/08/2026, 11:38 am` (DD/MM/YYYY) |

> This API does **not** validate payload schema — any non-empty body is accepted and stored as sent. The table above is an expectation for downstream processing, **not a filter**. A file with different columns still returns **200**; that is correct behaviour, not a bug to raise.

---

## 4. End-to-end happy path

```mermaid
sequenceDiagram
    participant QA
    participant API
    participant GCS

    QA->>API: 1. GET /healthz
    API-->>QA: 200 {"status":"ok"}
    QA->>API: 2. POST /v1/auth/token
    API-->>QA: 200 access_token, expires_in
    QA->>API: 3. POST /v1/acmesales-touch (Bearer + file)
    API->>GCS: PUT object under chanakya-eval-dev/
    API-->>QA: 200 ingest_id, gcs_uri, bucket, object
    QA->>API: 4. POST /v1/pjp-productive-calls (same Bearer + file)
    API->>GCS: PUT object under chanakya-pjp-dev/
    API-->>QA: 200 ingest_id, gcs_uri, bucket, object
```

| Step | Request | Expected |
|------|---------|----------|
| 1 | `GET {base_url}/healthz` | **200**, body `{"status":"ok"}` |
| 2 | `POST {base_url}/v1/auth/token` | **200**, `access_token`, `token_type":"Bearer"`, `expires_in` > 0 |
| 3 | `POST {base_url}/v1/acmesales-touch` with Bearer + multipart `file` | **200**, `ingest_id`, `gcs_uri`, `bucket`, `object`; header `Location` = `gcs_uri`; `object` starts with `chanakya-eval-dev/` |
| 4 | `POST {base_url}/v1/pjp-productive-calls` with the **same** Bearer + multipart `file` | **200**, same fields; `object` starts with `chanakya-pjp-dev/` |

### Step 2 — Auth request detail

**Method:** `POST`  
**URL:** `{base_url}/v1/auth/token`  
**Content-Type:** `application/x-www-form-urlencoded`

| Body field | Value |
|------------|--------|
| `grant_type` | `client_credentials` (**required**) |
| `client_id` | *(test client_id)* |
| `client_secret` | *(test client_secret)* |

**Success body example:**

```json
{
  "access_token": "REDACTED",
  "token_type": "Bearer",
  "expires_in": 7200
}
```

### Steps 3 & 4 — Ingest request detail

**Method:** `POST`  
**URL:** `{base_url}/v1/acmesales-touch` (step 3) or `{base_url}/v1/pjp-productive-calls` (step 4)  

**Headers (identical for both):**

| Header | Required | Value |
|--------|----------|--------|
| `Authorization` | Yes | `Bearer <access_token from step 2>` |
| `Idempotency-Key` | No | Stable string for retry tests (e.g. `qa-idem-001`) |

**Body:** `multipart/form-data`, field name **`file`** — step 3: `test-payload.json`, step 4: your PJP file

**Success body example (step 3):**

```json
{
  "ingest_id": "qa-idem-001",
  "gcs_uri": "gs://sales-ml-bucket/chanakya-eval-dev/2026/05/20/qa-idem-001",
  "bucket": "sales-ml-bucket",
  "object": "chanakya-eval-dev/2026/05/20/qa-idem-001"
}
```

**GCS path pattern:**

| Case | Object path |
|------|-------------|
| No `Idempotency-Key` (new UUID) | `{prefix}/{YYYY}/{MM}/{DD}/{ingest_id}.json` (or `.csv` / `.ndjson` from file `Content-Type`) |
| With `Idempotency-Key` | `{prefix}/{YYYY}/{MM}/{DD}/{ingest_id}` — **no extension** (same path on retry) |

`{prefix}` is `chanakya-eval-dev` for `/v1/acmesales-touch` and `chanakya-pjp-dev` for `/v1/pjp-productive-calls`. `{YYYY}/{MM}/{DD}` is the **server's UTC date at upload time**, not any date inside the file — if you test near midnight UTC, expect the next day's folder.

Example without idempotency: `chanakya-eval-dev/2026/05/20/8f3c2a1b-....json`

**PJP daily-drop example** — with `Idempotency-Key: pjp-2026-08-24`:

```
gs://sales-ml-bucket/chanakya-pjp-dev/2026/08/24/pjp-2026-08-24
```

The same `Idempotency-Key` sent to both endpoints does **not** collide, because the folders differ — worth confirming once (see PJP-04).

---

## 5. API reference (quick)

### `GET /healthz`

- **Auth:** none  
- **Response 200:** `{"status":"ok"}`

### `POST /v1/auth/token`

- **Auth:** none (uses body credentials)  
- **Body:** `application/x-www-form-urlencoded` (recommended), `application/json`, or `multipart/form-data` with `grant_type`, `client_id`, `client_secret`  
- **Response 200:** `access_token`, `token_type`, `expires_in`

### `POST /v1/acmesales-touch` and `POST /v1/pjp-productive-calls`

Same contract on both; only the GCS folder differs.

- **Auth:** `Authorization: Bearer <JWT>` (one token is valid for both)
- **Body:** multipart field **`file`** (required for QA file-upload path), or a raw body with a correct `Content-Type`
- **Optional header:** `Idempotency-Key`
- **Response 200:** `ingest_id`, `gcs_uri`, `bucket`, `object`
- **Destination:** `/v1/acmesales-touch` → `chanakya-eval-dev/…` · `/v1/pjp-productive-calls` → `chanakya-pjp-dev/…`

---

## 6. Test cases

### 6.1 Smoke / E2E (must pass)

| ID | Scenario | Steps | Expected |
|----|----------|-------|----------|
| E2E-01 | Full flow — ACMESALES touch | 1 → 2 → 3 with valid creds + file | All **200**; `gcs_uri` starts with `gs://sales-ml-bucket/chanakya-eval-dev/` |
| E2E-02 | Postman collection | Import the collection for your environment, **Run collection** (1→5) | All requests **200**, all assertions green |
| E2E-03 | Idempotency **(both)** | Ingest twice, same `Idempotency-Key` | Both **200**; same `ingest_id`; same `object` path (overwrite) |
| E2E-04 | New ingest id **(both)** | Ingest twice without `Idempotency-Key` | Both **200**; different `ingest_id` values |
| E2E-05 | Full flow — PJP | 1 → 2 → 4 with valid creds + file | All **200**; `gcs_uri` starts with `gs://sales-ml-bucket/chanakya-pjp-dev/` |
| E2E-06 | One token, both feeds | Get one token at step 2, use it for step 3 **and** step 4 | Both **200** — no second token call needed |

### 6.2 Auth (`POST /v1/auth/token`)

| ID | Scenario | Expected |
|----|----------|----------|
| AUTH-01 | Valid credentials | **200** + JWT |
| AUTH-02 | Wrong `client_secret` | **401** |
| AUTH-03 | Wrong `client_id` | **401** |
| AUTH-04 | Missing `grant_type` | **400** "grant_type is required" |
| AUTH-05 | Missing `client_id` or `client_secret` | **400** |
| AUTH-06 | `grant_type=password` (invalid) | **400** unsupported grant_type |
| AUTH-07 | Body type `none` / empty | **400** or **415** |
| AUTH-08 | `Content-Type: application/json` with valid JSON body | **200** (supported) |
| AUTH-09 | Wrong Content-Type (e.g. `text/plain`) | **415** |

### 6.3 Ingest — run every row against **both** `/v1/acmesales-touch` and `/v1/pjp-productive-calls`

| ID | Scenario | Expected |
|----|----------|----------|
| ING-01 | Valid Bearer + file | **200** |
| ING-02 | No `Authorization` header | **401** |
| ING-03 | `Authorization: Bearer` empty / garbage token | **401** |
| ING-04 | Expired JWT (wait or use old token) | **401** "Access token expired." |
| ING-05 | Valid token but multipart without `file` field | **400** missing file |
| ING-06 | Valid token, empty file / empty body | **400** empty body |
| ING-07 | Call ingest before auth (no token) | **401** (Postman prerequest may block) |
| ING-08 | Raw body instead of multipart (`Content-Type: text/csv`, body = CSV bytes) | **200**; `object` ends in `.csv` |
| ING-09 | Wrong HTTP method (`GET` on the ingest URL) | **405** |
| ING-10 | Raw body with `Content-Type: application/x-www-form-urlencoded` | **415** with guidance to set a real Content-Type — **not** 500 |
| ING-11 | Raw body with **no** `Content-Type` header at all | **200**; object gets the `.json` default extension |
| ING-12 | Raw body `text/plain` | **200**; `.json` default extension |

### 6.4 PJP productive calls — feed-specific

Run after ING-01…ING-09 pass on `/v1/pjp-productive-calls`.

| ID | Scenario | Expected |
|----|----------|----------|
| PJP-01 | Upload `qa/pjp-sample.csv` with Bearer, no `Idempotency-Key` | **200**; `object` = `chanakya-pjp-dev/{YYYY}/{MM}/{DD}/<uuid>.csv` |
| PJP-02 | Correct folder | `object` starts with `chanakya-pjp-dev/` — **never** `chanakya-eval-dev/` |
| PJP-03 | Daily re-run: upload twice with `Idempotency-Key: pjp-<today's UTC date>` | Both **200**; identical `object`; only **one** object in that day's folder |
| PJP-04 | Send the **same** `Idempotency-Key` to `/v1/acmesales-touch` and to `/v1/pjp-productive-calls` | Two **200**s; two distinct `object` paths (different folders); neither file overwritten |
| PJP-05 | Compare the `{YYYY}/{MM}/{DD}` in `object` to the current **UTC** date | Matches UTC date, not local IST date |
| PJP-06 | After PJP uploads, list `chanakya-eval-dev/` for today | No PJP files present (feeds stay isolated) |
| PJP-07 | Endpoint typo: `POST /v1/pjp-productive-call` (missing `s`) | **404** |
| PJP-08 | Upload a real-size file (~1 MB, ~5.5k rows) as raw `text/csv` | **200**; download the object and confirm it is byte-identical to what you sent |
| PJP-09 | Same real-size file as multipart `file` | **200**; byte-identical, same size as PJP-08 |
| PJP-10 | `Idempotency-Key` containing a space (e.g. the raw filename `Visit Data-24_8_2026.csv`) | **200**; `ingest_id` echoes the key verbatim, but `object` is a 40-char hex hash — **expected**, see §4 |
| PJP-11 | Wrong columns / unrelated CSV | **200** — schema is not validated here; do not raise as a defect |

### 6.5 Health

| ID | Scenario | Expected |
|----|----------|----------|
| HLTH-01 | `GET /healthz` | **200** `status: ok` |

### 6.6 Regression — 1.2.0 must not break the existing feed

| ID | Scenario | Expected |
|----|----------|----------|
| REG-01 | `POST /v1/auth/token` | **200** (on old pre-JWT build: **404**) |
| REG-02 | Ingest with `X-API-Key` only (no Bearer) | **401** (may still work on an old build) |
| REG-03 | `/v1/acmesales-touch` behaves exactly as in 1.1.0 | Same status codes and `object` path shape as the 1.1.0 test run |
| REG-04 | `/v1/acmesales-touch` still writes to `chanakya-eval-dev/` | `object` prefix unchanged by the PJP release |

---

## 7. curl examples (copy-paste)

Set variables first:

```bash
BASE="http://127.0.0.1:8000"
CLIENT_ID="aethereus"
CLIENT_SECRET="<from platform team>"
```

**1) Health**

```bash
curl -sS "$BASE/healthz"
```

**2) Token**

```bash
curl -sS -X POST "$BASE/v1/auth/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "grant_type=client_credentials&client_id=$CLIENT_ID&client_secret=$CLIENT_SECRET"
```

**3) ACMESALES touch ingest (file)**

```bash
TOKEN="<paste access_token>"
curl -sS -X POST "$BASE/v1/acmesales-touch" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: qa-curl-001" \
  -F "file=@test-payload.json"
```

**4) PJP productive calls (daily file)**

```bash
curl -sS -X POST "$BASE/v1/pjp-productive-calls" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: pjp-$(date -u +%Y-%m-%d)" \
  -F "file=@qa/pjp-sample.csv"
```

Same `$TOKEN` as step 3 — one token covers both feeds.

**PJP-04 (no cross-feed collision):**

```bash
KEY="qa-collision-001"
for EP in /v1/acmesales-touch /v1/pjp-productive-calls; do
  curl -sS -X POST "$BASE$EP" \
    -H "Authorization: Bearer $TOKEN" \
    -H "Idempotency-Key: $KEY" \
    -F "file=@qa/pjp-sample.csv"
  echo
done
```

Expect two different `object` values — one under each folder.

---

## 8. Verification beyond HTTP

| Check | How |
|-------|-----|
| Object exists | In GCP Console → bucket from response `bucket` → path `object` |
| Content matches | Download object; compare to uploaded `test-payload.json` |
| API docs | `{base_url}/docs` (Swagger UI) lists all routes when server is new build |

---

## 9. Common failures (troubleshooting)

| Symptom | Likely cause | Action |
|---------|--------------|--------|
| **404** on `/v1/auth/token` | UAT not deployed with JWT code | Confirm with devops; check `/openapi.json` |
| **404** on `/v1/pjp-productive-calls` | Environment still on 1.1.0 | Check `/openapi.json` (§2); ask devops to deploy 1.2.0 |
| PJP file appears in `chanakya-eval-dev/` | Called `/v1/acmesales-touch` by mistake, or `GCS_PJP_PREFIX` misconfigured | Re-check the URL; if the URL was right, escalate — server config issue |
| Object name is a 40-char hex string | `Idempotency-Key` contained a space or other character outside `A-Z a-z 0-9 . _ -` | Expected — the key is hashed. Use a space-free key (`visit-data-2026-08-24`) for a readable name |
| Folder date does not match the date in the filename | Folder is the **upload** date; the file may hold older data | Expected. Put the data date in the `Idempotency-Key` if downstream needs it |
| Date folder is "tomorrow" | Uploaded after 18:30 IST (= next day UTC) | Expected behaviour, not a bug — paths use UTC |
| **401** on token | Wrong secret or client_id | Verify credentials with platform team |
| **401** on ingest | Missing/expired JWT | Re-run step 2 |
| **400** on token | Body not form-urlencoded / fields unchecked in Postman | Use collection request 2 as-is |
| **400** on ingest | No file attached | form-data → `file` → File |
| **500** on ingest | GCS permissions / bucket config | Check server logs; `GCS_INGEST_BUCKET` and service account |
| **415** on ingest | Client sent `application/x-www-form-urlencoded` — several HTTP clients default to it when a body is posted without an explicit Content-Type | Set `Content-Type` explicitly (`text/csv` for the PJP file), or switch to multipart with a `file` field |
| Connection refused (local) | uvicorn not running | Start server (§3.4) |

---

## 10. Deliverables checklist for QA sign-off

- [ ] E2E-01 (ACMESALES touch) and E2E-05 (PJP) passed on target environment (Local and/or UAT)
- [ ] E2E-06 verified — one token works for both feeds
- [ ] AUTH-01, AUTH-02 verified
- [ ] ING-01, ING-02, ING-04 verified on **both** ingest endpoints
- [ ] PJP-02, PJP-03, PJP-04 verified (correct folder, daily overwrite, no cross-feed collision)
- [ ] REG-03 / REG-04 verified — `/v1/acmesales-touch` unchanged by this release
- [ ] Idempotency (E2E-03) verified if partner will retry uploads
- [ ] GCS object verified in **each** folder for at least one successful ingest (§8)
- [ ] Postman collection run documented (screenshot or export of run results)
- [ ] UAT `/openapi.json` confirms both `/v1/auth/token` and `/v1/pjp-productive-calls` before UAT sign-off

---

## 11. Related files

| File | Purpose |
|------|---------|
| `postman/ACMESALES-Ingest-Local.postman_collection.json` | Postman import for Local (5 requests, `base_url` pre-set) |
| `postman/ACMESALES-Ingest-Dev.postman_collection.json` | Postman import for Dev |
| `postman/ACMESALES-Ingest-UAT.postman_collection.json` | Postman import for UAT |
| `qa/test-payload.json` | Ready-made file for `/v1/acmesales-touch` tests |
| `qa/pjp-sample.csv` | Ready-made file for `/v1/pjp-productive-calls` tests |
| `USAGE.md` | Partner-facing API summary |
| `.env.example` | Server configuration reference (ops) |

---

## 12. Contact / data

- **Test credentials:** request `client_id` / `client_secret` from the platform/integration owner (not stored in this doc).
- **Base URL changes:** update the `base_url` collection variable in the affected environment's collection file.
