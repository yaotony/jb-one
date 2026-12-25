"""成本計算：價格表（每百萬 token 的 USD）× 匯率 → NT$。價格與匯率都來自設定（ADR-0014）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from jb_one_llm.types import Usage

_MILLION = Decimal(1_000_000)
_COST_QUANT = Decimal("0.0001")


class PriceConfigError(ValueError):
    """`ANTHROPIC_PRICES_JSON` 格式錯誤。"""


@dataclass(frozen=True)
class ModelPrice:
    input_usd_per_mtok: Decimal
    output_usd_per_mtok: Decimal


def parse_prices(raw: str) -> dict[str, ModelPrice]:
    """`{"claude-sonnet-5-5": {"input": 2.0, "output": 10.0}, ...}`。"""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PriceConfigError(f"不是合法的 JSON：{exc.msg}") from None
    if not isinstance(data, dict):
        raise PriceConfigError("必須是以模型名稱為 key 的物件")
    prices: dict[str, ModelPrice] = {}
    for model, item in data.items():
        if not isinstance(item, dict):
            raise PriceConfigError(f"{model} 的值必須是 {{input, output}} 物件")
        try:
            input_price = Decimal(str(item["input"]))
            output_price = Decimal(str(item["output"]))
        except (KeyError, ArithmeticError, ValueError):
            raise PriceConfigError(f"{model} 缺少數字的 input／output") from None
        if input_price < 0 or output_price < 0:
            raise PriceConfigError(f"{model} 的價格不可為負數")
        prices[str(model)] = ModelPrice(input_price, output_price)
    return prices


class PriceTable:
    def __init__(self, prices: dict[str, ModelPrice], usd_twd_rate: Decimal) -> None:
        self._prices = prices
        self._rate = usd_twd_rate

    def has(self, model: str) -> bool:
        return model in self._prices

    def cost_twd(self, model: str, usage: Usage) -> Decimal | None:
        """沒有價格的模型回傳 None（呼叫端記錄警告，成本欄位存 null）。"""
        price = self._prices.get(model)
        if price is None:
            return None
        usd = (
            Decimal(usage.input_tokens) * price.input_usd_per_mtok
            + Decimal(usage.output_tokens) * price.output_usd_per_mtok
        ) / _MILLION
        return (usd * self._rate).quantize(_COST_QUANT, rounding=ROUND_HALF_UP)
