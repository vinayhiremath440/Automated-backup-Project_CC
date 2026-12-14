"""Cryptographic helpers: SHA-256 checksums and Fernet authenticated encryption."""

from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ENCRYPTION_ALGORITHM = "Fernet (AES-128-CBC + HMAC-SHA256)"
_KDF_SALT = b"cloud-backup-recovery-salt-v1"
_CHUNK_SIZE = 64 * 1024


class BackupDecryptionError(Exception):
    """Raised when backup decryption or authentication fails."""


def sha256_file(file_path: Path) -> str:
    """Compute the SHA-256 hex digest of a file using streamed reads."""
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        while chunk := handle.read(_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    """Compute the SHA-256 hex digest of an in-memory byte buffer."""
    return hashlib.sha256(data).hexdigest()


def derive_key_from_passphrase(passphrase: str) -> bytes:
    """Derive a URL-safe base64 Fernet key from an arbitrary passphrase."""
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_KDF_SALT,
        iterations=200_000,
    )
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


def _is_valid_fernet_key(candidate: str) -> bool:
    """Return True if the string is already a valid 32-byte URL-safe base64 Fernet key."""
    try:
        Fernet(candidate.encode("utf-8"))
        return True
    except Exception:
        return False


def load_or_create_key(key_file: Path, env_key: str | None = None) -> bytes:
    """Load an encryption key from env or disk, generating one if absent."""
    if env_key:
        if _is_valid_fernet_key(env_key):
            return env_key.encode("utf-8")
        return derive_key_from_passphrase(env_key)

    key_file.parent.mkdir(parents=True, exist_ok=True)
    if key_file.exists():
        stored = key_file.read_bytes().strip()
        if _is_valid_fernet_key(stored.decode("utf-8")):
            return stored
        raise ValueError(f"Invalid encryption key stored at {key_file}")

    generated = Fernet.generate_key()
    key_file.write_bytes(generated)
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    return generated


def key_fingerprint(key: bytes) -> str:
    """Return a short non-secret fingerprint for displaying active key identity."""
    return hashlib.sha256(key).hexdigest()[:16].upper()


def encrypt_file(src_path: Path, dst_path: Path, key: bytes) -> None:
    """Encrypt src_path into dst_path using Fernet authenticated encryption."""
    fernet = Fernet(key)
    plaintext = src_path.read_bytes()
    ciphertext = fernet.encrypt(plaintext)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_bytes(ciphertext)


def decrypt_file(src_path: Path, dst_path: Path, key: bytes) -> None:
    """Decrypt src_path into dst_path, verifying HMAC authenticity."""
    fernet = Fernet(key)
    ciphertext = src_path.read_bytes()
    try:
        plaintext = fernet.decrypt(ciphertext)
    except InvalidToken as exc:
        raise BackupDecryptionError(
            "Decryption failed: invalid key or corrupted/tampered encrypted archive."
        ) from exc
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_bytes(plaintext)
