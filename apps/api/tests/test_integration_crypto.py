"""憑證加解密（純單元，不需要資料庫）。"""

from __future__ import annotations

import base64
import os
import uuid

import pytest

from app.services.integration_crypto import (
    CredentialCipher,
    CredentialDecryptError,
    credential_aad,
    credential_hint,
    key_id,
    parse_key,
)

KEY_A = bytes(range(32))
KEY_B = bytes(range(32, 64))
KEY_C = bytes(range(64, 96))
PAYLOAD = {"secret": "super-secret-api-key-1234"}


def test_encrypt_decrypt_roundtrip() -> None:
    cipher = CredentialCipher(KEY_A)
    connection_id = uuid.uuid4()
    token = cipher.encrypt(PAYLOAD, connection_id=connection_id)
    assert token.startswith(f"v1.{key_id(KEY_A)}.")
    assert "super-secret" not in token
    assert cipher.decrypt(token, connection_id=connection_id) == PAYLOAD


def test_nonce_is_random_per_encryption() -> None:
    cipher = CredentialCipher(KEY_A)
    connection_id = uuid.uuid4()
    assert cipher.encrypt(PAYLOAD, connection_id=connection_id) != cipher.encrypt(
        PAYLOAD, connection_id=connection_id
    )


def test_different_aad_cannot_decrypt() -> None:
    cipher = CredentialCipher(KEY_A)
    token = cipher.encrypt(PAYLOAD, connection_id=uuid.uuid4())
    with pytest.raises(CredentialDecryptError) as info:
        cipher.decrypt(token, connection_id=uuid.uuid4())
    assert "super-secret" not in str(info.value)


def test_tampered_ciphertext_cannot_decrypt() -> None:
    cipher = CredentialCipher(KEY_A)
    connection_id = uuid.uuid4()
    version, kid, body = cipher.encrypt(PAYLOAD, connection_id=connection_id).split(".")
    raw = bytearray(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    raw[-1] ^= 0x01
    tampered = f"{version}.{kid}.{base64.urlsafe_b64encode(bytes(raw)).decode().rstrip('=')}"
    with pytest.raises(CredentialDecryptError):
        cipher.decrypt(tampered, connection_id=connection_id)


@pytest.mark.parametrize("token", ["", "v1", "v1.abcd1234", "v2.abcd1234.AAAA", "v1.abcd1234.!!!"])
def test_malformed_tokens_raise(token: str) -> None:
    with pytest.raises(CredentialDecryptError):
        CredentialCipher(KEY_A).decrypt(token, connection_id=uuid.uuid4())


def test_unknown_kid_raises() -> None:
    connection_id = uuid.uuid4()
    token = CredentialCipher(KEY_B).encrypt(PAYLOAD, connection_id=connection_id)
    with pytest.raises(CredentialDecryptError):
        CredentialCipher(KEY_A).decrypt(token, connection_id=connection_id)


def test_previous_key_can_decrypt_and_is_current_flags_old_tokens() -> None:
    connection_id = uuid.uuid4()
    old_token = CredentialCipher(KEY_A).encrypt(PAYLOAD, connection_id=connection_id)
    rotated = CredentialCipher(KEY_B, previous=[KEY_A, KEY_C])
    assert rotated.decrypt(old_token, connection_id=connection_id) == PAYLOAD
    assert not rotated.is_current(old_token)
    new_token = rotated.encrypt(PAYLOAD, connection_id=connection_id)
    assert rotated.is_current(new_token)
    assert not rotated.is_current("garbage")


def test_aad_binds_connection_id() -> None:
    connection_id = uuid.uuid4()
    assert credential_aad(connection_id) == f"jb-one:external_connection:{connection_id}".encode()


@pytest.mark.parametrize(
    ("secret", "expected"),
    [
        (None, None),
        ("", None),
        ("a", "****"),
        ("1234567", "****"),
        ("12345678", "****5678"),
        ("sk-very-long-secret-abcd", "****abcd"),
    ],
)
def test_credential_hint_boundaries(secret: str | None, expected: str | None) -> None:
    assert credential_hint(secret) == expected


def test_parse_key_accepts_standard_and_urlsafe_base64() -> None:
    key = bytes([0xFB, 0xFF] * 16)  # 標準 base64 會出現 + 與 /
    standard = base64.b64encode(key).decode()
    urlsafe = base64.urlsafe_b64encode(key).decode()
    assert standard != urlsafe
    assert parse_key(standard) == key
    assert parse_key(urlsafe) == key
    assert parse_key(standard.rstrip("=")) == key


@pytest.mark.parametrize(
    "value",
    [
        "not base64 at all!!!",
        base64.b64encode(os.urandom(16)).decode(),
        base64.b64encode(os.urandom(31)).decode(),
        base64.b64encode(os.urandom(33)).decode(),
        "",
    ],
)
def test_parse_key_rejects_invalid(value: str) -> None:
    with pytest.raises(ValueError) as info:
        parse_key(value)
    assert value not in str(info.value) or value == ""


def test_cipher_rejects_wrong_key_length() -> None:
    with pytest.raises(ValueError):
        CredentialCipher(b"short")
