"""OAuth web flows (real authorization-code exchange, stdlib urllib only): GitHub + Google.

App settings:
  GITHUB_CLIENT_ID / GITHUB_CLIENT_SECRET   GitHub OAuth App
  GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET   Google OAuth client (Web application)
  OAUTH_REDIRECT_BASE   public API base, e.g. https://<func>.azurewebsites.net/api (callback = base + /auth/<provider>/callback)
  DASHBOARD_URL         where to send the browser after login, e.g. https://<web>.azurewebsites.net

State tokens are random with a 10 minute TTL, stored in Cosmos DB (oauthstate container) so any
Function instance can complete the callback; falls back to in-memory when Cosmos is not configured (unit tests).
EasyAuth-ready: users are keyed by verified email with a provider field, so switching the exchange
step to App Service EasyAuth later keeps every user document and session unchanged.
"""
import json
import os
import secrets
import threading
import time
import urllib.parse
import urllib.request

import users
from azure.cosmos import CosmosClient, PartitionKey
from azure.cosmos.exceptions import CosmosResourceNotFoundError

_states = {}
_lock = threading.Lock()
_state_container = None
STATE_TTL = 600


def _cosmos_states():
	global _state_container
	if not users.settings()["connection"]:
		return None
	if _state_container is None:
		cfg = users.settings()
		db = CosmosClient.from_connection_string(cfg["connection"]).create_database_if_not_exists(cfg["database"])
		_state_container = db.create_container_if_not_exists(id="oauthstate", partition_key=PartitionKey(path="/id"), default_ttl=STATE_TTL) # Cosmos TTL reaps abandoned states server-side
	return _state_container


def settings(provider):
	prefix = {"github": "GITHUB", "google": "GOOGLE"}[provider]
	return {"client_id": os.environ.get(prefix + "_CLIENT_ID", ""), "client_secret": os.environ.get(prefix + "_CLIENT_SECRET", ""), "redirect_base": os.environ.get("OAUTH_REDIRECT_BASE", ""), "dashboard": os.environ.get("DASHBOARD_URL", ""), }


def configured(provider):
	cfg = settings(provider)
	return bool(cfg["client_id"] and cfg["client_secret"] and cfg["redirect_base"])


def _redirect_uri(provider):
	return settings(provider)["redirect_base"].rstrip("/") + f"/auth/{provider}/callback"


def start(provider):
	cfg = settings(provider)
	if not configured(provider):
		raise RuntimeError(f"{provider} OAuth is not configured (set {provider.upper()}_CLIENT_ID, {provider.upper()}_CLIENT_SECRET, OAUTH_REDIRECT_BASE)")
	state = secrets.token_urlsafe(24)
	expiry = time.time() + STATE_TTL
	container = _cosmos_states()
	if container is not None:
		container.create_item({"id": state, "expiry": expiry})
	else:
		with _lock:
			now = time.time()
			for k in [k for k, v in _states.items() if v < now]:
				del _states[k]
			_states[state] = expiry
	if provider == "github":
		params = {"client_id": cfg["client_id"], "redirect_uri": _redirect_uri(provider), "scope": "read:user user:email", "state": state}
		return "https://github.com/login/oauth/authorize?" + urllib.parse.urlencode(params)
	params = {"client_id": cfg["client_id"], "redirect_uri": _redirect_uri(provider), "response_type": "code", "scope": "openid email profile", "state": state, "access_type": "online", "prompt": "select_account"}
	return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)


def _post_json(url, payload, headers=None):
	req = urllib.request.Request(url, data=urllib.parse.urlencode(payload).encode(), headers={"Accept": "application/json", **(headers or {})}, method="POST")
	with urllib.request.urlopen(req, timeout=30) as resp:
		return json.loads(resp.read())


def _get_json(url, token):
	req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "Accept": "application/json", "User-Agent": "nutritional-insights-phase3"})
	with urllib.request.urlopen(req, timeout=30) as resp:
		return json.loads(resp.read())


def _take_state(state):
	container = _cosmos_states()
	if container is not None:
		if not state:
			raise ValueError("invalid or expired OAuth state, start the login again")
		try:
			item = container.read_item(state, partition_key=state)
		except CosmosResourceNotFoundError:
			raise ValueError("invalid or expired OAuth state, start the login again")
		container.delete_item(state, partition_key=state) # single use: consume before validating so a replayed callback cannot pass
		expiry = item["expiry"]
	else:
		with _lock:
			expiry = _states.pop(state, None)
	if not expiry or expiry < time.time():
		raise ValueError("invalid or expired OAuth state, start the login again")


def callback(provider, code, state):
	"""Exchange the code and fetch the verified profile email. Returns (email, name)."""
	_take_state(state)
	cfg = settings(provider)
	if provider == "github":
		token_body = _post_json("https://github.com/login/oauth/access_token", {"client_id": cfg["client_id"], "client_secret": cfg["client_secret"], "code": code, "redirect_uri": _redirect_uri(provider)})
		access = token_body.get("access_token")
		if not access:
			raise ValueError("GitHub did not return an access token: " + token_body.get("error_description", token_body.get("error", "unknown error")))
		profile = _get_json("https://api.github.com/user", access)
		email = profile.get("email")
		if not email:
			# Only verified addresses may authenticate; prefer the verified primary, else any verified one.
			entries = [e for e in _get_json("https://api.github.com/user/emails", access) if e.get("verified")]
			primary = next((e for e in entries if e.get("primary")), None)
			email = (primary or (entries[0] if entries else {})).get("email")
		return email, profile.get("name") or profile.get("login")
	token_body = _post_json("https://oauth2.googleapis.com/token", {"client_id": cfg["client_id"], "client_secret": cfg["client_secret"], "code": code, "grant_type": "authorization_code", "redirect_uri": _redirect_uri(provider)})
	access = token_body.get("access_token")
	if not access:
		raise ValueError("Google did not return an access token: " + token_body.get("error_description", token_body.get("error", "unknown error")))
	profile = _get_json("https://openidconnect.googleapis.com/v1/userinfo", access)
	if not profile.get("email_verified"):
		raise ValueError("Google account email is not verified")
	return profile.get("email"), profile.get("name") or (profile.get("email") or "").split("@")[0]


def dashboard_redirect(token):
	base = settings("github")["dashboard"] or "/"
	sep = "&" if "?" in base else "?"
	return base + sep + urllib.parse.urlencode({"token": token})
