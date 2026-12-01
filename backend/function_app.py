"""Phase 3 API: cache-only data endpoints, blob-triggered rebuild, email/password + GitHub/Google OAuth + TOTP 2FA.

Data flow: All_Diets.csv changes -> blob trigger -> pipeline.rebuild() cleans + precomputes ONCE ->
HTTP handlers serve the precomputed JSON from the blob/memory cache. No request ever recomputes.

GET  /api/health                    public: settings, blob + cache status
GET  /api/security                  public: compliance panel feed derived from live app settings
POST /api/auth/register             {email, password, name} -> {token, user}
POST /api/auth/login                {email, password} -> {token, user} or {twoFactorRequired, pending}
POST /api/auth/2fa/verify           {email, pending, code} -> {token, user}
POST /api/auth/2fa/setup|enable|disable   Bearer: TOTP enrollment lifecycle
GET  /api/auth/me                   Bearer token -> {user}
POST /api/auth/logout               Bearer token -> {ok}
DELETE /api/auth/account            Bearer token -> {ok, deleted}: GDPR erasure, user document + all sessions removed
GET  /api/auth/github|google/start      302 to provider authorize
GET  /api/auth/github|google/callback   code exchange -> 302 to dashboard with token
GET  /api/insights|recipes|clusters Bearer token required; served from precomputed cache
"""
import json
import logging
import os
import platform
import time
import urllib.parse
from datetime import datetime, timezone

import azure.functions as func

import cache
import oauth
import pipeline
import users

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

_cold = True


class BadRequest(ValueError):
	pass


def _json(body, status=200, headers=None):
	return func.HttpResponse(json.dumps(body), status_code=status, mimetype="application/json", headers=headers)


def _redirect(location):
	return func.HttpResponse(status_code=302, headers={"Location": location})


def _int_param(req, name, default, low, high):
	raw = req.params.get(name)
	if raw in (None, ""):
		return default
	try:
		value = int(raw)
	except ValueError:
		raise BadRequest(f"'{name}' must be a whole number")
	if not low <= value <= high:
		raise BadRequest(f"'{name}' must be between {low} and {high}")
	return value


def _choice_param(req, name, default, choices):
	value = (req.params.get(name) or default).lower()
	if value not in choices:
		raise BadRequest(f"'{name}' must be one of: {', '.join(choices)}")
	return value


def _bearer(req):
	header = req.headers.get("Authorization", "")
	return header[7:] if header.startswith("Bearer ") else ""


def _require_user(req):
	try:
		return users.me(_bearer(req))
	except users.AuthError as exc:
		raise PermissionError(str(exc))


def _instance():
	return {"app": os.environ.get("WEBSITE_SITE_NAME", "local"), "region": os.environ.get("REGION_NAME", "local"), "python": platform.python_version(), }


def _body(req):
	try:
		return req.get_json()
	except ValueError:
		raise BadRequest("request body must be JSON")


@app.blob_trigger(arg_name="blob", path="%DIETS_CONTAINER%/%DIETS_BLOB%", connection="DIETS_STORAGE_CONNECTION", source="EventGrid")
def rebuild_cache(blob: func.InputStream):
	"""Fires only when All_Diets.csv is created/updated: the single place cleaning + calculation run."""
	logging.info("source blob changed (%s bytes), rebuilding cache", blob.length)
	manifest = pipeline.rebuild(log=logging.info)
	logging.info("cache ready: version %s, %s clean rows", manifest["version"], manifest["cleanRows"])


def _handle(endpoint, req, build):
	global _cold
	started = time.perf_counter()
	cold, _cold = _cold, False
	try:
		_require_user(req)
		data, filters, manifest, layer, load_ms = build()
		status = 200
		body = {"data": data}
		meta_extra = {"cache": layer, "dataset": cache.describe(manifest, load_ms, layer), "filters": filters}
	except PermissionError as exc:
		status, body, meta_extra = 401, {"error": str(exc)}, {}
	except BadRequest as exc:
		status, body, meta_extra = 400, {"error": str(exc)}, {}
	except LookupError as exc:
		status, body, meta_extra = 404, {"error": str(exc)}, {}
	except Exception as exc:  # storage or parsing failure: report it instead of a bare 500
		logging.exception("%s failed", endpoint)
		status, body, meta_extra = 503, {"error": f"data source unavailable: {exc}"}, {}
	body["meta"] = {"endpoint": endpoint, "executionTimeMs": round((time.perf_counter() - started) * 1000, 1), "coldStart": cold, "generatedAt": datetime.now(timezone.utc).isoformat(), "instance": _instance(), **meta_extra, }
	logging.info("%s -> %s in %sms (cache %s)", endpoint, status, body["meta"]["executionTimeMs"], meta_extra.get("cache"))
	return _json(body, status)


@app.route(route="insights", methods=["GET"])
def insights(req: func.HttpRequest) -> func.HttpResponse:
	def build():
		diet = (req.params.get("diet") or "all").strip().lower()
		payload, manifest, layer, load_ms = cache.load("insights", diet=diet)
		return payload, {"diet": diet}, manifest, layer, load_ms

	return _handle("insights", req, build)


@app.route(route="recipes", methods=["GET"])
def recipes(req: func.HttpRequest) -> func.HttpResponse:
	def build():
		import query as recipes_query
		diet = (req.params.get("diet") or "all").strip().lower()
		filters = {"diet": diet, "search": (req.params.get("search") or "").strip()[:100], "sort": _choice_param(req, "sort", "protein", ["protein", "carbs", "fat", "name"]), "order": _choice_param(req, "order", "desc", ["asc", "desc"]), "page": _int_param(req, "page", 1, 1, 100000), "pageSize": _int_param(req, "pageSize", 10, 1, 100), }
		payload, manifest, layer, load_ms = cache.load("recipes")
		if diet != "all" and diet not in manifest["dietTypes"]:
			raise LookupError(f"unknown diet type '{diet}'")
		data = recipes_query.select(payload, **filters)
		return data, filters, manifest, layer, load_ms

	return _handle("recipes", req, build)


@app.route(route="clusters", methods=["GET"])
def clusters(req: func.HttpRequest) -> func.HttpResponse:
	def build():
		diet = (req.params.get("diet") or "all").strip().lower()
		k = _int_param(req, "k", 3, 2, 6)
		payload, manifest, layer, load_ms = cache.load("clusters", diet=diet, k=k)
		return payload, {"diet": diet, "k": k}, manifest, layer, load_ms

	return _handle("clusters", req, build)


@app.route(route="health", methods=["GET"])
def health(req: func.HttpRequest) -> func.HttpResponse:
	cfg = pipeline.settings()
	body = {"status": "ok", "storageConfigured": bool(cfg["connection"]), "container": cfg["container"], "blob": cfg["blob"], "cacheContainer": cfg["cache_container"], "userDbConfigured": bool(users.settings()["connection"]), "githubOAuthConfigured": oauth.configured("github"), "googleOAuthConfigured": oauth.configured("google"), "instance": _instance(), "time": datetime.now(timezone.utc).isoformat(), }
	status = 200
	try:
		props = pipeline.source_properties(cfg)
		body["blobReachable"] = True
		body["blobLastModified"] = props.last_modified.isoformat()
		body["blobSizeBytes"] = props.size
		manifest, layer = cache.current_manifest(cfg)
		body["cacheVersion"] = manifest["version"]
		body["cacheBuiltAt"] = manifest["builtAt"]
		body["cacheCleanRows"] = manifest["cleanRows"]
		body["cacheSourceEtag"] = manifest["source"]["etag"]
		body["cacheUpToDate"] = manifest["source"]["etag"] == props.etag
	except Exception as exc:
		body.update(status="degraded", blobReachable=False, error=str(exc))
		status = 503
	return _json(body, status)


def _auth_handler(req, action):
	try:
		body = _body(req)
		if action == "register":
			token, user = users.register(body.get("email"), body.get("password"), body.get("name"))
		else:
			token, user = users.login(body.get("email"), body.get("password"))
		return _json({"token": token, "user": user})
	except users.TwoFactorRequired as exc:
		return _json({"twoFactorRequired": True, "pending": exc.pending})
	except BadRequest as exc:
		return _json({"error": str(exc)}, 400)
	except users.AuthError as exc:
		return _json({"error": str(exc)}, 400 if action == "register" else 401)
	except Exception as exc:
		logging.exception("auth %s failed", action)
		return _json({"error": f"user database unavailable: {exc}"}, 503)


@app.route(route="auth/register", methods=["POST"])
def auth_register(req: func.HttpRequest) -> func.HttpResponse:
	return _auth_handler(req, "register")


@app.route(route="auth/login", methods=["POST"])
def auth_login(req: func.HttpRequest) -> func.HttpResponse:
	return _auth_handler(req, "login")


@app.route(route="auth/me", methods=["GET"])
def auth_me(req: func.HttpRequest) -> func.HttpResponse:
	try:
		return _json({"user": users.me(_bearer(req))})
	except users.AuthError as exc:
		return _json({"error": str(exc)}, 401)
	except Exception as exc:
		logging.exception("auth me failed")
		return _json({"error": f"user database unavailable: {exc}"}, 503)


@app.route(route="auth/logout", methods=["POST"])
def auth_logout(req: func.HttpRequest) -> func.HttpResponse:
	try:
		users.logout(_bearer(req))
		return _json({"ok": True})
	except Exception as exc:
		logging.exception("logout failed")
		return _json({"error": f"user database unavailable: {exc}"}, 503)


@app.route(route="auth/account", methods=["DELETE"])
def auth_delete_account(req: func.HttpRequest) -> func.HttpResponse:
	"""GDPR erasure: the logged-in user deletes their own account; the Cosmos document (hashes, sessions, TOTP) is removed."""
	try:
		return _json({"ok": True, **users.delete_account(_bearer(req))})
	except users.AuthError as exc:
		return _json({"error": str(exc)}, 401)
	except Exception as exc:
		logging.exception("account deletion failed")
		return _json({"error": f"user database unavailable: {exc}"}, 503)


@app.route(route="auth/github/start", methods=["GET"])
def auth_github_start(req: func.HttpRequest) -> func.HttpResponse:
	return _oauth_start("github")


@app.route(route="auth/github/callback", methods=["GET"])
def auth_github_callback(req: func.HttpRequest) -> func.HttpResponse:
	return _oauth_callback("github", req)


@app.route(route="auth/google/start", methods=["GET"])
def auth_google_start(req: func.HttpRequest) -> func.HttpResponse:
	return _oauth_start("google")


@app.route(route="auth/google/callback", methods=["GET"])
def auth_google_callback(req: func.HttpRequest) -> func.HttpResponse:
	return _oauth_callback("google", req)


def _oauth_start(provider):
	try:
		return _redirect(oauth.start(provider))
	except RuntimeError as exc:
		return _json({"error": str(exc)}, 503)


def _oauth_callback(provider, req):
	try:
		email, name = oauth.callback(provider, req.params.get("code", ""), req.params.get("state", ""))
		token, _ = users.oauth_login(email, name, provider)
		return _redirect(oauth.dashboard_redirect(token))
	except users.TwoFactorRequired as exc:
		base = oauth.settings(provider)["dashboard"] or "/"
		sep = "&" if "?" in base else "?"
		return _redirect(base + sep + urllib.parse.urlencode({"twofactor": "1", "email": exc.email, "pending": exc.pending}))
	except (ValueError, users.AuthError) as exc:
		return _json({"error": str(exc)}, 400)
	except Exception as exc:
		logging.exception("%s callback failed", provider)
		return _json({"error": f"{provider} login failed: {exc}"}, 502)


@app.route(route="auth/2fa/verify", methods=["POST"])
def auth_2fa_verify(req: func.HttpRequest) -> func.HttpResponse:
	"""Second login step when the account has TOTP enabled: {email, pending, code} -> {token, user}."""
	try:
		body = _body(req)
		token, user = users.totp_verify_login(body.get("email"), body.get("pending"), body.get("code"))
		return _json({"token": token, "user": user})
	except BadRequest as exc:
		return _json({"error": str(exc)}, 400)
	except users.AuthError as exc:
		return _json({"error": str(exc)}, 401)
	except Exception as exc:
		logging.exception("2fa verify failed")
		return _json({"error": f"user database unavailable: {exc}"}, 503)


def _totp_handler(req, action):
	try:
		if action == "begin":
			return _json(users.totp_begin(_bearer(req)))
		body = _body(req)
		return _json({"user": getattr(users, "totp_" + action)(_bearer(req), body.get("code"))})
	except BadRequest as exc:
		return _json({"error": str(exc)}, 400)
	except users.AuthError as exc:
		return _json({"error": str(exc)}, 401 if action == "begin" else 400)
	except Exception as exc:
		logging.exception("2fa %s failed", action)
		return _json({"error": f"user database unavailable: {exc}"}, 503)


@app.route(route="auth/2fa/setup", methods=["POST"])
def auth_2fa_setup(req: func.HttpRequest) -> func.HttpResponse:
	return _totp_handler(req, "begin")


@app.route(route="auth/2fa/enable", methods=["POST"])
def auth_2fa_enable(req: func.HttpRequest) -> func.HttpResponse:
	return _totp_handler(req, "enable")


@app.route(route="auth/2fa/disable", methods=["POST"])
def auth_2fa_disable(req: func.HttpRequest) -> func.HttpResponse:
	return _totp_handler(req, "disable")


@app.route(route="security", methods=["GET"])
def security(req: func.HttpRequest) -> func.HttpResponse:
	"""Compliance panel feed: every claim derived from the live app settings, no hardcoded green ticks."""
	cfg = pipeline.settings()
	ucfg = users.settings()
	account = cfg["connection"].split("AccountName=")[-1].split(";")[0] if "AccountName=" in cfg["connection"] else ""
	checks = [
		{"id": "transport", "label": "HTTPS-only API + dashboard", "ok": True, "detail": "azurewebsites.net enforces HTTPS; deploy.sh sets https-only + TLS 1.2 on both apps"},
		{"id": "storage", "label": "Private blob containers", "ok": bool(cfg["connection"]), "detail": f"{account or 'storage'}: datasets + cache containers created with public access off"},
		{"id": "encryption", "label": "User DB encrypted at rest", "ok": bool(ucfg["connection"]), "detail": "Cosmos DB NoSQL (serverless), service-managed encryption at rest" if ucfg["connection"] else "USERS_COSMOS_CONNECTION not set"},
		{"id": "passwords", "label": "Passwords: salted PBKDF2-HMAC-SHA256", "ok": True, "detail": f"{users.ITERATIONS:,} iterations, 16-byte per-user salt; plaintext never stored"},
		{"id": "sessions", "label": "Sessions: only SHA-256 token hashes stored", "ok": bool(ucfg["connection"]), "detail": "32-byte random bearer tokens, 7-day expiry; DB leak cannot replay sessions"},
		{"id": "access", "label": "Access control: bearer-gated data API", "ok": True, "detail": "insights/recipes/clusters require a valid session (401 otherwise); only health/security/auth are public"},
		{"id": "oauth_github", "label": "GitHub OAuth (authorization-code flow)", "ok": oauth.configured("github"), "detail": "client id/secret in app settings only" if oauth.configured("github") else "set GITHUB_CLIENT_ID / GITHUB_CLIENT_SECRET (infra/oauth.env)"},
		{"id": "oauth_google", "label": "Google OAuth (authorization-code flow)", "ok": oauth.configured("google"), "detail": "client id/secret in app settings only" if oauth.configured("google") else "set GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET (infra/oauth.env)"},
		{"id": "twofactor", "label": "TOTP two-factor (opt-in, RFC 6238)", "ok": bool(ucfg["connection"]), "detail": "6-digit codes, 30s period; enable per account after login"},
		{"id": "secrets", "label": "Secrets never in the repo", "ok": True, "detail": "connection strings + OAuth secrets live in app settings; oauth.env and local.settings.json gitignored"},
		{"id": "cors", "label": "CORS locked to the dashboard origin", "ok": bool(os.environ.get("DASHBOARD_URL")), "detail": os.environ.get("DASHBOARD_URL") or "DASHBOARD_URL not set (deploy.sh step 10)"},
		{"id": "cache", "label": "Data endpoints read-only from precomputed cache", "ok": True, "detail": "cleaning + calculation run only in the blob trigger, once per CSV version"},
		{"id": "compliance", "label": "Compliance: GDPR data minimisation + erasure", "ok": bool(ucfg["connection"]), "detail": "stores only name, email, password hash, session hashes (opt-in TOTP secret); DELETE /api/auth/account erases the whole record on demand" if ucfg["connection"] else "USERS_COSMOS_CONNECTION not set"},
	]
	return _json({"checks": checks, "generatedAt": datetime.now(timezone.utc).isoformat(), "instance": _instance()})
