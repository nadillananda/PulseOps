"""User accounts, password hashing, sessions and password-reset tokens."""
from __future__ import annotations

import hashlib
import re
import secrets
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from pulseops.db import Database

ROLES = ("admin", "viewer")
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
PASSWORD_MIN, PASSWORD_MAX = 12, 128

SESSION_IDLE_S = 12 * 3600  # signed out after 12h without activity
SESSION_MAX_S = 7 * 24 * 3600  # and after 7 days regardless
RESET_TTL_S = 30 * 60

_hasher = PasswordHasher()  # Argon2id with the library's recommended parameters
# Checked against when the username does not exist, so a miss costs the same time as a hit.
_DUMMY_HASH = _hasher.hash(secrets.token_hex(16))


class AccountError(ValueError):
    """A problem the user can fix; the message is safe to show them."""


class WrongPassword(AccountError):
    pass


class InvalidResetToken(AccountError):
    pass


@dataclass(frozen=True)
class User:
    id: int
    username: str
    role: str
    is_active: bool

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def public(self) -> dict:
        return {"id": self.id, "username": self.username, "role": self.role}


@dataclass(frozen=True)
class Session:
    user: User
    token_hash: str
    csrf_token: str


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def check_username(username: str) -> str:
    if not USERNAME_RE.match(username or ""):
        raise AccountError("Username must be 3-32 characters: letters, digits, '.', '_' or '-'.")
    return username


def check_password(password: str, username: str = "") -> str:
    if not PASSWORD_MIN <= len(password or "") <= PASSWORD_MAX:
        raise AccountError(f"Password must be {PASSWORD_MIN}-{PASSWORD_MAX} characters.")
    if username and password.lower() == username.lower():
        raise AccountError("Password must not be the same as the username.")
    if len(set(password)) < 4:
        raise AccountError("Password is too repetitive.")
    return password


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _user(row: dict) -> User:
    return User(row["id"], row["username"], row["role"], bool(row["is_active"]))


class Accounts:
    def __init__(self, db: Database) -> None:
        self.db = db

    # Users

    def count_users(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM users"))

    def get_user(self, user_id: int) -> Optional[User]:
        row = self.db.one("SELECT * FROM users WHERE id = ?", (user_id,))
        return _user(row) if row else None

    def find_user(self, username: str) -> Optional[User]:
        row = self.db.one("SELECT * FROM users WHERE username = ?", (username,))
        return _user(row) if row else None

    def list_users(self) -> List[dict]:
        return self.db.all(
            "SELECT id, username, role, is_active, created_ts, last_login_ts FROM users ORDER BY username"
        )

    def create_user(self, username: str, password: str, role: str = "viewer") -> User:
        check_username(username)
        check_password(password, username)
        if role not in ROLES:
            raise AccountError("Unknown role.")
        now = time.time()
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                raise AccountError("That username is already taken.")
            cur = conn.execute(
                "INSERT INTO users (username, password_hash, role, created_ts, password_changed_ts)"
                " VALUES (?, ?, ?, ?, ?)",
                (username, hash_password(password), role, now, now),
            )
        return User(int(cur.lastrowid), username, role, True)

    def authenticate(self, username: str, password: str) -> Optional[User]:
        """Return the user for valid credentials. Unknown and wrong are indistinguishable."""
        row = self.db.one("SELECT * FROM users WHERE username = ?", (username,))
        if row is None:
            verify_password(password, _DUMMY_HASH)
            return None
        if not verify_password(password, row["password_hash"]) or not row["is_active"]:
            return None
        if _hasher.check_needs_rehash(row["password_hash"]):
            self.db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), row["id"]))
        self.db.execute("UPDATE users SET last_login_ts = ? WHERE id = ?", (time.time(), row["id"]))
        return _user(row)

    def change_password(self, user: User, current: str, new: str, keep_session: Optional[str] = None) -> None:
        row = self.db.one("SELECT password_hash FROM users WHERE id = ?", (user.id,))
        if not row or not verify_password(current, row["password_hash"]):
            raise WrongPassword("Current password is incorrect.")
        self.set_password(user, new, keep_session=keep_session)

    def set_password(self, user: User, new: str, keep_session: Optional[str] = None) -> None:
        """Replace the password and sign out every other session of this user."""
        check_password(new, user.username)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ?, password_changed_ts = ? WHERE id = ?",
                (hash_password(new), time.time(), user.id),
            )
            conn.execute("DELETE FROM reset_tokens WHERE user_id = ?", (user.id,))
            conn.execute(
                "DELETE FROM sessions WHERE user_id = ? AND token_hash IS NOT ?", (user.id, keep_session)
            )

    def update_user(self, user_id: int, role: Optional[str] = None, is_active: Optional[bool] = None) -> User:
        user = self.get_user(user_id)
        if user is None:
            raise LookupError(user_id)
        if role is not None and role not in ROLES:
            raise AccountError("Unknown role.")
        new_role = role if role is not None else user.role
        new_active = is_active if is_active is not None else user.is_active
        with self.db.transaction() as conn:
            if user.is_admin and user.is_active and (new_role != "admin" or not new_active):
                self._ensure_other_admin(conn, user.id)
            conn.execute("UPDATE users SET role = ?, is_active = ? WHERE id = ?", (new_role, int(new_active), user.id))
            if new_role != user.role or not new_active:
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user.id,))
        return User(user.id, user.username, new_role, new_active)

    def delete_user(self, user_id: int) -> None:
        user = self.get_user(user_id)
        if user is None:
            raise LookupError(user_id)
        with self.db.transaction() as conn:
            if user.is_admin and user.is_active:
                self._ensure_other_admin(conn, user.id)
            conn.execute("DELETE FROM users WHERE id = ?", (user.id,))

    @staticmethod
    def _ensure_other_admin(conn, user_id: int) -> None:
        others = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role = 'admin' AND is_active = 1 AND id != ?", (user_id,)
        ).fetchone()[0]
        if not others:
            raise AccountError("PulseOps needs at least one active admin.")

    # Sessions

    def create_session(self, user: User, now: Optional[float] = None) -> Tuple[str, Session]:
        """Start a session. The raw token goes in the cookie; only its hash is stored."""
        now = time.time() if now is None else now
        token = secrets.token_urlsafe(32)
        session = Session(user, _token_hash(token), secrets.token_urlsafe(32))
        self.db.execute(
            "INSERT INTO sessions (token_hash, user_id, csrf_token, created_ts, last_seen_ts, expires_ts)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (session.token_hash, user.id, session.csrf_token, now, now, now + SESSION_MAX_S),
        )
        return token, session

    def get_session(self, token: str, now: Optional[float] = None) -> Optional[Session]:
        now = time.time() if now is None else now
        token_hash = _token_hash(token)
        row = self.db.one(
            "SELECT s.*, u.username, u.role, u.is_active FROM sessions s JOIN users u ON u.id = s.user_id"
            " WHERE s.token_hash = ?",
            (token_hash,),
        )
        if row is None:
            return None
        if now >= row["expires_ts"] or now - row["last_seen_ts"] > SESSION_IDLE_S or not row["is_active"]:
            self.db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
            return None
        if now - row["last_seen_ts"] > 60:  # avoid a write on every request
            self.db.execute("UPDATE sessions SET last_seen_ts = ? WHERE token_hash = ?", (now, token_hash))
        user = User(row["user_id"], row["username"], row["role"], bool(row["is_active"]))
        return Session(user, token_hash, row["csrf_token"])

    def end_session(self, token_hash: str) -> None:
        self.db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def end_other_sessions(self, session: Session) -> int:
        return self.db.execute(
            "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (session.user.id, session.token_hash)
        ).rowcount

    def purge_expired(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        with self.db.transaction() as conn:
            conn.execute(
                "DELETE FROM sessions WHERE expires_ts <= ? OR last_seen_ts < ?", (now, now - SESSION_IDLE_S)
            )
            conn.execute("DELETE FROM reset_tokens WHERE expires_ts <= ? OR used_ts IS NOT NULL", (now,))

    # Password reset

    def create_reset_token(self, user: User, now: Optional[float] = None) -> str:
        """One-time token, valid for 30 minutes. Issuing a new one cancels older ones."""
        now = time.time() if now is None else now
        token = secrets.token_urlsafe(32)
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM reset_tokens WHERE user_id = ?", (user.id,))
            conn.execute(
                "INSERT INTO reset_tokens (token_hash, user_id, created_ts, expires_ts) VALUES (?, ?, ?, ?)",
                (_token_hash(token), user.id, now, now + RESET_TTL_S),
            )
        return token

    def reset_password(self, token: str, new_password: str, now: Optional[float] = None) -> User:
        now = time.time() if now is None else now
        invalid = InvalidResetToken("This reset link is invalid or has expired.")
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT user_id FROM reset_tokens WHERE token_hash = ? AND used_ts IS NULL AND expires_ts > ?",
                (_token_hash(token), now),
            ).fetchone()
            if row is None:
                raise invalid
            user = self.get_user(row["user_id"])
            if user is None or not user.is_active:
                raise invalid
            self.set_password(user, new_password)  # also removes the token and all sessions
        return user
