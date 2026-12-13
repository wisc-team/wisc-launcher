"""Account sessions in native credential storage, with a memory-only fallback.

Only native keyring backends are accepted. Missing dependencies, locked vaults,
and backend errors must never cause tokens to be written to a normal file.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading


_NATIVE_BACKENDS = {
    "keyring.backends.Windows",
    "keyring.backends.macOS",
    "keyring.backends.SecretService",
    "keyring.backends.libsecret",
    "keyring.backends.kwallet",
}

_SECRET_FIELD = re.compile(
    r'''(?i)((?:--)?(?:access[_-]?token|client[_-]?token|refresh[_-]?token|api[_-]?key|x-api-key|password|totp_code)\b["']?[ \t]*(?:[=:][ \t]*|[ \t]+))(\[REDACTED\]|["'][^"'\r\n]*["']|[^\s,;\]}]+)'''
)

_DEFAULT_TOKEN_KEYS = ("access_token", "client_token")
_WISC_TOKEN_KEYS = ("access_token", "refresh_token", "device_id")

# Windows Credential Manager rejects blobs over 2,560 bytes (1,280 UTF-16
# characters). Wisc sessions carry a JWT and refresh token that exceed it, so
# larger payloads are split across numbered entries under the same service.
_VAULT_CHUNK_CHARS = 1000
_VAULT_MAX_CHUNKS = 16
_CHUNK_MARKER = "wisc_vault_chunks"


def _chunk_name(reference: str, index: int) -> str:
    return f"{reference}.part{index}"


def redact_credentials(text: str, sensitive_values=()) -> str:
    """Remove credentials before displaying, exporting, or writing game logs."""
    for value in sensitive_values:
        if isinstance(value, str) and value:
            text = text.replace(value, "[REDACTED]")
    return _SECRET_FIELD.sub(lambda match: match[1] + "[REDACTED]", text)


def _native_backend():
    try:
        import keyring

        selected = keyring.get_keyring()
        candidates = (
            selected.backends
            if type(selected).__module__ == "keyring.backends.chainer"
            else [selected]
        )
        for backend in candidates:
            if type(backend).__module__ in _NATIVE_BACKENDS and backend.priority > 0:
                return backend
    except Exception:
        # Never log backend exceptions: some include the supplied credentials.
        pass
    return None


def _tokens(value, allowed_keys: tuple[str, ...] = _DEFAULT_TOKEN_KEYS) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    result = {
        name: value[name]
        for name in allowed_keys
        if isinstance(value.get(name), str) and value[name]
    }
    if "access_token" in allowed_keys:
        return result if result.get("access_token") or result.get("refresh_token") else {}
    return result


class CredentialStore:
    def __init__(self, namespace: str, *, service_prefix: str = "Wisc.Ely.by",
                 legacy_service_prefixes: tuple[str, ...] | None = None,
                 legacy_namespaces: tuple[str, ...] = (),
                 token_keys: tuple[str, ...] | None = None):
        scope = hashlib.sha256(namespace.encode("utf-8")).hexdigest()[:24]
        self.service = f"{service_prefix}.{scope}"
        self.token_keys = token_keys or (_WISC_TOKEN_KEYS if service_prefix == "Wisc.Account" else _DEFAULT_TOKEN_KEYS)
        if legacy_service_prefixes is None:
            legacy_service_prefixes = ("Gr8Launcher.Ely.by",) if service_prefix == "Wisc.Ely.by" else ()
        aliases = [f"{prefix}.{scope}" for prefix in legacy_service_prefixes if prefix != service_prefix]
        for legacy_namespace in legacy_namespaces:
            legacy_scope = hashlib.sha256(legacy_namespace.encode("utf-8")).hexdigest()[:24]
            aliases.extend(f"{prefix}.{legacy_scope}" for prefix in (service_prefix, *legacy_service_prefixes))
        self.legacy_services = tuple(service for service in dict.fromkeys(aliases) if service != self.service)
        self._backend = None
        self._backend_checked = False
        self._sessions: dict[str, dict[str, str]] = {}
        self._persistent: set[str] = set()
        self._lock = threading.RLock()

    def _get_backend(self):
        if not self._backend_checked:
            self._backend = _native_backend()
            self._backend_checked = True
        return self._backend

    def get(self, reference: str) -> dict[str, str]:
        with self._lock:
            if reference not in self._sessions:
                tokens = {}
                backend = self._get_backend()
                if backend is not None:
                    for service in (self.service, *self.legacy_services):
                        try:
                            value = self._read_value(backend, service, reference)
                            tokens = _tokens(json.loads(value), self.token_keys) if value else {}
                        except Exception:
                            continue
                        if tokens:
                            if service != self.service:
                                self._save_native(backend, reference, tokens)
                            break
                self._sessions[reference] = tokens
                if tokens:
                    self._persistent.add(reference)
            return self._sessions[reference].copy()

    @staticmethod
    def _read_value(backend, service: str, reference: str) -> str | None:
        value = backend.get_password(service, reference)
        if not value:
            return None
        try:
            header = json.loads(value)
        except ValueError:
            return value
        if not isinstance(header, dict) or _CHUNK_MARKER not in header:
            return value
        count = header.get(_CHUNK_MARKER)
        if type(count) is not int or not 1 < count <= _VAULT_MAX_CHUNKS:
            return None
        parts = []
        for index in range(count):
            part = backend.get_password(service, _chunk_name(reference, index))
            if not part:
                return None
            parts.append(part)
        joined = "".join(parts)
        if hashlib.sha256(joined.encode("utf-8")).hexdigest() != header.get("sha256"):
            return None
        return joined

    @staticmethod
    def _write_value(backend, service: str, reference: str, payload: str) -> None:
        if len(payload) <= _VAULT_CHUNK_CHARS:
            backend.set_password(service, reference, payload)
            return
        parts = [payload[i:i + _VAULT_CHUNK_CHARS] for i in range(0, len(payload), _VAULT_CHUNK_CHARS)]
        if len(parts) > _VAULT_MAX_CHUNKS:
            raise ValueError("Credential payload is too large for native storage.")
        written: list[int] = []
        try:
            for index, part in enumerate(parts):
                backend.set_password(service, _chunk_name(reference, index), part)
                written.append(index)
            # The header is written last so a partial write never reads as a session.
            header = {_CHUNK_MARKER: len(parts), "sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest()}
            backend.set_password(service, reference, json.dumps(header))
        except Exception:
            for index in written:
                try:
                    backend.delete_password(service, _chunk_name(reference, index))
                except Exception:
                    pass
            raise

    @staticmethod
    def _delete_value(backend, service: str, reference: str) -> None:
        try:
            backend.delete_password(service, reference)
        except Exception:
            pass
        # Chunks are written in order, so the first missing part ends the set.
        for index in range(_VAULT_MAX_CHUNKS):
            try:
                backend.delete_password(service, _chunk_name(reference, index))
            except Exception:
                break

    def _save_native(self, backend, reference: str, tokens: dict[str, str]) -> bool:
        try:
            payload = json.dumps(tokens)
            self._write_value(backend, self.service, reference, payload)
            stored = self._read_value(backend, self.service, reference)
            if not stored or _tokens(json.loads(stored), self.token_keys) != tokens:
                self._delete_value(backend, self.service, reference)
                return False
        except Exception:
            return False
        for service in self.legacy_services:
            try:
                # Keep existing aliases usable if an update is rolled back.
                # Fresh installs create only Wisc entries; sign-out deletes both.
                if backend.get_password(service, reference):
                    self._write_value(backend, service, reference, payload)
            except Exception:
                pass
        return True

    def put(self, reference: str, tokens: dict[str, str]) -> bool:
        with self._lock:
            clean = _tokens(tokens, self.token_keys)
            self._sessions[reference] = clean
            self._persistent.discard(reference)
            if not clean:
                return False
            backend = self._get_backend()
            if backend is not None and self._save_native(backend, reference, clean):
                self._persistent.add(reference)
                return True
            return False

    def delete(self, reference: str) -> None:
        with self._lock:
            # A failed vault deletion must never reload the session in this run.
            self._sessions[reference] = {}
            self._persistent.discard(reference)
            backend = self._get_backend()
            if backend is not None:
                for service in (self.service, *self.legacy_services):
                    self._delete_value(backend, service, reference)

    def status(self, reference: str) -> str:
        with self._lock:
            # A fresh launcher process has no in-memory status yet. Probe the
            # native vault so persisted accounts do not appear signed out until
            # another code path happens to hydrate their credentials.
            if reference not in self._sessions:
                self.get(reference)
            if reference in self._persistent:
                return "saved"
            if reference in self._sessions:
                return "session" if self._sessions[reference] else "missing"
            return "unknown"
