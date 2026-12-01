"""TOTP two-factor scaffolding (RFC 6238, stdlib only): base32 secret, 6-digit codes, 30s period.

Opt-in per user; the secret lives in the encrypted Cosmos user document next to the password hash.
EasyAuth-ready: if the app later moves to App Service EasyAuth, the same email-keyed user documents
and provider field carry over unchanged (EasyAuth just replaces the code-exchange step).
"""
import base64
import hashlib
import hmac
import secrets
import struct
import time
import urllib.parse

PERIOD = 30
DIGITS = 6


def new_secret():
	return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret):
	return base64.b32decode(secret + "=" * (-len(secret) % 8))


def code(secret, timestamp=None, period=PERIOD, digits=DIGITS):
	counter = int(timestamp if timestamp is not None else time.time()) // period
	digest = hmac.new(_key(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
	offset = digest[-1] & 0x0F
	value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
	return str(value % 10**digits).zfill(digits)


def verify(secret, given, window=1, timestamp=None):
	now = int(timestamp if timestamp is not None else time.time())
	given = str(given or "").strip()
	if len(given) != DIGITS or not given.isdigit():
		return False
	return any(hmac.compare_digest(code(secret, now + drift * PERIOD), given) for drift in range(-window, window + 1))


def provisioning_uri(secret, email, issuer="Nutritional Insights"):
	label = urllib.parse.quote(f"{issuer}:{email}")
	params = urllib.parse.urlencode({"secret": secret, "issuer": issuer, "algorithm": "SHA1", "digits": DIGITS, "period": PERIOD})
	return f"otpauth://totp/{label}?{params}"
