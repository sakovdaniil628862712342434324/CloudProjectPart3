"""User store + auth: Cosmos DB (NoSQL, serverless) with PBKDF2 password hashing and bearer sessions.

Cosmos DB encrypts all data at rest with service-managed keys by default; we never store a plaintext
password, only salt + PBKDF2-HMAC-SHA256 (600k iterations, OWASP 2023+ guidance). Session tokens are
random 32-byte secrets; the DB keeps only their SHA-256 hash, so a DB leak cannot replay sessions.
Opt-in TOTP two-factor (twofactor.py) guards password logins; OAuth users rely on their provider 2FA.

App settings:
  USERS_COSMOS_CONNECTION  Cosmos DB connection string (AccountEndpoint=...;AccountKey=...;)
  USERS_COSMOS_DATABASE    default "nutritionalinsights"
  USERS_COSMOS_CONTAINER   default "users", partition key /email
"""
import hashlib
import hmac
import os
import re
import secrets
import time
from datetime import datetime, timezone

from azure.cosmos import CosmosClient, PartitionKey
from azure.cosmos.exceptions import CosmosResourceNotFoundError

import twofactor

ITERATIONS = 600000
SESSION_TTL = 7 * 24 * 3600
PENDING_TTL = 300
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_container = None


class AuthError(ValueError):
	pass


class TwoFactorRequired(Exception):
	"""First factor verified but TOTP still needed; carries the short-lived pending token and the email."""
	def __init__(self, pending, email=""):
		super().__init__("two-factor code required")
		self.pending = pending
		self.email = email


def settings():
	return {"connection": os.environ.get("USERS_COSMOS_CONNECTION", ""), "database": os.environ.get("USERS_COSMOS_DATABASE", "nutritionalinsights"), "container": os.environ.get("USERS_COSMOS_CONTAINER", "users"), }


def users():
	global _container
	if _container is None:
		cfg = settings()
		if not cfg["connection"]:
			raise RuntimeError("no user database configured (set USERS_COSMOS_CONNECTION)")
		client = CosmosClient.from_connection_string(cfg["connection"])
		db = client.create_database_if_not_exists(cfg["database"])
		_container = db.create_container_if_not_exists(id=cfg["container"], partition_key=PartitionKey(path="/email"))
	return _container


def hash_password(password, salt=None):
	salt = salt or secrets.token_hex(16)
	dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), ITERATIONS)
	return salt, dk.hex()


def verify_password(password, salt, expected_hex):
	_, actual = hash_password(password, salt)
	return hmac.compare_digest(actual, expected_hex)


def _token_hash(token):
	return hashlib.sha256(token.encode()).hexdigest()


def _now():
	return int(time.time())


def _public(user):
	return {"email": user["email"], "name": user["name"], "provider": user.get("provider", "password"), "twoFactor": bool(user.get("totpEnabled")), "createdAt": user.get("createdAt"), }


def _new_session(user):
	token = secrets.token_urlsafe(32)
	user["sessions"] = [s for s in user.get("sessions", []) if s["expires"] > _now()]
	user["sessions"].append({"hash": _token_hash(token), "expires": _now() + SESSION_TTL})
	users().replace_item(user["id"], user)
	return token


def register(email, password, name):
	email = (email or "").strip().lower()
	name = (name or "").strip()
	if not EMAIL_RE.match(email):
		raise AuthError("enter a valid email address")
	if len(password or "") < 8:
		raise AuthError("password must be at least 8 characters")
	if not name or len(name) > 80:
		raise AuthError("enter your name (up to 80 characters)")
	c = users()
	try:
		c.read_item(email, partition_key=email)
		raise AuthError("an account with this email already exists, log in instead")
	except CosmosResourceNotFoundError:
		pass
	salt, pw = hash_password(password)
	user = {"id": email, "email": email, "name": name, "provider": "password", "salt": salt, "passwordHash": pw, "sessions": [], "createdAt": datetime.now(timezone.utc).isoformat(), }
	c.create_item(user)
	return _new_session(user), _public(user)


def login(email, password):
	email = (email or "").strip().lower()
	try:
		user = users().read_item(email, partition_key=email)
	except CosmosResourceNotFoundError:
		raise AuthError("wrong email or password")
	if user.get("provider") != "password" or not verify_password(password or "", user["salt"], user["passwordHash"]):
		raise AuthError("wrong email or password")
	if user.get("totpEnabled"):
		pending = secrets.token_urlsafe(24)
		user["pending"] = {"hash": _token_hash(pending), "expires": _now() + PENDING_TTL}
		users().replace_item(user["id"], user)
		raise TwoFactorRequired(pending)
	return _new_session(user), _public(user)


def _take_pending(user, pending):
	p = user.get("pending")
	if not p or not hmac.compare_digest(p["hash"], _token_hash(pending or "")) or p["expires"] <= _now():
		raise AuthError("two-factor step expired, log in again")
	user["pending"]["attempts"] = p.get("attempts", 0) + 1
	if user["pending"]["attempts"] > 5:
		del user["pending"]
		users().replace_item(user["id"], user)
		raise AuthError("too many attempts, log in again")


def totp_verify_login(email, pending, code):
	"""Second login step: check the 6-digit TOTP code against the pending token (max 5 attempts)."""
	email = (email or "").strip().lower()
	try:
		user = users().read_item(email, partition_key=email)
	except CosmosResourceNotFoundError:
		raise AuthError("wrong email or password")
	_take_pending(user, pending)
	ok = twofactor.verify(user.get("totpSecret", ""), code)
	if ok:
		del user["pending"]
	else:
		users().replace_item(user["id"], user)  # persist the attempt counter
		raise AuthError("invalid two-factor code")
	return _new_session(user), _public(user)


def totp_begin(token):
	"""Start (or restart) TOTP enrollment for a logged-in password user: returns secret + otpauth URI."""
	user = _user_by_token(token)
	if user.get("provider") != "password":
		raise AuthError("two-factor setup is for email/password accounts; OAuth accounts use their provider's 2FA")
	if user.get("totpEnabled"):
		raise AuthError("two-factor is already enabled; disable it first to re-enroll")
	user["totpPendingSecret"] = twofactor.new_secret()
	user["totpSetup"] = {"expires": _now() + PENDING_TTL, "attempts": 0}
	users().replace_item(user["id"], user)
	return {"secret": user["totpPendingSecret"], "uri": twofactor.provisioning_uri(user["totpPendingSecret"], user["email"])}


def totp_enable(token, code):
	user = _user_by_token(token)
	secret = user.get("totpPendingSecret")
	setup = user.get("totpSetup")
	if not secret or not setup or setup["expires"] <= _now():
		raise AuthError("start two-factor setup first")
	if setup.get("attempts", 0) >= 5:
		raise AuthError("too many attempts, start setup again")
	if not twofactor.verify(secret, code):
		user["totpSetup"]["attempts"] = setup.get("attempts", 0) + 1
		users().replace_item(user["id"], user)
		raise AuthError("invalid two-factor code, try again")
	user["totpSecret"] = secret
	user["totpEnabled"] = True
	user.pop("totpPendingSecret", None)
	user.pop("totpSetup", None)
	users().replace_item(user["id"], user)
	return _public(user)


def totp_disable(token, code):
	user = _user_by_token(token)
	if not user.get("totpEnabled"):
		raise AuthError("two-factor is not enabled")
	if not twofactor.verify(user.get("totpSecret", ""), code):
		raise AuthError("invalid two-factor code")
	user["totpEnabled"] = False
	user.pop("totpSecret", None)
	users().replace_item(user["id"], user)
	return _public(user)


def _user_by_token(token):
	if not token:
		raise AuthError("not logged in")
	th = _token_hash(token)
	for user in users().query_items("SELECT * FROM c", enable_cross_partition_query=True):
		for s in user.get("sessions", []):
			if hmac.compare_digest(s["hash"], th) and s["expires"] > _now():
				return user
	raise AuthError("session expired, log in again")


def oauth_login(email, name, provider):
	"""Find-or-create a user authenticated by a third party (GitHub/Google); no password is ever set."""
	email = (email or "").strip().lower()
	if not EMAIL_RE.match(email):
		raise AuthError("the identity provider did not return a usable email address")
	c = users()
	try:
		user = c.read_item(email, partition_key=email)
	except CosmosResourceNotFoundError:
		user = {"id": email, "email": email, "name": (name or email.split("@")[0])[:80], "provider": provider, "sessions": [], "createdAt": datetime.now(timezone.utc).isoformat(), }
		c.create_item(user)
	if user.get("totpEnabled"):
		pending = secrets.token_urlsafe(24)
		user["pending"] = {"hash": _token_hash(pending), "expires": _now() + PENDING_TTL}
		users().replace_item(user["id"], user)
		raise TwoFactorRequired(pending, email)
	return _new_session(user), _public(user)


def me(token):
	return _public(_user_by_token(token))


def delete_account(token):
	"""GDPR erasure (right to be forgotten): delete the whole user document, so every session, hash and TOTP secret go with it."""
	user = _user_by_token(token)
	users().delete_item(user["id"], user["email"])
	return {"deleted": user["email"]}


def logout(token):
	if not token:
		return
	th = _token_hash(token)
	for user in users().query_items("SELECT * FROM c", enable_cross_partition_query=True):
		keep = [s for s in user.get("sessions", []) if not hmac.compare_digest(s["hash"], th)]
		if len(keep) != len(user.get("sessions", [])):
			user["sessions"] = keep
			users().replace_item(user["id"], user)
			return


def reset():
	global _container
	_container = None
