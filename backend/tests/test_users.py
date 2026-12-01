"""Users store: PBKDF2 hashing, register/login validation, session lifecycle, OAuth find-or-create.

Cosmos is faked with an in-memory dict implementing read_item/create_item/replace_item/query_items.
"""
import pytest

import users
from azure.cosmos.exceptions import CosmosResourceNotFoundError


class FakeContainer:
	def __init__(self):
		self.items = {}

	def read_item(self, item, partition_key):
		if item not in self.items:
			raise CosmosResourceNotFoundError(message="not found")
		return dict(self.items[item])

	def create_item(self, body):
		self.items[body["id"]] = dict(body)
		return body

	def replace_item(self, item, body):
		self.items[item] = dict(body)
		return body

	def query_items(self, query, enable_cross_partition_query=False):
		return [dict(v) for v in self.items.values()]

	def delete_item(self, item, partition_key):
		if item not in self.items:
			raise CosmosResourceNotFoundError(message="not found")
		del self.items[item]


@pytest.fixture
def fake_users(monkeypatch):
	c = FakeContainer()
	monkeypatch.setattr(users, "_container", c)
	return c


def test_password_hash_is_salted_pbkdf2_and_verifies():
	salt, hashed = users.hash_password("correct horse battery")
	assert len(bytes.fromhex(salt)) == 16
	assert len(bytes.fromhex(hashed)) == 32
	assert "correct horse battery" not in hashed
	assert users.verify_password("correct horse battery", salt, hashed)
	assert not users.verify_password("wrong", salt, hashed)
	salt2, hashed2 = users.hash_password("correct horse battery")
	assert salt2 != salt and hashed2 != hashed  # per-user salt


def test_register_stores_hash_never_plaintext(fake_users):
	token, user = users.register("Daniil@Example.com", "supersecret1", "Daniil")
	assert user["email"] == "daniil@example.com" and user["name"] == "Daniil"
	stored = fake_users.items["daniil@example.com"]
	assert "supersecret1" not in str(stored)
	assert stored["passwordHash"] and stored["salt"]
	assert token and stored["sessions"][0]["hash"] != token  # only the token hash is stored
	assert users.me(token)["email"] == "daniil@example.com"


def test_register_validation(fake_users):
	with pytest.raises(users.AuthError):
		users.register("not-an-email", "supersecret1", "X")
	with pytest.raises(users.AuthError):
		users.register("a@b.co", "short", "X")
	with pytest.raises(users.AuthError):
		users.register("a@b.co", "supersecret1", "")
	users.register("a@b.co", "supersecret1", "X")
	with pytest.raises(users.AuthError):
		users.register("a@b.co", "supersecret1", "Y")


def test_login_wrong_password_and_unknown_user(fake_users):
	users.register("a@b.co", "supersecret1", "X")
	with pytest.raises(users.AuthError):
		users.login("a@b.co", "wrongpassword")
	with pytest.raises(users.AuthError):
		users.login("nobody@b.co", "supersecret1")
	token, user = users.login("A@B.CO", "supersecret1")
	assert user["email"] == "a@b.co" and users.me(token)


def test_logout_invalidates_session(fake_users):
	token, _ = users.register("a@b.co", "supersecret1", "X")
	users.logout(token)
	with pytest.raises(users.AuthError):
		users.me(token)


def test_expired_session_rejected(fake_users, monkeypatch):
	token, _ = users.register("a@b.co", "supersecret1", "X")
	monkeypatch.setattr(users, "_now", lambda: 9999999999)
	with pytest.raises(users.AuthError):
		users.me(token)


def test_me_requires_token(fake_users):
	with pytest.raises(users.AuthError):
		users.me("")


def test_oauth_login_creates_then_reuses_user(fake_users):
	token, user = users.oauth_login("gh@example.com", "GitHub User", "github")
	assert user["provider"] == "github"
	stored = fake_users.items["gh@example.com"]
	assert "passwordHash" not in stored  # OAuth users never have a password
	token2, user2 = users.oauth_login("gh@example.com", "Ignored New Name", "github")
	assert user2["name"] == "GitHub User"  # existing profile kept
	assert users.me(token2)["email"] == "gh@example.com"
	with pytest.raises(users.AuthError):
		users.oauth_login("", "X", "github")


def test_oauth_login_enforces_totp_when_enabled(fake_users):
	import twofactor
	token, _ = users.register("totp-gh@example.com", "supersecret1", "TOTP GH")
	secret = users.totp_begin(token)["secret"]
	users.totp_enable(token, twofactor.code(secret))
	with pytest.raises(users.TwoFactorRequired) as exc:
		users.oauth_login("totp-gh@example.com", "TOTP GH", "github")
	assert exc.value.email == "totp-gh@example.com"
	token2, user2 = users.totp_verify_login("totp-gh@example.com", exc.value.pending, twofactor.code(secret))
	assert user2["email"] == "totp-gh@example.com" and users.me(token2)["email"] == "totp-gh@example.com"


def test_oauth_login_without_totp_still_direct(fake_users):
	token, user = users.oauth_login("plain-gh@example.com", "Plain GH", "github")
	assert user["twoFactor"] is False and users.me(token)["email"] == "plain-gh@example.com"


def test_oauth_user_cannot_password_login(fake_users):
	users.oauth_login("gh@example.com", "GH", "github")
	with pytest.raises(users.AuthError):
		users.login("gh@example.com", "anything123")


def test_delete_account_erases_record_and_all_sessions(fake_users):
	token, _ = users.register("a@b.co", "supersecret1", "X")
	token2, _ = users.login("a@b.co", "supersecret1")
	assert users.delete_account(token) == {"deleted": "a@b.co"}
	assert "a@b.co" not in fake_users.items  # whole document gone: hash, salt, sessions, TOTP
	with pytest.raises(users.AuthError):
		users.me(token)
	with pytest.raises(users.AuthError):
		users.me(token2)  # every session of the account dies with it
	with pytest.raises(users.AuthError):
		users.login("a@b.co", "supersecret1")
	token3, _ = users.register("a@b.co", "supersecret1", "X Again")  # email reusable after erasure
	assert users.me(token3)["name"] == "X Again"


def test_delete_account_requires_session(fake_users):
	with pytest.raises(users.AuthError):
		users.delete_account("")
	with pytest.raises(users.AuthError):
		users.delete_account("bogus-token")

def test_pending_challenge_expiry_rejected(fake_users):
	# A pending 2FA token older than PENDING_TTL must fail even with the right code.
	import twofactor
	token, _ = users.register("expire-pend@example.com", "supersecret1", "Expire Pend")
	secret = users.totp_begin(token)["secret"]
	users.totp_enable(token, twofactor.code(secret))
	with pytest.raises(users.TwoFactorRequired) as exc:
		users.login("expire-pend@example.com", "supersecret1")
	stored = fake_users.items["expire-pend@example.com"]
	stored["pending"]["expires"] = 0  # simulate TTL elapsed
	with pytest.raises(users.AuthError):
		users.totp_verify_login("expire-pend@example.com", exc.value.pending, twofactor.code(secret))


def test_pending_challenge_wrong_token_rejected(fake_users):
	import twofactor
	token, _ = users.register("wrong-pend@example.com", "supersecret1", "Wrong Pend")
	secret = users.totp_begin(token)["secret"]
	users.totp_enable(token, twofactor.code(secret))
	with pytest.raises(users.TwoFactorRequired):
		users.login("wrong-pend@example.com", "supersecret1")
	with pytest.raises(users.AuthError):
		users.totp_verify_login("wrong-pend@example.com", "not-the-pending-token", twofactor.code(secret))
