from __future__ import annotations

import base64
import os
from functools import lru_cache

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings

_CIPHER_VERSION = "v1"
_NONCE_LEN = 12


class SecretCipherError(ValueError):
    """Raised when encrypting or decrypting a BYOK credential fails."""


class SecretCipher:
    """AES-256-GCM authenticated encryption with per-user AAD binding."""

    def __init__(self, master_key_material: str) -> None:
        if not master_key_material or len(master_key_material) < 16:
            raise SecretCipherError("Master encryption key must be at least 16 characters.")
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=b"ai-comic-studio:byok-key-derivation:v1",
            info=b"aes-256-gcm-credential-cipher",
        )
        derived_key = hkdf.derive(master_key_material.encode("utf-8"))
        self._aesgcm = AESGCM(derived_key)

    def encrypt(self, plaintext: str, aad: str) -> str:
        if not plaintext:
            raise SecretCipherError("Cannot encrypt empty secret.")
        nonce = os.urandom(_NONCE_LEN)
        ciphertext = self._aesgcm.encrypt(
            nonce,
            plaintext.encode("utf-8"),
            aad.encode("utf-8"),
        )
        nonce_b64 = base64.urlsafe_b64encode(nonce).decode("ascii")
        ct_b64 = base64.urlsafe_b64encode(ciphertext).decode("ascii")
        return f"{_CIPHER_VERSION}:{nonce_b64}:{ct_b64}"

    def decrypt(self, token: str, aad: str) -> str:
        try:
            version, nonce_b64, ct_b64 = token.split(":", 2)
            if version != _CIPHER_VERSION:
                raise SecretCipherError(f"Unsupported cipher version: {version}")
            nonce = base64.urlsafe_b64decode(nonce_b64.encode("ascii"))
            ciphertext = base64.urlsafe_b64decode(ct_b64.encode("ascii"))
            plaintext_bytes = self._aesgcm.decrypt(nonce, ciphertext, aad.encode("utf-8"))
            return plaintext_bytes.decode("utf-8")
        except SecretCipherError:
            raise
        except Exception as exc:
            raise SecretCipherError("Failed to decrypt credential secret.") from exc


def credential_aad(user_id: str) -> str:
    return f"user:{user_id}:model_credential"


def mask_secret(secret: str) -> str:
    """Return a display-safe masked representation of an API key."""
    cleaned = secret.strip()
    length = len(cleaned)
    if length <= 4:
        return "****"
    if length <= 10:
        return f"{cleaned[:2]}****{cleaned[-2:]}"
    prefix = cleaned[:4] if cleaned.startswith(("sk-", "AIza", "gsk_")) else cleaned[:3]
    return f"{prefix}****{cleaned[-4:]}"


@lru_cache(maxsize=1)
def get_secret_cipher() -> SecretCipher:
    settings = get_settings()
    return SecretCipher(settings.app_master_encryption_key)
