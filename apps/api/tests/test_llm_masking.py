"""AI Gateway 遮罩規則：每類格式命中並換成標記，相近的一般數字不誤殺。"""

from __future__ import annotations

import pytest

from jb_one_llm import GatewayRequest, Masker, Message, TextBlock, ToolResultBlock
from jb_one_llm.masking import (
    MaskRuleConfigError,
    business_id_valid,
    luhn_valid,
    resident_certificate_valid,
    rules_from_json,
    taiwan_id_valid,
)

masker = Masker()


def _valid_resident_certificate(prefix: str) -> str:
    for digit in "0123456789":
        if resident_certificate_valid(prefix + digit):
            return prefix + digit
    raise AssertionError("找不到合法檢查碼")


@pytest.mark.parametrize(
    ("text", "expected", "hit"),
    [
        ("身分證 A123456789 請核對", "身分證 [身分證] 請核對", "national_id"),
        ("小寫 a123456789。", "小寫 [身分證]。", "national_id"),
        ("手機 0912-345-678 聯絡", "手機 [手機] 聯絡", "mobile"),
        ("手機0912345678", "手機[手機]", "mobile"),
        ("國際 +886 912 345 678", "國際 [手機]", "mobile"),
        ("電話 02-2345-6789 分機", "電話 [市話] 分機", "landline"),
        ("電話(04)2345-6789", "電話[市話]", "landline"),
        ("電話 049-2345678", "電話 [市話]", "landline"),
        ("寄到 ming.wang@example.com.tw 謝謝", "寄到 [Email] 謝謝", "email"),
        ("卡號 4111 1111 1111 1111 到期", "卡號 [信用卡] 到期", "credit_card"),
        ("卡號4111-1111-1111-1111", "卡號[信用卡]", "credit_card"),
        ("匯款帳號：(812) 1234-5678-9012", "匯款帳號：(812) [銀行帳號]", "bank_account"),
        ("帳號 00123456789012 戶名王小明", "帳號 [銀行帳號] 戶名王小明", "bank_account"),
        ("統一編號：22099131", "統一編號：[統編]", "business_id"),
        ("統編22099131的公司", "統編[統編]的公司", "business_id"),
    ],
)
def test_each_rule_hits_and_replaces_with_label(text: str, expected: str, hit: str) -> None:
    result = masker.mask(text)
    assert result.text == expected
    assert result.hits == {hit: 1}


def test_resident_certificate_new_and_old_formats() -> None:
    new = _valid_resident_certificate("A80000001")
    old = _valid_resident_certificate("AB1234567")
    result = masker.mask(f"新式 {new}、舊式 {old}")
    assert result.text == "新式 [居留證]、舊式 [居留證]"
    assert result.hits == {"resident_certificate": 2}


@pytest.mark.parametrize(
    "text",
    [
        # 統編 vs 一般 8 位數：沒有「統編」關鍵字、或檢查碼不對都不遮罩
        "員工人數 22099131 人",
        "統編 12345678",
        "訂單 12345678 已出貨",
        # 手機 vs 訂單編號：前後接英數字或更長的數字串不遮罩
        "訂單編號 ORD0912345678",
        "訂單編號 A0912345678",
        "訂單編號 20240912345678",
        "序號 0912345678X",
        "編號 SN-0912345678",
        # 身分證檢查碼錯誤
        "A123456788",
        # 信用卡 Luhn 不通過、銀行帳號沒有關鍵字
        "追蹤碼 1234 5678 1234 5678",
        "流水號 00123456789012",
        # 「帳號」後面不是數字
        "登入帳號 admin01",
        # 日期、金額、版本號
        "2026-12-25 金額 NT$1,234,567 版本 1.2.3",
    ],
)
def test_similar_numbers_are_not_masked(text: str) -> None:
    result = masker.mask(text)
    assert result.text == text
    assert result.hits == {}


def test_counts_multiple_hits_per_type() -> None:
    result = masker.mask("A123456789、B123456780 與 0912345678、0922-333-444")
    assert result.hits["mobile"] == 2
    assert result.hits.get("national_id", 0) + result.hits.get("resident_certificate", 0) >= 1
    assert "0912345678" not in result.text


def test_checksum_helpers() -> None:
    assert taiwan_id_valid("A123456789")
    assert not taiwan_id_valid("A123456788")
    assert luhn_valid("4111111111111111")
    assert not luhn_valid("1234567812345678")
    assert business_id_valid("22099131")
    assert not business_id_valid("12345678")


def test_mask_request_covers_system_messages_and_tool_results() -> None:
    request = GatewayRequest(
        system="客戶 Email：boss@example.com",
        messages=[
            Message(role="user", content="我的手機 0912345678"),
            Message(
                role="user",
                content=[
                    TextBlock(text="身分證 A123456789"),
                    ToolResultBlock(tool_use_id="t1", content="卡號 4111111111111111"),
                    ToolResultBlock(tool_use_id="t2", content=[TextBlock(text="02-2345-6789")]),
                ],
            ),
        ],
    )
    masked, hits = masker.mask_request(request)
    dumped = masked.model_dump_json()
    for raw in ("boss@example.com", "0912345678", "A123456789", "4111111111111111", "2345-6789"):
        assert raw not in dumped
    assert hits == {"email": 1, "mobile": 1, "national_id": 1, "credit_card": 1, "landline": 1}
    # 原請求不受影響（不可變）
    assert request.messages[0].content == "我的手機 0912345678"


def test_extra_rules_from_settings_json() -> None:
    rules = rules_from_json('[{"name": "employee_no", "label": "[員編]", "pattern": "E\\\\d{5}"}]')
    result = Masker(rules).mask("員編 E12345 的申請")
    assert result.text == "員編 [員編] 的申請"
    assert result.hits == {"employee_no": 1}


@pytest.mark.parametrize(
    "raw",
    ["not json", "{}", '[{"name": "x"}]', '[{"name": "x", "label": "[x]", "pattern": "("}]'],
)
def test_invalid_extra_rules_are_rejected(raw: str) -> None:
    with pytest.raises(MaskRuleConfigError):
        rules_from_json(raw)
