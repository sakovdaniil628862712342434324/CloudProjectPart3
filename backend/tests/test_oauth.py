"""OAuth web flows: state lifecycle, code exchange, email fallback, dashboard redirect (network faked)."""
import urllib.parse

import pytest

import oauth


@pytest.fixture
def configured(monkeypatch):
	monkeypatch.setenv("GITHUB_CLIENT_ID", "cid123")
	monkeypatch.setenv("GITHUB_CLIENT_SECRET", "secret456")
	monkeypatch.setenv("GOOGLE_CLIENT_ID", "gid123.apps.googleusercontent.com")
	monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "gsecret456")
	monkeypatch.setenv("OAUTH_REDIRECT_BASE", "https://func.example.net/api")
	monkeypatch.setenv("DASHBOARD_URL", "https://web.example.net")
	oauth._states.clear()


def _state_of(url):
	return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))["state"]


def test_start_builds_authorize_url_with_state(configured):
	url = oauth.start("github")
	assert url.startswith("https://github.com/login/oauth/authorize?")
	q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
	assert q["client_id"] == "cid123"
	assert q["redirect_uri"] == "https://func.example.net/api/auth/github/callback"
	assert q["scope"] == "read:user user:email"
	assert q["state"] in oauth._states


def test_google_start_builds_authorize_url(configured):
	url = oauth.start("google")
	assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
	q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
	assert q["client_id"] == "gid123.apps.googleusercontent.com"
	assert q["redirect_uri"] == "https://func.example.net/api/auth/google/callback"
	assert q["response_type"] == "code" and q["scope"] == "openid email profile"
	assert q["state"] in oauth._states


def test_start_unconfigured_raises(monkeypatch):
	assert not oauth.configured("github") and not oauth.configured("google")
	with pytest.raises(RuntimeError):
		oauth.start("github")
	with pytest.raises(RuntimeError):
		oauth.start("google")


def test_callback_exchanges_code_and_reads_profile(configured, monkeypatch):
	state = _state_of(oauth.start("github"))
	calls = []

	def fake_post(url, payload, headers=None):
		calls.append(("post", url, payload))
		assert payload["client_id"] == "cid123" and payload["client_secret"] == "secret456" and payload["code"] == "code789"
		return {"access_token": "gho_token"}

	def fake_get(url, token):
		calls.append(("get", url, token))
		assert token == "gho_token"
		if url.endswith("/user"):
			return {"email": None, "name": "Daniil Sakov", "login": "daniil"}
		return [{"email": "daniil@example.com", "primary": True, "verified": True}, {"email": "other@example.com", "primary": False, "verified": True}]

	monkeypatch.setattr(oauth, "_post_json", fake_post)
	monkeypatch.setattr(oauth, "_get_json", fake_get)
	email, name = oauth.callback("github", "code789", state)
	assert email == "daniil@example.com" and name == "Daniil Sakov"
	assert state not in oauth._states  # single use
	assert [c[0] for c in calls] == ["post", "get", "get"]


def test_google_callback_exchanges_code_and_reads_userinfo(configured, monkeypatch):
	state = _state_of(oauth.start("google"))
	calls = []

	def fake_post(url, payload, headers=None):
		calls.append(("post", url, payload))
		assert url == "https://oauth2.googleapis.com/token"
		assert payload["client_id"] == "gid123.apps.googleusercontent.com" and payload["grant_type"] == "authorization_code" and payload["code"] == "gcode1"
		return {"access_token": "ya29.token"}

	def fake_get(url, token):
		calls.append(("get", url, token))
		assert url == "https://openidconnect.googleapis.com/v1/userinfo" and token == "ya29.token"
		return {"email": "daniil@gmail.com", "email_verified": True, "name": "Daniil G"}

	monkeypatch.setattr(oauth, "_post_json", fake_post)
	monkeypatch.setattr(oauth, "_get_json", fake_get)
	email, name = oauth.callback("google", "gcode1", state)
	assert email == "daniil@gmail.com" and name == "Daniil G"
	assert [c[0] for c in calls] == ["post", "get"]


def test_google_callback_rejects_unverified_email(configured, monkeypatch):
	state = _state_of(oauth.start("google"))
	monkeypatch.setattr(oauth, "_post_json", lambda *a, **k: {"access_token": "x"})
	monkeypatch.setattr(oauth, "_get_json", lambda *a, **k: {"email": "a@b.co", "email_verified": False})
	with pytest.raises(ValueError, match="not verified"):
		oauth.callback("google", "code", state)


def test_callback_rejects_bad_or_replayed_state(configured, monkeypatch):
	monkeypatch.setattr(oauth, "_post_json", lambda *a, **k: {"access_token": "x"})
	monkeypatch.setattr(oauth, "_get_json", lambda *a, **k: {"email": "a@b.co", "name": "X"})
	with pytest.raises(ValueError):
		oauth.callback("github", "code", "never-issued")
	state = _state_of(oauth.start("github"))
	oauth.callback("github", "code", state)
	with pytest.raises(ValueError):
		oauth.callback("github", "code", state)


def test_callback_expired_state(configured, monkeypatch):
	state = _state_of(oauth.start("github"))
	oauth._states[state] = 0  # expired
	with pytest.raises(ValueError):
		oauth.callback("github", "code", state)


def test_callback_github_error(configured, monkeypatch):
	state = _state_of(oauth.start("github"))
	monkeypatch.setattr(oauth, "_post_json", lambda *a, **k: {"error": "bad_verification_code"})
	with pytest.raises(ValueError, match="bad_verification_code"):
		oauth.callback("github", "code", state)


def test_dashboard_redirect_carries_token(configured):
	assert oauth.dashboard_redirect("tok123") == "https://web.example.net?token=tok123"

def test_callback_github_skips_unverified_primary_email(configured, monkeypatch):
	# A primary-but-unverified address must never authenticate; fall through to the verified one.
	state = _state_of(oauth.start("github"))
	monkeypatch.setattr(oauth, "_post_json", lambda *a, **k: {"access_token": "tok"})
	def fake_get(url, token):
		if url.endswith("/user/emails"):
			return [{"email": "spoof@evil.co", "primary": True, "verified": False}, {"email": "real@example.com", "primary": False, "verified": True}]
		return {"email": None, "name": None, "login": "ghuser"}
	monkeypatch.setattr(oauth, "_get_json", fake_get)
	email, name = oauth.callback("github", "code", state)
	assert email == "real@example.com" and name == "ghuser"


def test_callback_github_no_verified_email_rejected(configured, monkeypatch):
	# No verified address anywhere -> oauth_login must refuse (AuthError), never create a session.
	import users
	state = _state_of(oauth.start("github"))
	monkeypatch.setattr(oauth, "_post_json", lambda *a, **k: {"access_token": "tok"})
	monkeypatch.setattr(oauth, "_get_json", lambda url, token: [] if url.endswith("/user/emails") else {"email": None, "name": None, "login": "ghuser"})
	email, _ = oauth.callback("github", "code", state)
	assert email is None
	with pytest.raises(users.AuthError):
		users.oauth_login(email, "GH User", "github")


def test_google_callback_error_rejected(configured, monkeypatch):
	state = _state_of(oauth.start("google"))
	monkeypatch.setattr(oauth, "_post_json", lambda *a, **k: {"error": "invalid_grant", "error_description": "code expired"})
	with pytest.raises(ValueError, match="code expired"):
		oauth.callback("google", "bad", state)
