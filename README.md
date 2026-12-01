# Nutritional Insights: Cloud Dashboard (Project Phase 3)

CPSY 300 Phase 3. Azure Functions (Python 3.13, Flex Consumption) + Blob Storage + Cosmos DB + App Service dashboard.
Phase 3 adds: cache-on-change pipeline (blob trigger), user authentication (email/password + GitHub/Google OAuth +
opt-in TOTP two-factor), an encrypted user database, and a live security & compliance panel. Built on the Phase 2
dashboard (pawsp7/nutritional-insights-dashboard).

| Deliverable | Where |
| --- | --- |
| Azure Function API (LIVE) | https://daniilp3-func-7cce2a.azurewebsites.net/api (also in `infra/deployment-outputs.json`) |
| Dashboard (LIVE, App Service F1) | https://daniilp3-web-7cce2a.azurewebsites.net |
| GitHub repository | https://github.com/sakovdaniil628862712342434324/CloudProjectPart3 |
| Video demo script | `docs/DEMO-SCRIPT.md` |
| Team handoff | `docs/HANDOFF.md` |

## Architecture

```
All_Diets.csv uploaded/changed in Blob Storage (datasets container)
   │  Event Grid: Microsoft.Storage.BlobCreated
   ▼
Azure Function blob trigger rebuild_cache          ← the ONLY place cleaning + calculation run
   │  pipeline.rebuild(): clean once → write cleaned CSV + precomputed JSON per diet/k
   ▼
cache container: <version>/manifest.json, All_Diets_clean.csv, recipes.json,
                 insights_<diet>.json, clusters_<diet>_<k>.json   (version = hash of source etag)
   ▲
   │  read-only
HTTP /api/insights /api/recipes /api/clusters  →  memory cache → blob cache (never recompute)
   ▲
   │  Bearer session token required
Dashboard (App Service F1, static)  ←  login gate: email/password, GitHub or Google OAuth, optional TOTP 2FA
   │
Cosmos DB (serverless, encrypted at rest): users container, PBKDF2 password hashes, hashed session tokens
```

- **Performance:** cleaning and every visualization calculation happen exactly once per CSV version, inside the
  blob trigger. HTTP requests only read precomputed JSON (warm memory layer on top). `meta.cache` reports
  `memory`, `blob`, or `rebuild`; `meta.dataset.cacheVersion` / `cacheBuiltAt` prove which build served the call.
- **Data interaction:** diet filter, keyword search (name/diet/cuisine), sort, pagination - all served from the
  cached cleaned records (`backend/query.py`, plain list operations, no pandas on the request path).
- **Auth:** register/login with email+password (PBKDF2-HMAC-SHA256, 600k iterations, per-user salt; plaintext
  passwords never stored), GitHub AND Google OAuth (real authorization-code exchanges), opt-in TOTP two-factor
  (RFC 6238, 6-digit codes, attempt-limited), bearer sessions (only SHA-256 of the token stored in Cosmos).
  Dashboard is hidden until login; user name + email + provider + logout at top right. GDPR erasure:
  `DELETE /api/auth/account` (or "Delete my account" in the dashboard) removes the whole user record on demand.
- **Security & compliance panel:** the dashboard renders `GET /api/security`, which derives every check from the
  live app settings (Cosmos configured, OAuth providers configured, storage account, CORS origin) - no hardcoded
  green ticks. EasyAuth-ready: users are keyed by verified email with a provider field, so moving the OAuth
  exchange to App Service EasyAuth later keeps all user documents and sessions unchanged.
- **Security:** Cosmos DB service-managed encryption at rest, HTTPS-only + TLS 1.2 on both apps, private blob
  containers, secrets only in app settings, CORS locked to the dashboard origin, guarded one-command cleanup.

## Layout

```
backend/    function_app.py (routes + blob trigger), pipeline.py (clean+precompute), cache.py (read side),
            query.py (filter/search/paginate), users.py (Cosmos + PBKDF2 + sessions + TOTP), twofactor.py (RFC 6238),
            oauth.py (GitHub + Google flows), analysis.py (pure pandas, from Phase 2), dev_server.py, tests/ (79 tests)
frontend/   index.html (login gate + dashboard + security panel), js/app.js, js/config.js (deploy-written), css/app.css, web.config
infra/      deploy.sh, teardown.sh (guarded), upload-dataset.sh, oauth.env.example
data/       All_Diets.csv (original), All_Diets_v2.csv, All_Diets_v3.csv (demo versions)
docs/       DEMO-SCRIPT.md (video presentation), HANDOFF.md (Pierre/Hailey/Daniil lanes)
```

## Deploy (from the VPS or any Linux box with az CLI)

```bash
az login                      # device code flow works headless
bash infra/deploy.sh          # idempotent: RG, storage, Cosmos, Flex function, Event Grid, F1 web app
```

Deployed layout (Azure for Students, subscription policy restricts regions): resource group + storage + Function App
in Canada Central; Cosmos DB serverless in Central US and the F1 web plan in West US via automatic region fallback
in deploy.sh (Canada Central Cosmos capacity and F1 quota were exhausted there). All names/URLs are recorded in
`infra/deployment-outputs.json`. Verified live: `backend/tests/smoke_live.py` 33/33 PASS (real Cosmos auth + TOTP,
real Event Grid single rebuild for v1/v2/v3, GDPR erasure).

OAuth: create a GitHub OAuth App at https://github.com/settings/applications/new (callback
`https://<func>.azurewebsites.net/api/auth/github/callback`) and/or a Google OAuth client at
https://console.cloud.google.com/apis/credentials (redirect `https://<func>.azurewebsites.net/api/auth/google/callback`).
Copy `infra/oauth.env.example` to `infra/oauth.env`, fill in the client ids/secrets, re-run deploy.
Email/password auth works without any OAuth configuration; unconfigured providers stay disabled.

Upload a new dataset version (triggers exactly one rebuild):

```bash
bash infra/upload-dataset.sh data/All_Diets_v2.csv
curl -s https://<func>.azurewebsites.net/api/health   # watch cacheVersion + cacheBuiltAt change once
```

Cleanup (deletes the whole resource group, lists resources first and requires typing the RG name):

```bash
bash infra/teardown.sh
```

## Tests

```bash
python3.13 -m venv .venv && .venv/bin/pip install -r backend/requirements-dev.txt
.venv/bin/python -m pytest backend/tests -q       # 79 tests, no Azure needed (blob + Cosmos + network faked)
```

GitHub Actions runs the same suite on every push (`.github/workflows/ci.yml`).

Beyond the unit suite:

```bash
python backend/tests/e2e_dev.py       # full-stack E2E without Azure: real HTTP API + real frontend,
                                      # faked blob/Cosmos, real 7806-row dataset; 42 checks incl. TOTP, GDPR erasure, v2 rebuild
python backend/tests/smoke_live.py    # AFTER deploy: live Azure verification (real Cosmos auth/TOTP,
                                      # real Event Grid v1/v2/v3 single-rebuild checks, restores v1)
```

## API

| Endpoint | Auth | Returns |
| --- | --- | --- |
| GET /api/health | public | blob reachability, cache version/build time, auth config status |
| GET /api/security | public | compliance checks derived from live app settings (panel feed) |
| POST /api/auth/register | public | `{token, user}` (email, password ≥8 chars, name) |
| POST /api/auth/login | public | `{token, user}` or `{twoFactorRequired, pending}` when TOTP is on |
| POST /api/auth/2fa/verify | public | `{email, pending, code}` → `{token, user}` (max 5 attempts) |
| POST /api/auth/2fa/setup | Bearer | `{secret, uri}` to enroll an authenticator app |
| POST /api/auth/2fa/enable / disable | Bearer | `{code}` → `{user}` with updated `twoFactor` flag |
| GET /api/auth/me | Bearer | `{user}` |
| POST /api/auth/logout | Bearer | `{ok}`; invalidates the session |
| DELETE /api/auth/account | Bearer | `{ok, deleted}`; GDPR erasure: user document + every session removed |
| GET /api/auth/github/start / callback | public | GitHub authorize redirect / code exchange → dashboard `?token=` |
| GET /api/auth/google/start / callback | public | Google authorize redirect / code exchange → dashboard `?token=` |
| GET /api/insights?diet= | Bearer | summary, average macros, distribution, correlations, scatter, top protein, cuisines |
| GET /api/recipes?diet=&search=&sort=&order=&page=&pageSize= | Bearer | paginated recipes from the cached cleaned records |
| GET /api/clusters?diet=&k= (2–6) | Bearer | precomputed k-means clusters |

Every data response carries `meta`: execution time, cache layer, dataset/cache version info, serving instance.

## Configuration (app settings)

| Setting | Purpose |
| --- | --- |
| DIETS_STORAGE_CONNECTION | storage account with the dataset (blob trigger connection) |
| DIETS_CONTAINER / DIETS_BLOB | source container/blob (datasets / All_Diets.csv) |
| DIETS_CACHE_CONTAINER | precomputed cache container (cache) |
| USERS_COSMOS_CONNECTION | Cosmos DB connection string |
| USERS_COSMOS_DATABASE / USERS_COSMOS_CONTAINER | nutritionalinsights / users (partition key /email) |
| GITHUB_CLIENT_ID / GITHUB_CLIENT_SECRET | GitHub OAuth App (from infra/oauth.env, never committed) |
| GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET | Google OAuth client (from infra/oauth.env, never committed) |
| OAUTH_REDIRECT_BASE | public API base for the OAuth callbacks |
| DASHBOARD_URL | where the OAuth callback sends the browser |
