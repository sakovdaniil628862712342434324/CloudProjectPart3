# Team Handoff: who owns what, what is already done

Status: the full Phase 3 stack is built, tested (79 unit + 42 E2E + 33 live-smoke checks), and LIVE on Azure:
API https://daniilp3-func-7cce2a.azurewebsites.net/api, dashboard https://daniilp3-web-7cce2a.azurewebsites.net.
GitHub OAuth is live (2026-11-30; githubOAuthConfigured true; browser round-trip verified). Google OAuth optional. Only the group video and post-grading teardown remain. Below is what
each teammate picks up. Nothing is a stub; every lane is verification/polish/extension work on working code.

## Pierre: backend + infra + deploy

Already done:
- `backend/pipeline.py` + `cache.py`: blob-triggered clean+precompute, etag-versioned cache, read-only HTTP path.
- `backend/query.py`: diet/search/sort/pagination over cached records.
- `infra/deploy.sh` (idempotent, bash, Flex Consumption + Event Grid + Cosmos + F1 web), `teardown.sh` (guarded:
  lists resources, requires typing the RG name), `upload-dataset.sh`.
- `.github/workflows/ci.yml`: pytest on every push.

Already deployed + verified (2026-11-29):
- `infra/deploy.sh` ran end to end; `infra/deployment-outputs.json` committed. Cosmos fell back to Central US
  (Canada Central capacity), F1 plan to West US (Canada Central quota); fallback loops are in deploy.sh.
- `smoke_live.py` 33/33 PASS against the live stack: real Cosmos auth + TOTP cycle, filters/search/sort/pagination,
  Event Grid v1/v2/v3 exactly-one-rebuild each, v1 restored, GDPR erasure kills session + login.
- Live smoke caught a real SDK bug (azure-cosmos replace_item has no partition_key kwarg); fixed + redeployed.
- OAuth state stored in Cosmos (`oauthstate`, commits ce2f1ba/ce2e5b4): required for GitHub login on Flex Consumption (multi-instance).

Pick up:
1. Re-deploys: `az login --use-device-code --scope https://appservice.azure.com/.default` then IMMEDIATELY
   `bash infra/deploy.sh` - SAIT conditional access kills the token after 300s (AADSTS70043 on refresh).
   For app-settings-only changes use `--scope https://management.core.windows.net//.default` instead
   (that is the audience `az functionapp config appsettings set` mints). Device flow accepts only ONE
   static scope per login - two scopes fail with AADSTS70011 "static scope limit exceeded".
2. If the trigger ever misses an event, re-upload the CSV (`infra/upload-dataset.sh data/All_Diets.csv`) -
   rebuild is idempotent per etag; Event Grid never fires for pre-existing blobs.
3. Optional extensions: more sort keys, cuisine filter, cache warmup on cold start.
4. Own the live demo of Part 1 (cache-once) in the video: upload v2, watch /api/health cacheVersion change once.

## Frontend dashboard (Hailey left the course; lane absorbed by Daniil)

Already done:
- `frontend/index.html`: login gate (email/password + GitHub + Google + TOTP code step), user name/email/provider
  + Logout top right, all Phase 2 charts (bar/scatter/heatmap/pie), filters, search, sort, pagination, clusters,
  request log, Cloud Resource Cleanup section (guarded teardown instructions), and a Security & Compliance panel
  fed by `GET /api/security` (live config, not hardcoded).
- `frontend/js/app.js`: session restore (`localStorage` + `auth/me`), Bearer on every call, 401 → back to login,
  OAuth `?token=` return handling, TOTP enrollment UI (setup/enable/disable), GDPR "Delete my account" flow
  (two-step confirm → `DELETE /api/auth/account` → back to login), cache-layer labels in the meta strip.

Status: COMPLETE - absorbed and finished by Daniil after Hailey left the course.
- Visual polish pass done against `UI-for-project3.html`: all template sections present (charts, filters, API
  buttons, security, OAuth/2FA, cleanup, pagination), responsive layout, empty states.
- Full login → dashboard → logout flow browser-verified through the VPS tunnel, including the TOTP login step
  and the GDPR delete-account flow; Live GitHub OAuth round-trip verified (2026-11-30).
- Live demo of Part 3 (interaction + pagination) covered in `docs/DEMO-SCRIPT.md`.

## Daniil: auth, security, docs, submission

Already done:
- `backend/users.py` (Cosmos, PBKDF2 600k, hashed sessions, TOTP lifecycle, GDPR account erasure),
  `backend/twofactor.py` (RFC 6238), `backend/oauth.py` (GitHub + Google code exchange), auth routes +
  `/api/security` (13 live checks incl. access control + GDPR compliance) in `function_app.py`.
- `README.md`, `docs/DEMO-SCRIPT.md`, this handoff.

Done (2026-11-30):
- GitHub OAuth App registered; creds in `~/phase3/repo/infra/oauth.env` (VPS only, gitignored). Live checks: `githubOAuthConfigured: true`, dashboard **Login with GitHub** works end-to-end.

Pick up:
1. **Optional:** Google OAuth client + same `oauth.env` pattern (redirect `.../api/auth/google/callback`). GitHub alone meets the rubric.
2. Verify Cosmos item contents in the portal for the video (hash only, no plaintext; totpSecret only after opt-in).
3. Record/assemble the video per `docs/DEMO-SCRIPT.md`; submit repo URL + video.
4. Keep `infra/teardown.sh` UNRUN until grading is complete.
5. Frontend lane (ex-Hailey) is absorbed here: polish, browser verification and Part 3 demo are Daniil's.

## Ground rules

- All execution on the VPS (107.174.95.31), never local Mac builds.
- Secrets only in app settings / `infra/oauth.env` (gitignored). Never commit connection strings or tokens.
- Tests before push: `~/phase3/venv/bin/python -m pytest backend/tests -q` (79 must pass).
- Full-stack check without Azure: `~/phase3/venv/bin/python backend/tests/e2e_dev.py` (real HTTP + frontend,
  real dataset, faked blob/Cosmos; 42 checks including TOTP login, GDPR erasure and a v2 trigger rebuild).
- Commit identity: Daniil Sakov <199678175+sakovdaniil628862712342434324@users.noreply.github.com>.
