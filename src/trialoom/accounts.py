"""Stable workspace identities, managed credentials, and browser sessions."""

import hashlib
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from pydantic import Field

from trialoom.contracts.models import StrictModel

SESSION_LIFETIME = 12 * 60 * 60


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@dataclass(frozen=True)
class Account:
    name: str
    owner: str
    key_hash: str
    enabled: bool = True
    seed_hash: str | None = None


class Login(StrictModel):
    name: str = Field(min_length=1)
    access_key: str = Field(min_length=1, repr=False)


class AccountChange(StrictModel):
    action: Literal["create", "disable", "enable", "rotate"]
    name: str = Field(min_length=1)


class Accounts:
    def __init__(
        self, root: Path, users: dict[str, str], *, local: bool, administrator: str | None
    ):
        if not users or any(
            not isinstance(name, str)
            or not name
            or not isinstance(key, str)
            or not key.isascii()
            or len(key) < 24
            or any(c.isspace() for c in key)
            for name, key in users.items()
        ):
            raise ValueError("Configure a bearer token of at least 24 ASCII characters per user")
        if len(set(users.values())) != len(users):
            raise ValueError("Duplicate user credentials")
        if administrator is not None and administrator not in users:
            raise ValueError("The administrator must be a configured user")
        if local and (set(users) != {"local"} or administrator is not None):
            raise ValueError("Local mode requires a single account named local")

        self.local = local
        self.administrator = administrator
        self.path = root / "accounts.sqlite3"
        self.sessions: dict[str, tuple[str, float]] = {}
        seeds = {name: fingerprint(key) for name, key in users.items()}
        stored = self.load() if not local else {}
        self.entries = {
            name: account
            for name, account in stored.items()
            if administrator is not None and account.seed_hash is None
        }
        for name, key_hash in seeds.items():
            previous = stored.get(name)
            if previous is None:
                account = Account(name, fingerprint(name), key_hash, seed_hash=key_hash)
            elif name == administrator:
                account = replace(previous, key_hash=key_hash, enabled=True, seed_hash=key_hash)
            elif previous.seed_hash != key_hash:
                account = replace(previous, key_hash=key_hash, seed_hash=key_hash)
            else:
                account = previous
            if not local and account != previous:
                self.save(account)
            self.entries[name] = account
        self.known_names = set(stored) | set(users) | {"local"}
        self.reindex()

    def load(self) -> dict[str, Account]:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS accounts ("
                "name TEXT PRIMARY KEY, owner TEXT NOT NULL UNIQUE, "
                "key_hash TEXT NOT NULL, enabled INTEGER NOT NULL, seed_hash TEXT)"
            )
            return {
                name: Account(name, owner, key, bool(enabled), seed)
                for name, owner, key, enabled, seed in db.execute(
                    "SELECT name, owner, key_hash, enabled, seed_hash FROM accounts"
                )
            }

    def save(self, account: Account) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO accounts VALUES (?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                "key_hash=excluded.key_hash, enabled=excluded.enabled, "
                "seed_hash=excluded.seed_hash",
                (
                    account.name,
                    account.owner,
                    account.key_hash,
                    int(account.enabled),
                    account.seed_hash,
                ),
            )

    def reindex(self) -> None:
        enabled = [account for account in self.entries.values() if account.enabled]
        self.keys = {account.key_hash: account for account in enabled}
        if len(self.keys) != len(enabled):
            raise ValueError("Duplicate user credentials")
        self.owners = {account.owner for account in enabled}

    def info(self, account: Account) -> dict[str, object]:
        return {
            "name": account.name,
            "id": account.owner,
            "enabled": account.enabled,
            "administrator": account.name == self.administrator,
        }

    def sign_in(self, credentials: Login) -> Account | None:
        account = self.keys.get(fingerprint(credentials.access_key))
        return account if account is not None and account.name == credentials.name else None

    def session_account(self, token: str) -> Account | None:
        digest = fingerprint(token)
        session = self.sessions.get(digest)
        if session is None:
            return None
        name, expires = session
        if time.monotonic() >= expires:
            self.sessions.pop(digest, None)
            return None
        account = self.entries.get(name)
        return account if account is not None and account.enabled else None

    def start_session(self, account: Account, previous: str) -> str:
        self.end_session(previous)
        now = time.monotonic()
        self.sessions = {key: value for key, value in self.sessions.items() if value[1] > now}
        token = secrets.token_urlsafe(32)
        self.sessions[fingerprint(token)] = (account.name, now + SESSION_LIFETIME)
        return token

    def end_session(self, token: str) -> None:
        self.sessions.pop(fingerprint(token), None)

    def change(self, request: AccountChange) -> dict[str, object]:
        from trialoom.remote import ApiError

        name = request.name
        current = self.entries.get(name)
        access_key = None
        if request.action == "create":
            if name != name.strip() or not name.isprintable() or len(name) > 128:
                raise ApiError(400, "Enter a printable account name of up to 128 characters")
            if name in self.known_names:
                raise ApiError(409, "This account name already belongs to a workspace")
            access_key = secrets.token_urlsafe(32)
            updated = Account(name, secrets.token_hex(32), fingerprint(access_key))
        else:
            if current is None:
                raise ApiError(404, "Unknown account")
            if name == self.administrator:
                raise ApiError(409, "The administrator is managed in the startup configuration")
            if request.action == "rotate":
                access_key = secrets.token_urlsafe(32)
                updated = replace(current, key_hash=fingerprint(access_key))
            else:
                updated = replace(current, enabled=request.action == "enable")
        existing = self.keys.get(updated.key_hash)
        if updated.enabled and existing is not None and existing.name != name:
            raise ApiError(409, "The access key is already assigned to another account")
        self.save(updated)
        self.entries[name] = updated
        self.known_names.add(name)
        self.reindex()
        self.sessions = {key: value for key, value in self.sessions.items() if value[0] != name}
        response: dict[str, object] = {"account": self.info(updated)}
        if access_key is not None:
            return {**response, "access_key": access_key}
        return response
