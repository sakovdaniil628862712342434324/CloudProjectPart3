# Video Presentation Script (Phase 3, 20 marks)

Record one continuous video covering the three required points. Everything below is already built; the
commands run from the VPS (`ssh yuna@107.174.95.31`) or any shell with `az login` + `curl`.

Live targets (deployed + verified 2026-11-29):
- Dashboard: https://daniilp3-web-7cce2a.azurewebsites.net
- API: `export API=https://daniilp3-func-7cce2a.azurewebsites.net/api`
- Resource group `phase3-rg`, storage `daniilp3st7cce2a`, Cosmos `daniilp3-users-7cce2a` (portal for the DB shot).

## Part 1: Cleaning + calculation happen ONCE per CSV change (10 + 10 marks)

1. Show the architecture slide (README diagram): blob trigger → pipeline.rebuild → cache container → read-only HTTP.
2. Open `backend/pipeline.py`, point at `rebuild()`: the only call sites of `analysis.clean/insights/clusters`
   in production. Show `backend/cache.py`: HTTP handlers only fetch JSON blobs.
3. Baseline: `curl -s $API/health | python3 -m json.tool` - note `cacheVersion`, `cacheBuiltAt`, `cacheCleanRows` (7806).
4. Login (see Part 2), then call `GET /api/insights` twice. Show `meta.cache`: first `blob`, second `memory`.
   Show `meta.executionTimeMs` (single-digit ms) vs `meta.dataset.cacheBuildMs` (the one-time build cost).
5. **Version 2:** `bash infra/upload-dataset.sh data/All_Diets_v2.csv` (doubles protein of the first 50 recipes).
   Wait ~10–30 s, `curl $API/health`: `cacheVersion` changed exactly once, `cacheBuiltAt` is new.
   Call `/api/insights` again: numbers reflect v2, `meta.dataset.cacheVersion` matches, cache layer `blob` then `memory`.
6. **Version 3:** `bash infra/upload-dataset.sh data/All_Diets_v3.csv` (drops the last 100 recipes → 7706 rows).
   Show `cacheCleanRows` 7706 and a third distinct `cacheVersion`.
7. Hammer `/api/insights` 5 more times: every response `memory`/`blob`, `cacheBuiltAt` never changes → proof that
   all subsequent requests are served from cache, cleaning/calculation ran exactly once per version.
8. Bonus evidence: `az storage blob list --account-name <storage> --container-name cache --query "[].name" -o table`
   shows one folder per version with `All_Diets_clean.csv`, `recipes.json`, `insights_*.json`, `clusters_*.json`.

## Part 2: Registration, login, and OAuth (10 + 10 + 10 marks)

1. Open the dashboard URL logged out: only the login card is visible, dashboard hidden.
2. Register: name + email + password → dashboard appears, name + email + Logout at top right.
3. Show Cosmos DB in the portal: `nutritionalinsights/users` item for that email - `passwordHash` + `salt`
   (no plaintext), `sessions[].hash` (no raw token). State: PBKDF2-HMAC-SHA256, 600k iterations, per-user salt;
   Cosmos encrypts at rest with service-managed keys.
4. Logout → login screen again. Login with the same credentials → back in.
5. Wrong password → error, stays on login screen.
6. **GitHub OAuth:** click "Login with GitHub" → GitHub authorize page → approve → redirected back, logged in
   with the GitHub profile name. Explain the flow: `/api/auth/github/start` (state token) → GitHub →
   `/api/auth/github/callback` (code exchange, profile + verified email) → find-or-create user in
   Cosmos → session token → redirect to dashboard. If the account has TOTP enabled, the callback lands on the
   dashboard's 6-digit code step instead (2FA is never bypassed by OAuth) - enter the code to finish login.
7. Show a data call without a token: `curl -s $API/insights` → 401. With `Authorization: Bearer <token>` → 200.
8. **Google OAuth (if configured):** same flow via "Login with Google" → accounts.google.com → back logged in.
9. **TOTP two-factor:** in the Security & Compliance panel click "Set up 2FA", add the secret to an authenticator
   app, enter the 6-digit code → Enable. Logout → login now asks for the code after the password. Show the panel's
   live checks (Cosmos encrypted at rest, OAuth configured, private containers, access control, GDPR) come from
   `GET /api/security`.
10. **GDPR erasure:** in the same panel click "Delete my account" → "Yes, delete" → back at the login screen;
    show the Cosmos item for that email is gone (all sessions, hashes and the TOTP secret erased with it).

## Part 3: Data interaction + pagination (5 + 10 + 5 marks)

1. Diet dropdown: select Keto → all four charts + summary update (bar, scatter, heatmap, pie by cuisine).
2. Keyword search: type "chicken" → recipe table filters live (matches name, diet, cuisine).
3. Sort: switch to Fat (high → low), then Name (A → Z).
4. Pagination: Get Recipes → page through 1 … last with Previous/Next; show "Page X of Y · 7806 recipes".
5. Clusters: Get Clusters with k=3, then k=5 → scatter + cluster table update from precomputed payloads.
6. Point at the Request Log panel: every call shows status, function ms, round trip, cache layer.

## Closing

- Cleanup story: `bash infra/teardown.sh` deletes the whole resource group with a typed confirmation
  (do NOT run it before grading is done).
- Repo: https://github.com/sakovdaniil628862712342434324/CloudProjectPart3 - 79 tests green in CI.
