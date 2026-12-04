"""MCP credentials: created once, stored as keyed digests, revocable (#4389).

A token ``pcmcp_<8-hex id>_<43 base64url chars>`` is shown once. The encrypted
key/value table keeps per credential its id, label, scope, timestamps and two
HMAC-SHA256 values under a key derived from APP_PASSWORD: ``digest`` over the
token and ``check`` over the id. A changed APP_PASSWORD therefore leaves no
stored digest valid, and ``check`` lets the next access delete those records.
A credential unused for 90 days is deleted the same way. Unknown ids, wrong
secrets and malformed tokens take one comparison path and give one answer.

Two levels exist (athlete, 2026-12-04, #4519): ``read`` ("Lesend") and
``full`` ("Schreibend", the former "Vollzugriff" of #4402). Several ``full``
credentials may exist (athlete, 2026-12-04, #4533), each with its own label,
expiring after 30 idle days and bound to one client address (two may share
one): from any other socket peer its token authenticates nothing, before its
last use is touched. Their budgets and caps are shared (``mcp_writes``). A ``read_write`` credential of the former
middle level is never escalated: it stays stored as created but reads only,
shown as ``read`` and marked ``narrowed``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from backend.db.manager import DatabaseManager
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError
from backend.provider_credentials import MCP_CREDENTIALS_KEY

SCOPES = ("read", "full")
# The former middle level (#4389): still read and kept, never created again.
NARROWED_SCOPE = "read_write"
_STORED_SCOPES = (*SCOPES, NARROWED_SCOPE)
WRITE_SCOPES = frozenset({"full"})
MAX_CREDENTIALS = 5
IDLE_EXPIRY_SECONDS = 90 * 86400
FULL_IDLE_EXPIRY_SECONDS = 30 * 86400
_LAST_USED_STEP = 300
_TOKEN = re.compile(r"pcmcp_([0-9a-f]{8})_([A-Za-z0-9_-]{43})")
_KEY_CONTEXT = b"pacecraft-mcp-credential-v1"
_DUMMY_DIGEST = "0" * 64


def _iso(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds")


class McpWrongPeer(Exception):
    """A valid full token from a socket peer other than its bound client."""


def _view(record: dict[str, Any]) -> dict[str, Any]:
    narrowed = record["scope"] == NARROWED_SCOPE
    view = {
        "id": record["id"],
        "label": record["label"],
        "scope": "read" if narrowed else record["scope"],
        "created_at": _iso(record["created_at"]),
        "last_used_at": _iso(record.get("last_used_at")),
    }
    if narrowed:
        view["narrowed"] = True
    if record["scope"] == "full":
        view["client_address"] = record.get("client")
    return view


def stored_scope_counts(key_values: KeyValueRepository, db: Any) -> dict[str, int]:
    """The stored credentials per scope, counts only, for the diagnostics (#4519)."""
    try:
        stored = json.loads(key_values.get(db, MCP_CREDENTIALS_KEY) or "[]")
    except ValueError:
        stored = []
    scopes = [
        record.get("scope")
        for record in (stored if isinstance(stored, list) else [])
        if isinstance(record, dict)
    ]
    return {scope: scopes.count(scope) for scope in _STORED_SCOPES}


class McpCredentialStore:
    """Own the MCP credential records in the encrypted key/value table."""

    def __init__(
        self,
        database_manager: Callable[[], DatabaseManager],
        key_values: KeyValueRepository,
        app_password: Callable[[], str],
        *,
        now: Callable[[], float] = time.time,
        token_bytes: Callable[[int], bytes] = secrets.token_bytes,
    ) -> None:
        self._database_manager = database_manager
        self._key_values = key_values
        self._app_password = app_password
        self._now = now
        self._token_bytes = token_bytes

    def _mac(self, value: str) -> str:
        key = hmac.new(
            self._app_password().encode("utf-8"), _KEY_CONTEXT, hashlib.sha256
        ).digest()
        return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()

    def _valid(self, record: Any, now: float) -> bool:
        if not isinstance(record, dict) or record.get("scope") not in _STORED_SCOPES:
            return False
        if record.get("scope") == "full" and not record.get("client"):
            return False
        expiry = (
            FULL_IDLE_EXPIRY_SECONDS
            if record.get("scope") == "full"
            else IDLE_EXPIRY_SECONDS
        )
        last = record.get("last_used_at") or record.get("created_at") or 0
        return now - float(last) < expiry and hmac.compare_digest(
            str(record.get("check", "")), self._mac(str(record.get("id", "")))
        )

    def _stored(self, db: Any) -> list[Any]:
        try:
            stored = json.loads(self._key_values.get(db, MCP_CREDENTIALS_KEY) or "[]")
        except ValueError:
            stored = []
        return stored if isinstance(stored, list) else []

    def _records(self, db: Any) -> list[dict[str, Any]]:
        """The valid records; expired or foreign-key ones are deleted here."""
        stored = self._stored(db)
        now = self._now()
        records = [record for record in stored if self._valid(record, now)]
        if len(records) != len(stored):
            self._save(db, records)
        return records

    def _read(self) -> tuple[list[dict[str, Any]], bool]:
        """The valid records from a read snapshot, and whether any must go.

        Reads take no writer lease, so MCP traffic does not wait behind a sync;
        the writer is taken only when a record must be deleted or touched.
        """
        with self._database_manager().reader() as db:
            stored = self._stored(db)
        now = self._now()
        records = [record for record in stored if self._valid(record, now)]
        return records, len(records) != len(stored)

    def _save(self, db: Any, records: list[dict[str, Any]]) -> None:
        if records:
            self._key_values.set(db, MCP_CREDENTIALS_KEY, json.dumps(records))
        else:
            self._key_values.delete(db, MCP_CREDENTIALS_KEY)

    def _prune(self) -> None:
        with self._database_manager().unit_of_work() as db:
            self._records(db)

    def any_active(self) -> bool:
        records, stale = self._read()
        if stale:
            self._prune()
        return bool(records)

    def list(self) -> list[dict[str, Any]]:
        records, stale = self._read()
        if stale:
            self._prune()
        return [_view(record) for record in records]

    def create(
        self,
        label: Any,
        scope: Any,
        *,
        confirm_full: Any = False,
        client_address: str | None = None,
    ) -> dict[str, Any]:
        """A new credential and its token; ``full`` needs the confirmation and
        the client address the route already checked (#4402)."""
        text = label.strip() if isinstance(label, str) else ""
        if not 1 <= len(text) <= 60 or any(ord(char) < 32 for char in text):
            raise AppError(400, "Der Name muss 1 bis 60 Zeichen lang sein.")
        if scope not in SCOPES:
            raise AppError(400, "Unbekannte Rechte.")
        if scope == "full" and (confirm_full is not True or not client_address):
            raise AppError(
                400,
                "Schreibend braucht die Bestätigung und eine Client-Adresse.",
                reason="mcp_full_unconfirmed",
            )
        with self._database_manager().unit_of_work() as db:
            records = self._records(db)
            if len(records) >= MAX_CREDENTIALS:
                raise AppError(
                    409, "Es gibt schon 5 Zugänge. Widerrufe zuerst einen davon."
                )
            # Receipts name the credential by its label (#4533).
            if any(r["label"].casefold() == text.casefold() for r in records):
                raise AppError(
                    409,
                    f"Es gibt schon einen Zugang „{text}“. Wähle einen anderen Namen.",
                    reason="mcp_label_taken",
                )
            used = {record["id"] for record in records}
            credential_id = self._token_bytes(4).hex()
            while credential_id in used:
                credential_id = self._token_bytes(4).hex()
            secret = (
                base64.urlsafe_b64encode(self._token_bytes(32))
                .decode("ascii")
                .rstrip("=")
            )
            token = f"pcmcp_{credential_id}_{secret}"
            record = {
                "id": credential_id,
                "label": text,
                "scope": scope,
                "digest": self._mac(token),
                "check": self._mac(credential_id),
                "created_at": self._now(),
                "last_used_at": None,
                **({"client": client_address} if scope == "full" else {}),
            }
            self._save(db, [*records, record])
        return {"token": token, "credential": _view(record)}

    def revoke(self, credential_id: Any) -> None:
        with self._database_manager().unit_of_work() as db:
            records = self._records(db)
            kept = [record for record in records if record["id"] != credential_id]
            if len(kept) == len(records):
                raise AppError(404, "Zugang nicht gefunden.")
            self._save(db, kept)

    def authority_of(self, credential_id: str, peer: str | None) -> str | None:
        """The writing scope of a still valid credential, read from the store
        alone; a full one only from its bound client (#4402), else None."""
        records, _stale = self._read()
        record = next((r for r in records if r["id"] == credential_id), None)
        if record is None or record["scope"] not in WRITE_SCOPES:
            return None
        if record["scope"] == "full" and peer != record.get("client"):
            return None
        return str(record["scope"])

    def verify(self, token: Any, peer: str | None = None) -> dict[str, Any] | None:
        """The credential view for a valid token, else None, on one path.

        A valid full token from another ``peer`` than its bound client
        raises ``McpWrongPeer`` before its last use is touched (#4402).
        """
        text = token if isinstance(token, str) else ""
        match = _TOKEN.fullmatch(text)
        credential_id = match.group(1) if match else ""
        digest = self._mac(text)
        records, stale = self._read()
        found = next(
            (record for record in records if record["id"] == credential_id), None
        )
        expected = found["digest"] if found else _DUMMY_DIGEST
        if not hmac.compare_digest(digest, expected) or found is None:
            if stale:
                self._prune()
            return None
        if found["scope"] == "full" and peer != found.get("client"):
            raise McpWrongPeer
        if (
            stale
            or self._now() - float(found.get("last_used_at") or 0) >= _LAST_USED_STEP
        ):
            with self._database_manager().unit_of_work() as db:
                current = self._records(db)
                fresh = next(
                    (record for record in current if record["id"] == credential_id),
                    None,
                )
                # Revoked between the read and this write: it authenticates nothing.
                if fresh is None:
                    return None
                fresh["last_used_at"] = self._now()
                found = fresh
                self._save(db, current)
        return _view(found)
