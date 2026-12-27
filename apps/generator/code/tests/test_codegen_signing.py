"""簽章協定 v1：固定測試向量、判斷順序、衍生金鑰。"""

from __future__ import annotations

import pytest

from jb_one_codegen import derive_app_signing_key
from jb_one_codegen.signing import (
    HEADER_APP_CODE,
    HEADER_DEPARTMENT_ID,
    HEADER_SERVICE,
    HEADER_SIGNATURE,
    HEADER_TIMESTAMP,
    HEADER_USER_ID,
    SignatureError,
    canonical_string,
    compute_signature,
    sign_headers,
    verify_headers,
)

KEY = "test-signing-key-0123456789abcdef0123456789abcdef"
TS = 1767225600
APP = "it_request_ab12cd"
SERVICE = "report_api"
USER = "11111111-1111-1111-1111-111111111111"
DEPT = "22222222-2222-2222-2222-222222222222"
EXPECTED = "v1=f6339f2cef30a2673d349f6cbec6f1298885c6b86bdc15002da9aa65f88d5126"
DERIVED = "147626bd7ade64531647bec4eafc5469bf84a4322455cd77f5b3c54054247f60"


def _signed(**overrides: object) -> dict[str, str]:
    args: dict[str, object] = {
        "user_id": USER,
        "department_id": DEPT,
        "app_code": APP,
        "service": SERVICE,
        "timestamp": TS,
    }
    args.update(overrides)
    return sign_headers(KEY, **args)  # type: ignore[arg-type]


def _verify(headers: dict[str, str], **kwargs: object) -> object:
    options: dict[str, object] = {"app_code": APP, "service": SERVICE, "now": TS}
    options.update(kwargs)
    return verify_headers(headers, KEY, **options)  # type: ignore[arg-type]


def _code(headers: dict[str, str], **kwargs: object) -> str:
    with pytest.raises(SignatureError) as caught:
        _verify(headers, **kwargs)
    return caught.value.code


def test_fixed_test_vector() -> None:
    signature = compute_signature(
        KEY, timestamp=TS, app_code=APP, service=SERVICE, user_id=USER, department_id=DEPT
    )

    assert signature == EXPECTED
    assert (
        canonical_string(
            timestamp=TS, app_code=APP, service=SERVICE, user_id=USER, department_id=DEPT
        )
        == f"jb-one-svc-v1\n{TS}\n{APP}\n{SERVICE}\n{USER}\n{DEPT}"
    )


def test_signed_headers_verify_and_return_the_identity() -> None:
    headers = _signed()

    identity = _verify(headers)

    assert headers[HEADER_SIGNATURE] == EXPECTED
    assert (identity.user_id, identity.department_id, identity.app_code, identity.service) == (  # type: ignore[attr-defined]
        USER,
        DEPT,
        APP,
        SERVICE,
    )


def test_header_names_are_case_insensitive() -> None:
    lowered = {name.lower(): value for name, value in _signed().items()}

    assert _verify(lowered) is not None


def test_missing_or_empty_header_is_missing_signature() -> None:
    for header in (
        HEADER_USER_ID,
        HEADER_DEPARTMENT_ID,
        HEADER_APP_CODE,
        HEADER_SERVICE,
        HEADER_TIMESTAMP,
        HEADER_SIGNATURE,
    ):
        missing = {k: v for k, v in _signed().items() if k != header}
        empty = {**_signed(), header: ""}
        assert _code(missing) == "MISSING_SIGNATURE", header
        assert _code(empty) == "MISSING_SIGNATURE", header
    assert _code({}) == "MISSING_SIGNATURE"


def test_wrong_key_is_invalid() -> None:
    with pytest.raises(SignatureError) as caught:
        verify_headers(_signed(), "y" * 40, app_code=APP, service=SERVICE, now=TS)

    assert caught.value.code == "INVALID_SIGNATURE"


@pytest.mark.parametrize(
    "header",
    [HEADER_USER_ID, HEADER_DEPARTMENT_ID, HEADER_APP_CODE, HEADER_SERVICE, HEADER_TIMESTAMP],
)
def test_tampering_with_any_signed_field_is_invalid(header: str) -> None:
    headers = _signed()
    headers[header] = "9" if header == HEADER_TIMESTAMP else "tampered"

    assert _code(headers) == "INVALID_SIGNATURE"


def test_newline_in_a_value_is_invalid() -> None:
    assert _code(_signed(user_id=f"{USER}\n{DEPT}")) == "INVALID_SIGNATURE"
    assert _code(_signed(department_id="a\rb")) == "INVALID_SIGNATURE"


def test_non_numeric_timestamp_is_invalid() -> None:
    headers = _signed()
    for bad in ("12abc", "-5", "1.5", " 12", "１２３"):
        assert _code({**headers, HEADER_TIMESTAMP: bad}) == "INVALID_SIGNATURE", bad


def test_app_or_service_mismatch_is_invalid() -> None:
    assert _code(_signed(), app_code="other_app_aaaaaa") == "INVALID_SIGNATURE"
    assert _code(_signed(), service="other_api") == "INVALID_SIGNATURE"


def test_old_and_future_timestamps_are_expired_but_only_after_the_signature_checks_out() -> None:
    headers = _signed()

    assert _code(headers, now=TS + 61) == "SIGNATURE_EXPIRED"
    assert _code(headers, now=TS - 61) == "SIGNATURE_EXPIRED"
    assert _verify(headers, now=TS + 60) is not None
    assert _code({**headers, HEADER_USER_ID: "x"}, now=TS + 3600) == "INVALID_SIGNATURE"


def test_max_age_is_configurable() -> None:
    assert _verify(_signed(), now=TS + 120, max_age_seconds=300) is not None
    assert _code(_signed(), now=TS + 120, max_age_seconds=30) == "SIGNATURE_EXPIRED"


def test_default_timestamp_is_the_current_time() -> None:
    headers = sign_headers(KEY, user_id=USER, department_id=DEPT, app_code=APP, service=SERVICE)

    assert verify_headers(headers, KEY, app_code=APP, service=SERVICE).user_id == USER


def test_derived_keys_differ_per_app_and_are_stable() -> None:
    first = derive_app_signing_key("platform-secret-0123456789abcdef0123456789", "app_one_aaaaaa")
    second = derive_app_signing_key("platform-secret-0123456789abcdef0123456789", "app_two_bbbbbb")

    assert first != second
    assert first == derive_app_signing_key(
        "platform-secret-0123456789abcdef0123456789", "app_one_aaaaaa"
    )
    assert len(first) == 64
    assert derive_app_signing_key("platform-secret-0123456789abcdef0123456789", APP) == DERIVED


def test_production_key_differs_and_test_key_is_unchanged() -> None:
    """P5-e1 #139：正式環境的衍生金鑰不同；測試環境沿用 P4-b 的衍生方式。"""
    secret = "platform-secret-0123456789abcdef0123456789"
    test_key = derive_app_signing_key(secret, APP)
    assert test_key == DERIVED == derive_app_signing_key(secret, APP, "test")
    production = derive_app_signing_key(secret, APP, "production")
    assert production != test_key and len(production) == 64
