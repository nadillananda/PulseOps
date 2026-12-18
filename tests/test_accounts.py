import pytest

from pulseops.accounts import (RESET_TTL_S, SESSION_IDLE_S, SESSION_MAX_S, AccountError, Accounts,
                               InvalidResetToken, WrongPassword, hash_password, verify_password)
from pulseops.db import Database

PW = "correct horse battery"


@pytest.fixture
def accounts():
    db = Database()
    yield Accounts(db)
    db.close()


def test_password_hash_is_salted_argon2():
    a, b = hash_password(PW), hash_password(PW)
    assert a != b and a.startswith("$argon2id$")
    assert verify_password(PW, a) and not verify_password("wrong password!", a)
    assert not verify_password(PW, "not-a-hash")


def test_password_never_stored_in_plain_text(accounts):
    accounts.create_user("alice", PW, "admin")
    row = accounts.db.one("SELECT password_hash FROM users WHERE username = 'alice'")
    assert PW not in row["password_hash"]


@pytest.mark.parametrize("username,password", [
    ("al", PW), ("bad name", PW), ("x" * 33, PW), ("alice", "short"), ("alice", "x" * 129),
    ("alice1234567", "alice1234567"), ("bob", "aaaaaaaaaaaaaaaa"),
])
def test_rejects_weak_input(accounts, username, password):
    with pytest.raises(AccountError):
        accounts.create_user(username, password)


def test_username_is_unique_case_insensitive(accounts):
    accounts.create_user("alice", PW)
    with pytest.raises(AccountError):
        accounts.create_user("ALICE", PW)


def test_authenticate(accounts):
    accounts.create_user("alice", PW)
    assert accounts.authenticate("alice", PW).username == "alice"
    assert accounts.authenticate("alice", PW + "x") is None
    assert accounts.authenticate("nobody", PW) is None


def test_disabled_user_cannot_sign_in(accounts):
    accounts.create_user("root", PW, "admin")
    bob = accounts.create_user("bob", PW)
    accounts.update_user(bob.id, is_active=False)
    assert accounts.authenticate("bob", PW) is None


def test_session_lifecycle(accounts):
    user = accounts.create_user("alice", PW)
    token, session = accounts.create_session(user, now=1000)
    assert accounts.get_session(token, now=1001).user.username == "alice"
    assert accounts.get_session("forged-token", now=1001) is None
    stored = accounts.db.one("SELECT token_hash FROM sessions")["token_hash"]
    assert stored != token  # only the hash is stored
    accounts.end_session(session.token_hash)
    assert accounts.get_session(token, now=1002) is None


def test_session_expires_when_idle_or_too_old(accounts):
    user = accounts.create_user("alice", PW)
    token, _ = accounts.create_session(user, now=0)
    assert accounts.get_session(token, now=SESSION_IDLE_S + 1) is None
    token, _ = accounts.create_session(user, now=0)
    for t in range(0, SESSION_MAX_S, 3600):  # active every hour, still capped at max age
        accounts.get_session(token, now=t)
    assert accounts.get_session(token, now=SESSION_MAX_S + 1) is None


def test_password_change_ends_other_sessions(accounts):
    user = accounts.create_user("alice", PW)
    keep_token, keep = accounts.create_session(user)
    other_token, _ = accounts.create_session(user)
    with pytest.raises(WrongPassword):
        accounts.change_password(user, "wrong password!", "a brand new password")
    accounts.change_password(user, PW, "a brand new password", keep_session=keep.token_hash)
    assert accounts.get_session(keep_token) is not None
    assert accounts.get_session(other_token) is None
    assert accounts.authenticate("alice", "a brand new password")


def test_reset_token_is_single_use_and_expires(accounts):
    user = accounts.create_user("alice", PW)
    token = accounts.create_reset_token(user, now=0)
    with pytest.raises(InvalidResetToken):
        accounts.reset_password(token, "another long password", now=RESET_TTL_S + 1)
    token = accounts.create_reset_token(user, now=0)
    session_token, _ = accounts.create_session(user)
    accounts.reset_password(token, "another long password", now=10)
    assert accounts.authenticate("alice", "another long password")
    assert accounts.get_session(session_token) is None  # reset signs out everywhere
    with pytest.raises(InvalidResetToken):
        accounts.reset_password(token, "yet another password", now=11)


def test_new_reset_token_cancels_old_one(accounts):
    user = accounts.create_user("alice", PW)
    old = accounts.create_reset_token(user)
    accounts.create_reset_token(user)
    with pytest.raises(InvalidResetToken):
        accounts.reset_password(old, "another long password")


def test_weak_password_on_reset_keeps_token_usable(accounts):
    user = accounts.create_user("alice", PW)
    token = accounts.create_reset_token(user)
    with pytest.raises(AccountError):
        accounts.reset_password(token, "short")
    accounts.reset_password(token, "another long password")


def test_last_admin_is_protected(accounts):
    admin = accounts.create_user("root", PW, "admin")
    with pytest.raises(AccountError):
        accounts.update_user(admin.id, role="viewer")
    with pytest.raises(AccountError):
        accounts.update_user(admin.id, is_active=False)
    with pytest.raises(AccountError):
        accounts.delete_user(admin.id)
    second = accounts.create_user("root2", PW, "admin")
    accounts.update_user(admin.id, role="viewer")
    with pytest.raises(AccountError):
        accounts.delete_user(second.id)


def test_role_change_signs_user_out(accounts):
    accounts.create_user("root", PW, "admin")
    bob = accounts.create_user("bob", PW)
    token, _ = accounts.create_session(bob)
    accounts.update_user(bob.id, role="admin")
    assert accounts.get_session(token) is None
