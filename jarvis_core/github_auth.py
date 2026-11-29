from __future__ import annotations

"""GitHub App device authorization and protected credential storage."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import os
import secrets
import time
from typing import Callable, Protocol
from urllib.parse import urlencode

from jarvis_core.github_client import GitHubClient, GitHubError


class CredentialStoreError(RuntimeError):
    pass


class CredentialStore(Protocol):
    def put(self, reference: str, value: dict[str, object]) -> None: ...
    def get(self, reference: str) -> dict[str, object] | None: ...
    def delete(self, reference: str) -> None: ...


class WindowsCredentialManager:
    """Windows Credential Manager storage with no plaintext fallback."""

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    def __init__(self) -> None:
        if os.name != "nt":
            raise CredentialStoreError("windows_credential_manager_unavailable")
        self._advapi = ctypes.WinDLL("Advapi32.dll", use_last_error=True)
        self._advapi.CredWriteW.argtypes = [ctypes.POINTER(self._CREDENTIALW), wintypes.DWORD]
        self._advapi.CredWriteW.restype = wintypes.BOOL
        self._advapi.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                           ctypes.POINTER(ctypes.POINTER(self._CREDENTIALW))]
        self._advapi.CredReadW.restype = wintypes.BOOL
        self._advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self._advapi.CredDeleteW.restype = wintypes.BOOL
        self._advapi.CredFree.argtypes = [ctypes.c_void_p]
        self._advapi.CredFree.restype = None

    @staticmethod
    def _target(reference: str) -> str:
        if not isinstance(reference, str) or not reference.startswith("jarvis/github/") \
                or len(reference) > 200 or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789/-" for ch in reference):
            raise CredentialStoreError("invalid_credential_reference")
        return reference

    def put(self, reference: str, value: dict[str, object]) -> None:
        target = self._target(reference)
        payload = json.dumps(value, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
        if not payload or len(payload) > 4800:
            raise CredentialStoreError("credential_payload_too_large")
        blob = (ctypes.c_ubyte * len(payload)).from_buffer_copy(payload)
        credential = self._CREDENTIALW()
        credential.Type = self.CRED_TYPE_GENERIC
        credential.TargetName = target
        credential.CredentialBlobSize = len(payload)
        credential.CredentialBlob = ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte))
        credential.Persist = self.CRED_PERSIST_LOCAL_MACHINE
        credential.UserName = "Jarvis GitHub"
        if not self._advapi.CredWriteW(ctypes.byref(credential), 0):
            raise CredentialStoreError("credential_write_failed")

    def get(self, reference: str) -> dict[str, object] | None:
        target = self._target(reference)
        pointer = ctypes.POINTER(self._CREDENTIALW)()
        if not self._advapi.CredReadW(target, self.CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
            error = ctypes.get_last_error()
            if error == 1168:
                return None
            raise CredentialStoreError("credential_read_failed")
        try:
            item = pointer.contents
            if item.CredentialBlobSize > 4800:
                raise CredentialStoreError("credential_payload_invalid")
            raw = ctypes.string_at(item.CredentialBlob, item.CredentialBlobSize)
            value = json.loads(raw.decode("utf-8"))
            if not isinstance(value, dict):
                raise CredentialStoreError("credential_payload_invalid")
            return value
        except (UnicodeError, ValueError, TypeError):
            raise CredentialStoreError("credential_payload_invalid") from None
        finally:
            self._advapi.CredFree(pointer)

    def delete(self, reference: str) -> None:
        target = self._target(reference)
        if not self._advapi.CredDeleteW(target, self.CRED_TYPE_GENERIC, 0):
            error = ctypes.get_last_error()
            if error != 1168:
                raise CredentialStoreError("credential_delete_failed")


@dataclass(frozen=True)
class PendingDeviceAuthorization:
    transaction_id: str
    user_code: str
    verification_uri: str
    interval: int
    expires_at: float


@dataclass
class _DeviceTransaction:
    actor_id: str
    workspace_id: str
    device_code: str
    interval: int
    expires_at: float
    next_poll_at: float
    consumed: bool = False


class GitHubAppDeviceAuthorization:
    """GitHub App user authorization using its documented device flow.

    No client secret is accepted or sent. Device codes and transaction state are
    process-memory-only and consumed after success, denial, or expiry.
    """

    def __init__(self, client_id: str, client: GitHubClient, *,
                 clock: Callable[[], float] = time.time) -> None:
        if not isinstance(client_id, str) or not client_id.strip() or len(client_id) > 200:
            raise ValueError("a GitHub App client ID is required")
        self.client_id = client_id.strip()
        self.client = client
        self.clock = clock
        self._pending: dict[str, _DeviceTransaction] = {}

    def start(self, actor_id: str, workspace_id: str) -> PendingDeviceAuthorization:
        if not actor_id or not workspace_id:
            raise ValueError("authorization scope is required")
        payload = self.client.oauth_form("/login/device/code", {
            "client_id": self.client_id, "scope": "offline_access",
        })
        device_code = payload.get("device_code")
        user_code = payload.get("user_code")
        uri = payload.get("verification_uri")
        expires_in = payload.get("expires_in")
        interval = payload.get("interval", 5)
        if (not isinstance(device_code, str) or not 1 <= len(device_code) <= 2048
                or not isinstance(user_code, str) or not 1 <= len(user_code) <= 32
                or uri != "https://github.com/login/device"
                or type(expires_in) is not int or not 1 <= expires_in <= 1800
                or type(interval) is not int or not 1 <= interval <= 60):
            raise GitHubError("invalid_device_authorization_response")
        now = self.clock()
        transaction_id = secrets.token_urlsafe(32)
        self._pending[transaction_id] = _DeviceTransaction(
            actor_id, workspace_id, device_code, interval, now + expires_in,
            now + interval,
        )
        return PendingDeviceAuthorization(transaction_id, user_code, uri, interval, now + expires_in)

    def poll(self, actor_id: str, workspace_id: str, transaction_id: str) -> dict[str, object]:
        transaction = self._pending.get(transaction_id)
        now = self.clock()
        if (transaction is None or transaction.consumed or transaction.actor_id != actor_id
                or transaction.workspace_id != workspace_id):
            raise GitHubError("authorization_transaction_unavailable")
        if now >= transaction.expires_at:
            transaction.consumed = True
            self._pending.pop(transaction_id, None)
            raise GitHubError("authorization_expired")
        if now < transaction.next_poll_at:
            raise GitHubError("authorization_pending")
        try:
            payload = self.client.oauth_form("/login/oauth/access_token", {
                "client_id": self.client_id,
                "device_code": transaction.device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            })
        except GitHubError as exc:
            if exc.code == "authorization_pending":
                transaction.next_poll_at = now + transaction.interval
                raise
            if exc.code == "slow_down":
                transaction.interval = min(transaction.interval + 5, 120)
                transaction.next_poll_at = now + transaction.interval
                raise GitHubError("authorization_pending") from None
            if exc.code in {"access_denied", "expired_token"}:
                self._pending.pop(transaction_id, None)
            raise
        token = payload.get("access_token")
        refresh = payload.get("refresh_token")
        expires_in = payload.get("expires_in")
        refresh_expires_in = payload.get("refresh_token_expires_in")
        if (not isinstance(token, str) or not token.startswith("ghu_") or len(token) > 4096
                or not isinstance(refresh, str) or not refresh.startswith("ghr_") or len(refresh) > 4096
                or type(expires_in) is not int or not 60 <= expires_in <= 86400
                or type(refresh_expires_in) is not int or not 60 <= refresh_expires_in <= 31536000):
            self._pending.pop(transaction_id, None)
            raise GitHubError("invalid_token_response")
        self._pending.pop(transaction_id, None)
        transaction.consumed = True
        return {"access_token": token, "refresh_token": refresh,
                "access_expires_at": now + expires_in,
                "refresh_expires_at": now + refresh_expires_in}

    def cancel_scope(self, actor_id: str, workspace_id: str) -> None:
        for key, value in tuple(self._pending.items()):
            if value.actor_id == actor_id and value.workspace_id == workspace_id:
                self._pending.pop(key, None)


__all__ = ["CredentialStore", "CredentialStoreError", "GitHubAppDeviceAuthorization",
           "PendingDeviceAuthorization", "WindowsCredentialManager"]
