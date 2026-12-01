"""TOTP (RFC 6238) + enrollment/login lifecycle: known vectors, drift window, attempt limits."""
import base64

import pytest

import twofactor
import users
from test_users import FakeContainer


@pytest.fixture
def fake_users(monkeypatch):
	c = FakeContainer()
	monkeypatch.setattr(users, "_container", c)
	return c


def test_rfc6238_sha1_vectors():
	secret = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
	assert twofactor.code(secret, 59) == "287082"
	assert twofactor.code(secret, 1111111109) == "081804"
	assert twofactor.code(secret, 1234567890) == "005924"
	assert twofactor.code(secret, 2000000000) == "279037"


def test_verify_accepts_neighbor_window_rejects_far():
	secret = twofactor.new_secret()
	assert twofactor.verify(secret, twofactor.code(secret, 90), timestamp=90)  # same 30s period
	assert twofactor.verify(secret, twofactor.code(secret, 90), timestamp=120)  # +1 period drift
	assert twofactor.verify(secret, twofactor.code(secret, 90), timestamp=60)  # -1 period drift
	assert not twofactor.verify(secret, twofactor.code(secret, 90), timestamp=210)  # 4 periods away
	assert not twofactor.verify(secret, "abcdef")
	assert not twofactor.verify(secret, "")


def test_provisioning_uri_shape():
	uri = twofactor.provisioning_uri("JBSWY3DPEHPK3PXP", "a@b.co")
	assert uri.startswith("otpauth://totp/") and "secret=JBSWY3DPEHPK3PXP" in uri and "digits=6" in uri and "period=30" in uri


def _enroll(fake_users, email="t@example.com"):
	token, _ = users.register(email, "supersecret1", "T")
	setup = users.totp_begin(token)
	assert users.totp_enable(token, twofactor.code(setup["secret"]))["twoFactor"] is True
	return fake_users.items[email]["totpSecret"]


def _login_pending(email="t@example.com"):
	with pytest.raises(users.TwoFactorRequired) as exc:
		users.login(email, "supersecret1")
	return exc.value.pending


def _wrong_code(secret):
	current = twofactor.code(secret)
	for candidate in ("000000", "111111", "222222"):
		if candidate != current:
			return candidate


def test_full_2fa_login_flow(fake_users):
	secret = _enroll(fake_users)
	pending = _login_pending()
	token, user = users.totp_verify_login("t@example.com", pending, twofactor.code(secret))
	assert user["twoFactor"] is True and users.me(token)["email"] == "t@example.com"
	with pytest.raises(users.AuthError):
		users.totp_verify_login("t@example.com", pending, twofactor.code(secret))  # pending consumed


def test_2fa_wrong_code_then_right_code(fake_users):
	secret = _enroll(fake_users)
	pending = _login_pending()
	with pytest.raises(users.AuthError):
		users.totp_verify_login("t@example.com", pending, _wrong_code(secret))
	token, _ = users.totp_verify_login("t@example.com", pending, twofactor.code(secret))
	assert token


def test_2fa_attempt_limit(fake_users):
	secret = _enroll(fake_users)
	pending = _login_pending()
	for _ in range(5):
		with pytest.raises(users.AuthError):
			users.totp_verify_login("t@example.com", pending, _wrong_code(secret))
	with pytest.raises(users.AuthError, match="log in again"):
		users.totp_verify_login("t@example.com", pending, _wrong_code(secret))


def test_2fa_disable_requires_code_and_restores_plain_login(fake_users):
	secret = _enroll(fake_users)
	token, _ = users.totp_verify_login("t@example.com", _login_pending(), twofactor.code(secret))
	with pytest.raises(users.AuthError):
		users.totp_disable(token, _wrong_code(secret))
	assert users.totp_disable(token, twofactor.code(secret))["twoFactor"] is False
	token2, _ = users.login("t@example.com", "supersecret1")  # no 2FA step anymore
	assert token2


def test_2fa_setup_rejects_oauth_accounts_and_double_enroll(fake_users):
	token, _ = users.oauth_login("g@example.com", "G", "google")
	with pytest.raises(users.AuthError, match="provider"):
		users.totp_begin(token)
	secret = _enroll(fake_users, "p@example.com")
	token2, _ = users.totp_verify_login("p@example.com", _login_pending("p@example.com"), twofactor.code(secret))
	with pytest.raises(users.AuthError, match="already enabled"):
		users.totp_begin(token2)


def test_enable_without_setup_or_bad_code(fake_users):
	token, _ = users.register("x@example.com", "supersecret1", "X")
	with pytest.raises(users.AuthError, match="setup first"):
		users.totp_enable(token, "123456")
	setup = users.totp_begin(token)
	with pytest.raises(users.AuthError, match="invalid"):
		users.totp_enable(token, _wrong_code(setup["secret"]))


def test_enable_attempt_limit(fake_users):
	token, _ = users.register("y@example.com", "supersecret1", "Y")
	setup = users.totp_begin(token)
	for _ in range(5):
		with pytest.raises(users.AuthError):
			users.totp_enable(token, _wrong_code(setup["secret"]))
	with pytest.raises(users.AuthError, match="start setup again"):
		users.totp_enable(token, twofactor.code(setup["secret"]))
