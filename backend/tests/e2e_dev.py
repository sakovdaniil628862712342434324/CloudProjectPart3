"""Full-stack E2E on the VPS without Azure: real dev_server HTTP + real frontend + faked blob/Cosmos backends.

Run: ~/phase3/venv/bin/python backend/tests/e2e_dev.py   (from the repo root; needs the dev venv only)
Starts dev_server.py on 127.0.0.1:7071 with FakeStore (seeded from data/All_Diets.csv) and FakeContainer,
serves frontend/ on 127.0.0.1:4280 with config.js pointing at the API, then exercises the whole stack:
health, security panel, register/login/me/logout, TOTP setup/enable/login-verify, diet filter, keyword
search, sort, pagination, clusters, 401 gating, GDPR account erasure, and a v2 source upload -> exactly one cache rebuild.
Every check prints PASS/FAIL; exits nonzero on any failure. No Azure resources are touched.
"""
import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(HERE))

import dev_server
from fakeblob import FakeBlobServiceClient, FakeStore
from test_users import FakeContainer

API_PORT = 7071
WEB_PORT = 4280
API = f"http://127.0.0.1:{API_PORT}/api"
WEB = f"http://127.0.0.1:{WEB_PORT}"
FAILURES = []


def check(name, ok, detail=""):
	print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
	if not ok:
		FAILURES.append(name)


def call(endpoint, method="GET", token=None, body=None):
	req = urllib.request.Request(API + "/" + endpoint, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Accept": "application/json", "Content-Type": "application/json", **({"Authorization": "Bearer " + token} if token else {})})
	try:
		with urllib.request.urlopen(req, timeout=60) as resp:
			return resp.status, json.loads(resp.read() or b"{}")
	except urllib.error.HTTPError as exc:
		return exc.code, json.loads(exc.read() or b"{}")


def main():
	import cache
	import pipeline
	import users

	# Wire the fakes exactly like the unit tests, then seed the REAL 7806-row dataset.
	store = FakeStore()
	store.put_source((ROOT / "data" / "All_Diets.csv").read_bytes())
	pipeline.BlobServiceClient.from_connection_string = staticmethod(lambda *a, **k: FakeBlobServiceClient(store))
	cache.BlobServiceClient.from_connection_string = staticmethod(lambda *a, **k: FakeBlobServiceClient(store))
	users._container = FakeContainer()
	os.environ["DIETS_STORAGE_CONNECTION"] = "AccountName=e2edev;AccountKey=x"
	os.environ["OAUTH_REDIRECT_BASE"] = API
	os.environ["DASHBOARD_URL"] = WEB
	cache.reset()

	# API server (real dev_server dispatch into the real function handlers).
	dev_server.load_settings = lambda: None  # settings already wired above; skip local.settings.json
	dev_server.Handler.routes = dev_server.build_routes()
	api_server = ThreadingHTTPServer(("127.0.0.1", API_PORT), dev_server.Handler)
	threading.Thread(target=api_server.serve_forever, daemon=True).start()

	# Static frontend server with a config.js that points at the local API (no repo file is modified).
	frontend = ROOT / "frontend"

	class WebHandler(SimpleHTTPRequestHandler):
		def __init__(self, *a, **k):
			super().__init__(*a, directory=str(frontend), **k)

		def do_GET(self):
			if self.path.split("?")[0] == "/js/config.js":
				payload = f'window.APP_CONFIG = {{ apiBaseUrl: "{API}" }};'.encode()
				self.send_response(200)
				self.send_header("Content-Type", "application/javascript")
				self.send_header("Content-Length", str(len(payload)))
				self.end_headers()
				self.wfile.write(payload)
				return
			super().do_GET()

		def log_message(self, *a):
			pass

	web_server = ThreadingHTTPServer(("127.0.0.1", WEB_PORT), WebHandler)
	threading.Thread(target=web_server.serve_forever, daemon=True).start()
	print(f"API on {API}  ·  dashboard on {WEB}  (VPS-local, faked storage/Cosmos)")

	# 1. Health: public; first read cold-builds the cache exactly once (documented "rebuild" fallback).
	status, health = call("health")
	check("health ok, cache cold-built once", status == 200 and health["blobReachable"] is True and health["cacheUpToDate"] and health["cacheCleanRows"] == 7806)
	manifest = pipeline.rebuild(log=lambda m: print("   rebuild:", m))
	check("rebuild idempotent, clean rows == 7806", manifest["cleanRows"] == 7806 and manifest["version"] == health["cacheVersion"], str(manifest["cleanRows"]))
	status, health = call("health")
	check("health ok + cache up to date", status == 200 and health["cacheUpToDate"] and health["cacheVersion"] == manifest["version"])
	v1 = health["cacheVersion"]

	# 2. Frontend served with local config.
	with urllib.request.urlopen(WEB + "/", timeout=10) as resp:
		html = resp.read().decode()
	check("dashboard html served", resp.status == 200 and "loginScreen" in html and "securityChecks" in html)
	with urllib.request.urlopen(WEB + "/js/config.js", timeout=10) as resp:
		cfg_js = resp.read().decode()
	check("config.js points at local API", API in cfg_js)
	with urllib.request.urlopen(WEB + "/js/app.js", timeout=10) as resp:
		check("app.js served", resp.status == 200 and b"auth/2fa/verify" in resp.read())

	# 3. Security panel: live config, OAuth honestly unconfigured.
	status, sec = call("security")
	checks = {c["id"]: c for c in sec["checks"]}
	check("security panel live feed", status == 200 and checks["storage"]["ok"] and "e2edev" in checks["storage"]["detail"] and checks["cors"]["ok"] and checks["oauth_github"]["ok"] is False)

	# 4. Data endpoints gated.
	status, _ = call("insights")
	check("insights without token -> 401", status == 401)

	# 5. Register / me / logout / login.
	status, reg = call("auth/register", "POST", body={"email": "e2e@example.com", "password": "supersecret1", "name": "E2E Runner"})
	check("register", status == 200 and reg["token"] and reg["user"]["provider"] == "password")
	token = reg["token"]
	status, me = call("auth/me", token=token)
	check("me", status == 200 and me["user"]["email"] == "e2e@example.com")
	status, _ = call("auth/logout", "POST", token=token, body={})
	check("logout", status == 200 and call("auth/me", token=token)[0] == 401)
	status, login = call("auth/login", "POST", body={"email": "e2e@example.com", "password": "supersecret1"})
	check("login", status == 200 and login["token"])
	token = login["token"]
	check("wrong password -> 401", call("auth/login", "POST", body={"email": "e2e@example.com", "password": "wrongwrong1"})[0] == 401)

	# 6. Data over HTTP: cache layers + meta.
	status, first = call("insights", token=token)
	status2, second = call("insights", token=token)
	check("insights 7806 + cache layers", status == 200 and first["data"]["summary"]["recipes"] == 7806 and first["meta"]["cache"] == "blob" and second["meta"]["cache"] == "memory")
	check("meta dataset version matches", first["meta"]["dataset"]["cacheVersion"] == v1)

	# 7. TOTP over HTTP: setup -> enable -> login requires code -> verify.
	import twofactor
	status, setup = call("auth/2fa/setup", "POST", token=token, body={})
	check("2fa setup", status == 200 and setup["uri"].startswith("otpauth://totp/"))
	status, en = call("auth/2fa/enable", "POST", token=token, body={"code": twofactor.code(setup["secret"])})
	check("2fa enable", status == 200 and en["user"]["twoFactor"] is True)
	status, pend = call("auth/login", "POST", body={"email": "e2e@example.com", "password": "supersecret1"})
	check("login now requires 2fa", status == 200 and pend["twoFactorRequired"] and pend["pending"])
	status, ver = call("auth/2fa/verify", "POST", body={"email": "e2e@example.com", "pending": pend["pending"], "code": twofactor.code(setup["secret"])})
	check("2fa verify -> session", status == 200 and ver["token"] and call("auth/me", token=ver["token"])[0] == 200)
	status, dis = call("auth/2fa/disable", "POST", token=ver["token"], body={"code": twofactor.code(setup["secret"])})
	check("2fa disable", status == 200 and dis["user"]["twoFactor"] is False)

	# 7b. GDPR erasure over HTTP: delete the account, prove every session dies, re-register to continue.
	status, dele = call("auth/account", "DELETE", token=ver["token"])
	check("account deleted (GDPR erasure)", status == 200 and dele["ok"] and dele["deleted"] == "e2e@example.com")
	check("erasure kills all sessions", call("auth/me", token=ver["token"])[0] == 401 and call("auth/me", token=token)[0] == 401)
	check("erasure kills the login", call("auth/login", "POST", body={"email": "e2e@example.com", "password": "supersecret1"})[0] == 401)
	status, reg2 = call("auth/register", "POST", body={"email": "e2e@example.com", "password": "supersecret1", "name": "E2E Runner"})
	check("email reusable after erasure", status == 200 and reg2["token"])
	token = reg2["token"]

	# 7c. OAuth over HTTP with faked provider exchange: start redirect, callback -> session, TOTP enforcement.
	import oauth

	class _NoRedirect(urllib.request.HTTPRedirectHandler):
		def redirect_request(self, req, fp, code, msg, headers, newurl):
			return None

	opener = urllib.request.build_opener(_NoRedirect)

	def raw(endpoint):
		try:
			resp = opener.open(API + "/" + endpoint, timeout=30)
			return resp.status, dict(resp.headers), resp.read()
		except urllib.error.HTTPError as exc:
			return exc.code, dict(exc.headers), exc.read()

	os.environ["GITHUB_CLIENT_ID"] = "e2e-cid"
	os.environ["GITHUB_CLIENT_SECRET"] = "e2e-secret"
	status, headers, _ = raw("auth/github/start")
	loc = headers.get("Location", "")
	check("oauth start -> 302 to GitHub authorize", status == 302 and loc.startswith("https://github.com/login/oauth/authorize?") and "redirect_uri=" in loc)
	state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(loc).query))["state"]
	oauth._post_json = lambda url, payload, headers=None: {"access_token": "fake-access"}
	oauth._get_json = lambda url, token: {"email": "e2e@example.com", "name": "E2E Runner", "login": "e2erunner"}
	status, headers, _ = raw(f"auth/github/callback?code=fake-code&state={state}")
	loc = headers.get("Location", "")
	check("oauth callback -> dashboard with token", status == 302 and loc.startswith(WEB + "?token="))
	otoken = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(loc).query))["token"]
	status, ome = call("auth/me", token=otoken)
	check("oauth session works, provider kept", status == 200 and ome["user"]["email"] == "e2e@example.com" and ome["user"]["provider"] == "password")
	status, headers, _ = raw(f"auth/github/callback?code=fake-code&state={state}")
	check("oauth state replay rejected", status == 400)
	status, setup = call("auth/2fa/setup", "POST", token=otoken, body={})
	status, en = call("auth/2fa/enable", "POST", token=otoken, body={"code": twofactor.code(setup["secret"])})
	check("2fa re-enabled for oauth totp check", status == 200 and en["user"]["twoFactor"] is True)
	status, headers, _ = raw("auth/github/start")
	state2 = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(headers.get("Location", "")).query))["state"]
	status, headers, _ = raw(f"auth/github/callback?code=fake-code&state={state2}")
	loc = headers.get("Location", "")
	q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(loc).query))
	check("oauth callback with 2fa -> code step redirect", status == 302 and q.get("twofactor") == "1" and q.get("email") == "e2e@example.com" and q.get("pending"))
	status, ver2 = call("auth/2fa/verify", "POST", body={"email": q["email"], "pending": q["pending"], "code": twofactor.code(setup["secret"])})
	check("oauth 2fa verify -> session", status == 200 and ver2["token"] and call("auth/me", token=ver2["token"])[0] == 200)
	status, dis2 = call("auth/2fa/disable", "POST", token=ver2["token"], body={"code": twofactor.code(setup["secret"])})
	check("2fa disabled again", status == 200 and dis2["user"]["twoFactor"] is False)
	os.environ.pop("GITHUB_CLIENT_ID", None)
	os.environ.pop("GITHUB_CLIENT_SECRET", None)

	# 8. Interaction: diet filter, search, sort, pagination, clusters.
	status, keto = call("insights?diet=keto", token=token)
	check("diet filter keto", status == 200 and keto["data"]["summary"]["recipes"] == 1512, str(keto["data"]["summary"]["recipes"]))
	status, search = call("recipes?search=chicken&pageSize=100", token=token)
	check("keyword search chicken", status == 200 and search["data"]["total"] > 0 and all("chicken" in (r["name"] + r["diet"] + r["cuisine"]).lower() for r in search["data"]["items"]))
	status, page2 = call("recipes?page=2&pageSize=10&sort=name&order=asc", token=token)
	status, page1 = call("recipes?page=1&pageSize=10&sort=name&order=asc", token=token)
	check("pagination + sort", status == 200 and page2["data"]["page"] == 2 and page1["data"]["total"] == 7806 and page1["data"]["items"][0]["name"] <= page2["data"]["items"][0]["name"])
	status, cl = call("clusters?k=5", token=token)
	check("clusters k=5", status == 200 and len(cl["data"]["clusters"]) == 5 and sum(c["size"] for c in cl["data"]["clusters"]) == 7806)
	check("bad diet -> 404", call("recipes?diet=carnivore", token=token)[0] == 404)
	check("bad page -> 400", call("recipes?page=abc", token=token)[0] == 400)

	# 9. v2 upload -> exactly one rebuild, version changes once, reads reflect new data.
	store.put_source((ROOT / "data" / "All_Diets_v2.csv").read_bytes())
	manifest2 = pipeline.rebuild(log=lambda m: print("   rebuild:", m))  # what the blob trigger does
	check("v2 new version", manifest2["version"] != v1)
	status, h2 = call("health")
	check("health shows v2 once", status == 200 and h2["cacheVersion"] == manifest2["version"] and h2["cacheUpToDate"])
	status, i2 = call("insights", token=token)
	check("insights served from v2", status == 200 and i2["meta"]["dataset"]["cacheVersion"] == manifest2["version"])
	pipeline.rebuild()  # idempotent: same etag -> no new writes
	manifest3 = pipeline.rebuild()
	check("rebuild idempotent per version", manifest3["version"] == manifest2["version"] and manifest3["builtAt"] == manifest2["builtAt"])

	print()
	if FAILURES:
		print(f"E2E FAILED: {len(FAILURES)} check(s): {FAILURES}")
		sys.exit(1)
	print("E2E OK: full stack verified on the VPS (real HTTP + real frontend + faked Azure)")
	api_server.shutdown()
	web_server.shutdown()


if __name__ == "__main__":
	main()
