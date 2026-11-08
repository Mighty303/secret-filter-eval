"""Backend-only credential caching. Values never leave the store in API responses."""

import ctypes
import sys
from threading import RLock

PROVIDERS = ("anthropic", "openai")
SERVICE = b"cmpt479.secret-filter-experiments"


class KeychainError(RuntimeError):
    pass


class MacKeychain:
    """Use Security.framework directly so credentials never appear in process argv."""

    def __init__(self):
        if sys.platform != "darwin":
            raise KeychainError("Persistent caching requires macOS Keychain.")
        self.security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        self.core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        u32, ptr = ctypes.c_uint32, ctypes.c_void_p
        signatures = {
            "SecKeychainFindGenericPassword": [ptr, u32, ptr, u32, ptr, ctypes.POINTER(u32), ctypes.POINTER(ptr), ctypes.POINTER(ptr)],
            "SecKeychainAddGenericPassword": [ptr, u32, ptr, u32, ptr, u32, ptr, ctypes.POINTER(ptr)],
            "SecKeychainItemModifyAttributesAndData": [ptr, ptr, u32, ptr],
            "SecKeychainItemFreeContent": [ptr, ptr], "SecKeychainItemDelete": [ptr],
        }
        for name, arguments in signatures.items():
            function = getattr(self.security, name)
            function.argtypes, function.restype = arguments, ctypes.c_int32
        self.core.CFRelease.argtypes = [ptr]
        self.core.CFRelease.restype = None

    @staticmethod
    def check(status):
        if status != 0:
            raise KeychainError(f"Keychain operation failed (OSStatus {status}). The key was not saved or retrieved.")

    def find(self, provider, *, read=False):
        account = provider.encode()
        size, data, item = ctypes.c_uint32(), ctypes.c_void_p(), ctypes.c_void_p()
        status = self.security.SecKeychainFindGenericPassword(
            None, len(SERVICE), SERVICE, len(account), account,
            ctypes.byref(size) if read else None, ctypes.byref(data) if read else None, ctypes.byref(item))
        if status == -25300:  # errSecItemNotFound
            return None, None
        self.check(status)
        try:
            value = ctypes.string_at(data, size.value).decode("utf-8") if read else None
        finally:
            if data:
                self.security.SecKeychainItemFreeContent(None, data)
        return item, value

    def has(self, provider):
        item, _ = self.find(provider)
        if item:
            self.core.CFRelease(item)
            return True
        return False

    def get(self, provider):
        item, value = self.find(provider, read=True)
        if item:
            self.core.CFRelease(item)
        return value

    def set(self, provider, value):
        data, account = value.encode(), provider.encode()
        item, _ = self.find(provider)
        try:
            status = (self.security.SecKeychainItemModifyAttributesAndData(item, None, len(data), data) if item
                      else self.security.SecKeychainAddGenericPassword(
                          None, len(SERVICE), SERVICE, len(account), account, len(data), data, None))
            self.check(status)
        finally:
            if item:
                self.core.CFRelease(item)

    def delete(self, provider):
        item, _ = self.find(provider)
        if item:
            try:
                self.check(self.security.SecKeychainItemDelete(item))
            finally:
                self.core.CFRelease(item)


class CredentialStore:
    def __init__(self, *, keychain=None):
        self.memory = {}
        self.keychain = keychain
        self.lock = RLock()

    @staticmethod
    def provider(provider):
        if provider not in PROVIDERS:
            raise ValueError("Choose Claude or OpenAI.")
        return provider

    def status(self):
        with self.lock:
            statuses = {}
            for provider in PROVIDERS:
                location = "session" if provider in self.memory else None
                error = None
                if self.keychain and location is None:
                    try:
                        if self.keychain.has(provider):
                            location = "keychain"
                    except KeychainError:
                        error = "Keychain is unavailable or locked."
                statuses[provider] = {"saved": location is not None, "storage": location, "error": error}
            return statuses

    def save(self, provider, value, storage):
        provider = self.provider(provider)
        if not isinstance(value, str) or not 8 <= len(value) <= 4096 or any(not 33 <= ord(c) <= 126 for c in value):
            raise ValueError("Enter an API key containing 8–4096 printable characters without whitespace.")
        if storage not in ("session", "keychain"):
            raise ValueError("Choose session memory or macOS Keychain.")
        with self.lock:
            if storage == "keychain":
                if self.keychain is None:
                    raise ValueError("Keychain caching is not enabled for this server.")
                self.keychain.set(provider, value)
                self.memory.pop(provider, None)
            else:
                # Remove an older persisted key when explicitly switching to session memory.
                if self.keychain:
                    self.keychain.delete(provider)
                self.memory[provider] = value

    def get(self, provider):
        provider = self.provider(provider)
        with self.lock:
            return self.memory.get(provider) or (self.keychain.get(provider) if self.keychain else None) or ""

    def forget(self, provider):
        provider = self.provider(provider)
        with self.lock:
            if self.keychain:
                self.keychain.delete(provider)
            self.memory.pop(provider, None)
