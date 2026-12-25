"""規則式個資遮罩（ADR-0004）：送到雲端模型前，把個資換成 `[身分證]` 這類標記。

- 規則依序套用；先處理長的數字（信用卡），換成標記後就不會被後面的規則再比對到。
- 有檢查碼的格式（身分證、居留證、信用卡、統編）一律驗證檢查碼，降低誤殺。
- 統編與銀行帳號只靠數字無法和訂單編號、一般數字區分，所以要求前面有關鍵字（「統編」「帳號」等），
  只換掉數字本身，保留關鍵字。
- 只回傳命中類型與數量，遮罩前的原文不保留在任何地方。
- 可由設定 `AI_MASK_EXTRA_RULES_JSON` 追加規則（見 `rules_from_json`）。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from jb_one_llm.types import (
    ContentBlock,
    GatewayRequest,
    Message,
    TextBlock,
    ToolResultBlock,
)

# 前後不能緊接英數字（或 - _），避免從訂單編號、序號中間切出一段。中文字不算邊界外字元。
_LEFT = r"(?<![A-Za-z0-9_-])"
_RIGHT = r"(?![A-Za-z0-9])"

_LETTER_CODES: dict[str, int] = {
    letter: code
    for letter, code in zip(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
        (
            10,
            11,
            12,
            13,
            14,
            15,
            16,
            17,
            34,
            18,
            19,
            20,
            21,
            22,
            35,
            23,
            24,
            25,
            26,
            27,
            28,
            29,
            32,
            30,
            31,
            33,
        ),
        strict=True,
    )
}
_ID_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 1, 1)


def _id_checksum_ok(first_letter: str, digits: str) -> bool:
    """身分證與新式居留證：1 個字母＋9 位數字。"""
    code = _LETTER_CODES[first_letter]
    total = (code // 10) + (code % 10) * 9
    total += sum(int(d) * w for d, w in zip(digits, _ID_WEIGHTS, strict=True))
    return total % 10 == 0


def taiwan_id_valid(value: str) -> bool:
    value = value.upper()
    if not re.fullmatch(r"[A-Z][12]\d{8}", value):
        return False
    return _id_checksum_ok(value[0], value[1:])


def resident_certificate_valid(value: str) -> bool:
    """居留證：新式（2021 起，第 2 碼 8／9）與舊式（第 2 碼 A～D）。"""
    value = value.upper()
    if re.fullmatch(r"[A-Z][89]\d{8}", value):
        return _id_checksum_ok(value[0], value[1:])
    if re.fullmatch(r"[A-Z][A-D]\d{8}", value):
        second = str(_LETTER_CODES[value[1]] % 10)
        return _id_checksum_ok(value[0], second + value[2:])
    return False


def luhn_valid(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        number = int(char)
        if index % 2 == 1:
            number *= 2
            if number > 9:
                number -= 9
        total += number
    return total % 10 == 0


_BUSINESS_WEIGHTS = (1, 2, 1, 2, 1, 2, 4, 1)


def business_id_valid(digits: str) -> bool:
    """統一編號檢查碼（財政部 2023 起的 5 倍數規則，相容舊的 10 倍數）。"""
    if not re.fullmatch(r"\d{8}", digits):
        return False
    total = 0
    for char, weight in zip(digits, _BUSINESS_WEIGHTS, strict=True):
        product = int(char) * weight
        total += product // 10 + product % 10
    if total % 5 == 0:
        return True
    return digits[6] == "7" and (total + 1) % 5 == 0


def _only_digits(value: str) -> str:
    return re.sub(r"\D", "", value)


@dataclass(frozen=True)
class MaskRule:
    """一條遮罩規則。

    - `name`：命中類型（寫進 `llm_calls.masked_hits`）。
    - `label`：取代文字，例如 `[身分證]`。
    - `pattern`：有名為 `value` 的群組時只換掉該群組（保留前面的關鍵字），否則換掉整段。
    - `validator`：拿到被比對的值（`value` 群組或整段），回 False 就不遮罩。
    """

    name: str
    label: str
    pattern: re.Pattern[str]
    validator: Callable[[str], bool] | None = None

    def apply(self, text: str) -> tuple[str, int]:
        count = 0

        def replace(match: re.Match[str]) -> str:
            nonlocal count
            has_group = "value" in self.pattern.groupindex
            value = match.group("value") if has_group else match.group(0)
            if self.validator is not None and not self.validator(value):
                return match.group(0)
            count += 1
            if not has_group:
                return self.label
            start, end = match.span("value")
            offset = match.start()
            whole = match.group(0)
            return whole[: start - offset] + self.label + whole[end - offset :]

        return self.pattern.sub(replace, text), count


def _digits_between(low: int, high: int) -> Callable[[str], bool]:
    return lambda value: low <= len(_only_digits(value)) <= high


DEFAULT_RULES: tuple[MaskRule, ...] = (
    MaskRule(
        "credit_card",
        "[信用卡]",
        re.compile(_LEFT + r"\d{4}(?:[ -]?\d{4}){2}[ -]?\d{1,7}" + _RIGHT),
        lambda value: 13 <= len(_only_digits(value)) <= 19 and luhn_valid(_only_digits(value)),
    ),
    MaskRule(
        "national_id",
        "[身分證]",
        re.compile(_LEFT + r"[A-Za-z][12]\d{8}" + _RIGHT),
        taiwan_id_valid,
    ),
    MaskRule(
        "resident_certificate",
        "[居留證]",
        re.compile(_LEFT + r"[A-Za-z](?:[89]|[A-Da-d])\d{8}" + _RIGHT),
        resident_certificate_valid,
    ),
    MaskRule(
        "email",
        "[Email]",
        re.compile(
            r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
        ),
    ),
    MaskRule(
        "bank_account",
        "[銀行帳號]",
        re.compile(
            r"(?:銀行帳號|匯款帳號|存款帳號|帳號|帳戶|戶頭)\s*[:：]?\s*(?:\(\d{3}\)\s*|\d{3}\s*[-－]\s*)?"
            r"(?P<value>\d[\d-]{8,20}\d)" + _RIGHT
        ),
        _digits_between(10, 16),
    ),
    MaskRule(
        "business_id",
        "[統編]",
        re.compile(
            r"(?:統一編號|統編|營利事業統一編號|稅籍編號)\s*[:：]?\s*(?P<value>\d{8})" + _RIGHT
        ),
        business_id_valid,
    ),
    MaskRule(
        "mobile",
        "[手機]",
        re.compile(
            r"(?:(?<![A-Za-z0-9_+-])\+886[ -]?9|" + _LEFT + r"09)\d{2}[ -]?\d{3}[ -]?\d{3}" + _RIGHT
        ),
    ),
    MaskRule(
        "landline",
        "[市話]",
        re.compile(
            r"(?:\(0[2-8]\d{0,2}\)\s?|" + _LEFT + r"0[2-8]\d{0,2}[ -]?)\d{3,4}[ -]?\d{3,4}" + _RIGHT
        ),
        _digits_between(9, 10),
    ),
)


class MaskRuleConfigError(ValueError):
    """`AI_MASK_EXTRA_RULES_JSON` 格式錯誤。"""


def rules_from_json(raw: str) -> tuple[MaskRule, ...]:
    """追加規則：`[{"name": "employee_no", "label": "[員編]", "pattern": "E\\d{5}"}]`。"""
    if not raw.strip():
        return ()
    try:
        items = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise MaskRuleConfigError(f"不是合法的 JSON：{exc.msg}") from None
    if not isinstance(items, list):
        raise MaskRuleConfigError("必須是陣列")
    rules: list[MaskRule] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not all(
            isinstance(item.get(key), str) and item.get(key) for key in ("name", "label", "pattern")
        ):
            raise MaskRuleConfigError(f"第 {index + 1} 筆缺少 name、label 或 pattern")
        try:
            pattern = re.compile(item["pattern"])
        except re.error as exc:
            raise MaskRuleConfigError(
                f"第 {index + 1} 筆的 pattern 不是合法的正則：{exc}"
            ) from None
        rules.append(MaskRule(item["name"], item["label"], pattern))
    return tuple(rules)


@dataclass
class MaskResult:
    text: str
    hits: dict[str, int] = field(default_factory=dict)


class Masker:
    def __init__(self, extra_rules: Iterable[MaskRule] = ()) -> None:
        self._rules: tuple[MaskRule, ...] = (*DEFAULT_RULES, *extra_rules)

    @property
    def rule_names(self) -> list[str]:
        return [rule.name for rule in self._rules]

    def mask(self, text: str) -> MaskResult:
        hits: Counter[str] = Counter()
        for rule in self._rules:
            text, count = rule.apply(text)
            if count:
                hits[rule.name] += count
        return MaskResult(text=text, hits=dict(hits))

    def mask_request(self, request: GatewayRequest) -> tuple[GatewayRequest, dict[str, int]]:
        """遮罩 system 與所有訊息中的文字（含工具結果）。工具定義與模型產生的 tool_use 不動。"""
        hits: Counter[str] = Counter()

        def mask_text(text: str) -> str:
            result = self.mask(text)
            hits.update(result.hits)
            return result.text

        def mask_block(block: ContentBlock) -> ContentBlock:
            if isinstance(block, TextBlock):
                return TextBlock(text=mask_text(block.text))
            if isinstance(block, ToolResultBlock):
                content: str | list[TextBlock]
                if isinstance(block.content, str):
                    content = mask_text(block.content)
                else:
                    content = [TextBlock(text=mask_text(item.text)) for item in block.content]
                return block.model_copy(update={"content": content})
            return block

        def mask_message(message: Message) -> Message:
            if isinstance(message.content, str):
                return Message(role=message.role, content=mask_text(message.content))
            return Message(role=message.role, content=[mask_block(b) for b in message.content])

        masked = request.model_copy(
            update={
                "system": None if request.system is None else mask_text(request.system),
                "messages": [mask_message(m) for m in request.messages],
            }
        )
        return masked, dict(hits)
