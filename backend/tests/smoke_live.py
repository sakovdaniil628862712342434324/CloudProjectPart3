"""Live Azure smoke test for the deployed Phase 3 stack. Run ON THE VPS after infra/deploy.sh succeeds.

Run: ~/phase3/venv/bin/python backend/tests/smoke_live.py   (from the repo root)
Reads infra/deployment-outputs.json for the live API URL, then verifies against REAL Azure:
health (blob + cache), security panel (real config), auth gate, register/login/me/logout against real
Cosmos DB, TOTP setup/enable/login-verify/disable, diet filter + search + sort + pagination + clusters,
and v2/v3 dataset uploads through the REAL Event Grid blob trigger (exactly one rebuild per version,
manifest builtAt changes once, then stays stable). Ends by restoring All_Diets.csv (v1) and erasing the
smoke account through DELETE /api/auth/account (real GDPR erasure). Prints PASS/FAIL per check; exits
nonzero on any failure. Re-runnable: an interrupted run leaves the account deletable via the same endpoint.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

import twofactor

OUTPUTS = json.loads((ROOT / "infra" / "deployment-outputs.json").read_text())
API = OUTPUTS["functionApiUrl"].rstrip("/")
RG = OUTPUTS["resourceGroup"]
STORAGE = OUTPUTS["storageAccount"]
EMAIL = "smoke-phase3@example.com"
PASSWORD = "smoke-secret-1"
FAILURES = []
TOKEN = None


def check(name, ok, detail=""):
	print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""), flush=True)
	if not ok:
		FAILURES.append(name)


def call(endpoint, method="GET", token=None, body=None, timeout=120):
	req = urllib.request.Request(API + "/" + endpoint, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Accept": "application/json", "Content-Type": "application/json", **({"Authorization": "Bearer " + token} if token else {})})
	try:
		with urllib.request.urlopen(req, timeout=timeout) as resp:
			status, body = resp.status, json.loads(resp.read() or b"{}")
	except urllib.error.HTTPError as exc:
		status, body = exc.code, json.loads(exc.read() or b"{}")
	global TOKEN
	if isinstance(body, dict) and body.get("token"):
		TOKEN = body["token"]
	return status, body


def health():
	status, body = call("health")
	assert status == 200, f"health {status}: {body}"
	return body


def upload(csv_name):
	subprocess.run(["bash", str(ROOT / "infra" / "upload-dataset.sh"), str(ROOT / "data" / csv_name), STORAGE, RG], check=True)


def wait_version(old_version, clean_rows, timeout_s=300):
	"""Poll health until the trigger-built cache switches to a NEW version with the expected row count."""
	deadline = time.time() + timeout_s
	while time.time() < deadline:
		h = health()
		if h.get("cacheUpToDate") and h.get("cacheVersion") != old_version and h.get("cacheCleanRows") == clean_rows:
			return h
		time.sleep(5)
	raise AssertionError(f"cache never rebuilt to {clean_rows} rows within {timeout_s}s (still {h.get('cacheVersion')}, {h.get('cacheCleanRows')} rows)")


def cleanup():
	"""Best-effort GDPR erasure of the smoke account after a crash so the next run starts clean."""
	if not TOKEN:
		return
	status, _ = call("auth/me", token=TOKEN)
	if status == 401:
		status, login = call("auth/login", "POST", body={"email": EMAIL, "password": PASSWORD})
		if status != 200 or login.get("twoFactorRequired"):
			print("CLEANUP: cannot erase smoke account (no usable session; TOTP left on?)", flush=True)
			return
	status, dele = call("auth/account", "DELETE", token=TOKEN)
	print(f"CLEANUP: smoke account erasure -> {status} {dele}", flush=True)


def main():
	print(f"LIVE smoke against {API}  (RG {RG}, storage {STORAGE})", flush=True)

	# 1. Health + security from the real deployment.
	h = health()
	check("health: blob reachable, cache up to date, 7806 rows", h["blobReachable"] and h["cacheUpToDate"] and h["cacheCleanRows"] == 7806, str(h))
	check("health: real Azure instance + Cosmos configured", h["instance"]["app"] != "local" and h["userDbConfigured"], str(h["instance"]))
	v1 = h["cacheVersion"]
	status, sec = call("security")
	checks = {c["id"]: c for c in sec["checks"]}
	check("security: storage + encryption + sessions + access + cors live-green", status == 200 and all(checks[k]["ok"] for k in ["storage", "encryption", "sessions", "access", "cors"]), str({k: checks[k]["ok"] for k in checks}))
	check("security: GDPR erasure claim live-green", checks["compliance"]["ok"] and "DELETE /api/auth/account" in checks["compliance"]["detail"], checks["compliance"]["detail"])
	check("security: cache claim + real dashboard origin", checks["cache"]["ok"] and OUTPUTS["dashboardUrl"].replace("https://", "") in checks["cors"]["detail"], checks["cors"]["detail"])

	# 2. Auth gate + real Cosmos user lifecycle.
	check("insights without token -> 401", call("insights")[0] == 401)
	status, reg = call("auth/register", "POST", body={"email": EMAIL, "password": PASSWORD, "name": "Live Smoke"})
	if status == 400 and "already exists" in reg.get("error", ""):
		status, reg = call("auth/login", "POST", body={"email": EMAIL, "password": PASSWORD})
		check("existing smoke account login", status == 200 and reg.get("token"), str(reg))
	else:
		check("register against real Cosmos", status == 200 and reg.get("token") and reg["user"]["provider"] == "password", str(reg))
	token = reg["token"]
	status, me = call("auth/me", token=token)
	check("me", status == 200 and me["user"]["email"] == EMAIL)
	check("wrong password -> 401", call("auth/login", "POST", body={"email": EMAIL, "password": "wrongwrong1"})[0] == 401)
	status, _ = call("auth/logout", "POST", token=token, body={})
	check("logout revokes session", status == 200 and call("auth/me", token=token)[0] == 401)
	status, login = call("auth/login", "POST", body={"email": EMAIL, "password": PASSWORD})
	check("login (no 2fa: smoke account is deleted at the end of every run)", status == 200 and login.get("token"), str(login))
	token = login["token"]

	# 3. Data endpoints from the precomputed cache.
	status, first = call("insights", token=token)
	status2, second = call("insights", token=token)
	check("insights 7806 + cache layers", status == 200 and first["data"]["summary"]["recipes"] == 7806 and second["meta"]["cache"] in ("blob", "memory"), f'{first["meta"]["cache"]}/{second["meta"]["cache"]}')
	check("meta dataset version matches health", first["meta"]["dataset"]["cacheVersion"] == v1)
	status, keto = call("insights?diet=keto", token=token)
	check("diet filter keto 1512", status == 200 and keto["data"]["summary"]["recipes"] == 1512, str(keto.get("data", {}).get("summary")))
	status, search = call("recipes?search=chicken&pageSize=100", token=token)
	check("keyword search chicken", status == 200 and search["data"]["total"] > 0 and all("chicken" in (r["name"] + r["diet"] + r["cuisine"]).lower() for r in search["data"]["items"]))
	status, p1 = call("recipes?page=1&pageSize=10&sort=name&order=asc", token=token)
	status, p2 = call("recipes?page=2&pageSize=10&sort=name&order=asc", token=token)
	check("pagination + sort", status == 200 and p2["data"]["page"] == 2 and p1["data"]["total"] == 7806 and p1["data"]["items"][0]["name"] <= p2["data"]["items"][0]["name"])
	status, cl = call("clusters?k=5", token=token)
	check("clusters k=5 sum 7806", status == 200 and len(cl["data"]["clusters"]) == 5 and sum(c["size"] for c in cl["data"]["clusters"]) == 7806)
	check("bad diet -> 404", call("recipes?diet=carnivore", token=token)[0] == 404)
	check("bad page -> 400", call("recipes?page=abc", token=token)[0] == 400)

	# 4. TOTP against real Cosmos (fresh enroll every run; always disabled at the end so re-runs work).
	status, setup = call("auth/2fa/setup", "POST", token=token, body={})
	check("2fa setup", status == 200 and setup["uri"].startswith("otpauth://totp/"))
	secret = setup["secret"]
	status, en = call("auth/2fa/enable", "POST", token=token, body={"code": twofactor.code(secret)})
	check("2fa enable", status == 200 and en["user"]["twoFactor"] is True)
	status, pend = call("auth/login", "POST", body={"email": EMAIL, "password": PASSWORD})
	check("login now requires 2fa", status == 200 and pend.get("twoFactorRequired") and pend.get("pending"))
	status, ver = call("auth/2fa/verify", "POST", body={"email": EMAIL, "pending": pend["pending"], "code": twofactor.code(secret)})
	check("2fa verify -> session", status == 200 and ver.get("token") and call("auth/me", token=ver["token"])[0] == 200)
	status, dis = call("auth/2fa/disable", "POST", token=ver["token"], body={"code": twofactor.code(secret)})
	check("2fa disable (leave account clean)", status == 200 and dis["user"]["twoFactor"] is False)
	token = ver["token"]

	# 5. REAL Event Grid trigger: v2 upload -> exactly one rebuild; stability afterwards.
	upload("All_Diets_v2.csv")
	h2 = wait_version(v1, 7806)
	v2 = h2["cacheVersion"]
	check("v2: trigger rebuilt once to new version", v2 != v1 and h2["cacheUpToDate"])
	status, i2 = call("insights", token=token)
	check("v2: insights served from new cache", status == 200 and i2["meta"]["dataset"]["cacheVersion"] == v2)
	time.sleep(20)
	h2b = health()
	check("v2: no second rebuild (builtAt stable)", h2b["cacheVersion"] == v2 and h2b["cacheBuiltAt"] == h2["cacheBuiltAt"])

	# 6. v3 upload -> 7706 clean rows (100 dirtier rows dropped by cleaning).
	upload("All_Diets_v3.csv")
	h3 = wait_version(v2, 7706)
	v3 = h3["cacheVersion"]
	check("v3: trigger rebuilt to 7706 rows", v3 != v2 and h3["cacheCleanRows"] == 7706)
	status, i3 = call("insights", token=token)
	check("v3: insights reflect 7706", status == 200 and i3["data"]["summary"]["recipes"] == 7706)

	# 7. Restore v1 for the demo baseline (re-upload = new etag = new version key; content is what matters).
	upload("All_Diets.csv")
	h1 = wait_version(v3, 7806)
	check("v1 restored (7806 rows, cache up to date)", h1["cacheVersion"] != v3 and h1["cacheUpToDate"] and h1["cacheCleanRows"] == 7806)

	# 8. GDPR erasure through the real API: the account document (hashes, sessions, TOTP) is deleted from real Cosmos.
	status, dele = call("auth/account", "DELETE", token=token)
	check("account erased via DELETE /api/auth/account (GDPR)", status == 200 and dele.get("ok") and dele.get("deleted") == EMAIL, str(dele))
	check("erasure kills the session", call("auth/me", token=token)[0] == 401)
	check("erasure kills the login (re-runnable smoke)", call("auth/login", "POST", body={"email": EMAIL, "password": PASSWORD})[0] == 401)

	print(flush=True)
	if FAILURES:
		print(f"LIVE SMOKE FAILED: {len(FAILURES)} check(s): {FAILURES}")
		sys.exit(1)
	print("LIVE SMOKE OK: deployed Azure stack fully verified (real Cosmos, real Event Grid, 3 dataset versions)")


if __name__ == "__main__":
	try:
		main()
	except BaseException:
		cleanup()
		raise
