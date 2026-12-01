"""HTTP handlers: data endpoints require a Bearer session and read only the precomputed cache."""
import json

import azure.functions as func
import pytest

import cache
import function_app
import pipeline
import users
from fakeblob import FakeBlobServiceClient, FakeStore
from test_users import FakeContainer


@pytest.fixture
def env(monkeypatch, small_raw):
	import io

	buf = io.StringIO()
	small_raw.to_csv(buf, index=False)
	s = FakeStore()
	s.put_source(buf.getvalue().encode())
	monkeypatch.setenv("DIETS_STORAGE_CONNECTION", "AccountName=fake;AccountKey=x")
	monkeypatch.setattr(pipeline.BlobServiceClient, "from_connection_string", staticmethod(lambda *a, **k: FakeBlobServiceClient(s)))
	monkeypatch.setattr(cache.BlobServiceClient, "from_connection_string", staticmethod(lambda *a, **k: FakeBlobServiceClient(s)))
	monkeypatch.setattr(users, "_container", FakeContainer())
	cache.reset()
	pipeline.rebuild()
	token, user = users.register("test@example.com", "supersecret1", "Tester")
	return {"store": s, "token": token, "user": user}


def call(handler, token=None, method="GET", params=None, body=None):
	user_function = handler.build().get_user_function()
	headers = {"Authorization": "Bearer " + token} if token else {}
	req = func.HttpRequest(method=method, url="/api/test", headers=headers, params=params or {}, body=json.dumps(body).encode() if body is not None else b"")
	resp = user_function(req)
	payload = json.loads(resp.get_body()) if resp.get_body() else {}
	return resp.status_code, payload


def test_data_endpoints_require_login(env):
	for handler in (function_app.insights, function_app.recipes, function_app.clusters):
		status, body = call(handler)
		assert status == 401
		assert "log in" in body["error"] or "not logged in" in body["error"]
	status, _ = call(function_app.insights, token="bogus")
	assert status == 401


def test_insights_serves_cache_with_metadata(env):
	status, body = call(function_app.insights, token=env["token"])
	assert status == 200
	assert body["data"]["dietTypes"] == ["keto", "paleo", "vegan"]
	assert body["data"]["summary"]["recipes"] == 6
	meta = body["meta"]
	assert meta["cache"] in ("blob", "memory")
	assert meta["dataset"]["cacheVersion"]
	assert meta["dataset"]["blob"] == "All_Diets.csv"
	status2, body2 = call(function_app.insights, token=env["token"])
	assert body2["meta"]["cache"] == "memory"  # second call: warm in-process layer


def test_recipes_filters_and_pagination(env):
	assert call(function_app.recipes, token=env["token"], params={"pageSize": "500"})[0] == 400
	assert call(function_app.recipes, token=env["token"], params={"page": "abc"})[0] == 400
	assert call(function_app.recipes, token=env["token"], params={"sort": "sugar"})[0] == 400
	status, body = call(function_app.recipes, token=env["token"], params={"diet": "vegan", "search": "soup", "page": "1", "pageSize": "5"})
	assert status == 200
	assert body["data"]["total"] == 1 and body["data"]["items"][0]["name"] == "Lentil Soup"
	assert body["meta"]["filters"]["diet"] == "vegan"
	status, body = call(function_app.recipes, token=env["token"], params={"diet": "carnivore"})
	assert status == 404


def test_clusters_from_cache(env):
	assert call(function_app.clusters, token=env["token"], params={"k": "9"})[0] == 400
	status, body = call(function_app.clusters, token=env["token"], params={"k": "2"})
	assert status == 200 and body["data"]["k"] == 2
	assert sum(c["size"] for c in body["data"]["clusters"]) == 6


def test_register_login_me_logout_flow(env):
	status, body = call(function_app.auth_register, method="POST", body={"email": "new@example.com", "password": "supersecret1", "name": "New User"})
	assert status == 200 and body["token"] and body["user"]["name"] == "New User"
	status, body = call(function_app.auth_login, method="POST", body={"email": "new@example.com", "password": "supersecret1"})
	assert status == 200
	token = body["token"]
	status, body = call(function_app.auth_me, token=token)
	assert status == 200 and body["user"]["email"] == "new@example.com"
	status, _ = call(function_app.auth_logout, token=token, method="POST", body={})
	assert status == 200
	assert call(function_app.auth_me, token=token)[0] == 401


def test_login_wrong_password_is_401(env):
	status, body = call(function_app.auth_login, method="POST", body={"email": "test@example.com", "password": "wrongwrong"})
	assert status == 401


def test_register_duplicate_is_400(env):
	status, body = call(function_app.auth_register, method="POST", body={"email": "test@example.com", "password": "supersecret1", "name": "Dup"})
	assert status == 400 and "already exists" in body["error"]


def test_health_is_public_and_reports_cache(env):
	status, body = call(function_app.health)
	assert status == 200
	assert body["blobReachable"] is True
	assert body["cacheUpToDate"] is True
	assert body["cacheCleanRows"] == 6
	assert body["userDbConfigured"] is False  # env fixture fakes the container but no connection string
	assert body["githubOAuthConfigured"] is False


def test_health_degraded_without_storage(monkeypatch):
	monkeypatch.delenv("DIETS_STORAGE_CONNECTION", raising=False)
	cache.reset()
	status, body = call(function_app.health)
	assert status == 503 and body["blobReachable"] is False


def test_no_recompute_on_http_path(env, monkeypatch):
	def boom(*a, **k):
		raise AssertionError("HTTP path must never clean or compute")

	monkeypatch.setattr(pipeline.analysis, "clean", boom)
	monkeypatch.setattr(pipeline.analysis, "insights", boom)
	monkeypatch.setattr(pipeline.analysis, "clusters", boom)
	assert call(function_app.insights, token=env["token"])[0] == 200
	assert call(function_app.recipes, token=env["token"])[0] == 200
	assert call(function_app.clusters, token=env["token"], params={"k": "2"})[0] == 200


def test_missing_storage_is_503_for_data(monkeypatch, small_raw):
	import io

	buf = io.StringIO()
	small_raw.to_csv(buf, index=False)
	s = FakeStore()
	s.put_source(buf.getvalue().encode())
	monkeypatch.setenv("DIETS_STORAGE_CONNECTION", "AccountName=fake;AccountKey=x")
	monkeypatch.setattr(pipeline.BlobServiceClient, "from_connection_string", staticmethod(lambda *a, **k: FakeBlobServiceClient(s)))
	monkeypatch.setattr(cache.BlobServiceClient, "from_connection_string", staticmethod(lambda *a, **k: FakeBlobServiceClient(s)))
	monkeypatch.setattr(users, "_container", FakeContainer())
	cache.reset()
	pipeline.rebuild()
	token, _ = users.register("test@example.com", "supersecret1", "Tester")
	monkeypatch.delenv("DIETS_STORAGE_CONNECTION", raising=False)
	cache.reset()
	status, body = call(function_app.insights, token=token)
	assert status == 503 and "DIETS_STORAGE_CONNECTION" in body["error"]


def test_security_panel_reports_live_config(env, monkeypatch):
	status, body = call(function_app.security)
	assert status == 200
	checks = {c["id"]: c for c in body["checks"]}
	assert checks["storage"]["ok"] is True and "fake" in checks["storage"]["detail"]
	assert checks["encryption"]["ok"] is False  # no USERS_COSMOS_CONNECTION in the test env
	assert checks["oauth_github"]["ok"] is False and checks["oauth_google"]["ok"] is False
	assert checks["access"]["ok"] is True  # bearer gating is enforced in code
	assert checks["compliance"]["ok"] is False  # erasure needs the user DB
	monkeypatch.setenv("USERS_COSMOS_CONNECTION", "AccountEndpoint=https://x;AccountKey=y")
	monkeypatch.setenv("GITHUB_CLIENT_ID", "cid")
	monkeypatch.setenv("GITHUB_CLIENT_SECRET", "sec")
	monkeypatch.setenv("OAUTH_REDIRECT_BASE", "https://func.example.net/api")
	status, body = call(function_app.security)
	checks = {c["id"]: c for c in body["checks"]}
	assert checks["encryption"]["ok"] is True and checks["oauth_github"]["ok"] is True and checks["oauth_google"]["ok"] is False
	assert checks["compliance"]["ok"] is True and "DELETE /api/auth/account" in checks["compliance"]["detail"]


def test_2fa_login_flow_over_http(env):
	import twofactor

	setup_status, setup = call(function_app.auth_2fa_setup, token=env["token"], method="POST", body={})
	assert setup_status == 200 and setup["secret"] and setup["uri"].startswith("otpauth://totp/")
	status, body = call(function_app.auth_2fa_enable, token=env["token"], method="POST", body={"code": twofactor.code(setup["secret"])})
	assert status == 200 and body["user"]["twoFactor"] is True
	status, body = call(function_app.auth_login, method="POST", body={"email": "test@example.com", "password": "supersecret1"})
	assert status == 200 and body["twoFactorRequired"] is True and body["pending"]
	status, body = call(function_app.auth_2fa_verify, method="POST", body={"email": "test@example.com", "pending": body["pending"], "code": twofactor.code(setup["secret"])})
	assert status == 200 and body["token"] and body["user"]["twoFactor"] is True
	assert call(function_app.auth_me, token=body["token"])[0] == 200


def test_2fa_verify_bad_code_is_401(env):
	import twofactor

	_, setup = call(function_app.auth_2fa_setup, token=env["token"], method="POST", body={})
	call(function_app.auth_2fa_enable, token=env["token"], method="POST", body={"code": twofactor.code(setup["secret"])})
	_, body = call(function_app.auth_login, method="POST", body={"email": "test@example.com", "password": "supersecret1"})
	status, body = call(function_app.auth_2fa_verify, method="POST", body={"email": "test@example.com", "pending": body["pending"], "code": "abcdef"})
	assert status == 401


def test_google_start_unconfigured_is_503(env):
	status, body = call(function_app.auth_google_start)
	assert status == 503 and "GOOGLE_CLIENT_ID" in body["error"]


def test_google_start_redirects_when_configured(env, monkeypatch):
	monkeypatch.setenv("GOOGLE_CLIENT_ID", "gid")
	monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "gsec")
	monkeypatch.setenv("OAUTH_REDIRECT_BASE", "https://func.example.net/api")
	user_function = function_app.auth_google_start.build().get_user_function()
	resp = user_function(func.HttpRequest(method="GET", url="/api/auth/google/start", params={}, body=b""))
	assert resp.status_code == 302
	assert resp.headers["Location"].startswith("https://accounts.google.com/o/oauth2/v2/auth?")


def test_delete_account_over_http(env):
	status, body = call(function_app.auth_delete_account, method="DELETE")
	assert status == 401  # no bearer: nothing to erase
	status, body = call(function_app.auth_delete_account, token=env["token"], method="DELETE")
	assert status == 200 and body["ok"] is True and body["deleted"] == "test@example.com"
	assert call(function_app.auth_me, token=env["token"])[0] == 401
	assert call(function_app.auth_login, method="POST", body={"email": "test@example.com", "password": "supersecret1"})[0] == 401
	status, body = call(function_app.auth_register, method="POST", body={"email": "test@example.com", "password": "supersecret1", "name": "Reborn"})
	assert status == 200 and body["user"]["name"] == "Reborn"  # email free again after erasure
