"""AI Gateway：平台唯一能呼叫模型的出口（ADR-0004、0014）。

每次呼叫依序：
1. 找 Provider（未實作／未設定直接拒絕）並決定模型
2. 單次 `max_tokens` 上限與任務預算檢查
3. 每月成本上限檢查（月用量從 `llm_calls` 彙總，快取在 StateStore）
4. 熔斷檢查
5. 規則式遮罩（system、訊息、工具結果）
6. Provider 呼叫：逾時、429／5xx 指數退避重試、連續失敗熔斷
7. 寫入 `llm_calls`（成功或失敗都寫；不存原文，只存遮罩後內容的雜湊與命中統計）
8. Prometheus 指標（呼叫、失敗、Token、成本、熔斷；見 `jb_one_llm.metrics`，#45）

`embed(texts, metadata=…)`（P6-f，#70；ADR-0018）走同一套：Provider 檢查 → 月上限 → 熔斷 →
逐段遮罩 → embedding Provider（重試、逾時同上）→ 寫 `llm_calls`（`call_type='embedding'`）。
embedding Provider 和對話 Provider 分開註冊（`set_embedding_provider`）。

用法（給 agent-engine、worker、api）::

    gateway = build_gateway(settings, state=RedisStateStore(redis), call_log=SqlCallLogStore(...))
    response = await gateway.complete(GatewayRequest(messages=[Message(role="user", content="…")],
                                                     metadata=RequestMetadata(agent_code="A02")))
    async for event in gateway.stream(request): ...  # TextDelta…，最後一個是 StreamDone
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from jb_one_llm import metrics as gateway_metrics
from jb_one_llm.errors import (
    BudgetExceededError,
    CircuitOpenError,
    GatewayError,
    MaxTokensExceededError,
    ProviderError,
    ProviderNotConfiguredError,
    ProviderNotImplementedError,
    ProviderRateLimitedError,
    ProviderRequestError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from jb_one_llm.masking import Masker, MaskResult, rules_from_json
from jb_one_llm.pricing import PriceTable, parse_prices
from jb_one_llm.providers.anthropic import AnthropicProvider
from jb_one_llm.providers.base import EmbeddingProvider, Provider
from jb_one_llm.providers.loadtest import LoadTestProvider
from jb_one_llm.providers.openai_embedding import OpenAIEmbeddingProvider
from jb_one_llm.providers.placeholders import (
    LocalProvider,
    OpenAIProvider,
)
from jb_one_llm.providers.voyage import VoyageProvider
from jb_one_llm.resilience import CircuitBreaker, backoff_delay
from jb_one_llm.settings import GatewaySettings
from jb_one_llm.store import CallLogStore, CallStatus, LlmCallRecord, MonthlyUsage, StateStore
from jb_one_llm.types import (
    EmbeddingInputType,
    EmbeddingRequest,
    EmbedResponse,
    GatewayRequest,
    GatewayResponse,
    ProviderEmbeddingResponse,
    ProviderResponse,
    ProviderStreamDone,
    RequestMetadata,
    StreamDone,
    StreamEvent,
    TextDelta,
    tool_calls_of,
)

logger = logging.getLogger("jb_one_llm.gateway")


@dataclass(frozen=True)
class ProviderStatus:
    name: str
    implemented: bool
    configured: bool
    default_model: str | None
    circuit_open_seconds: int


@dataclass(frozen=True)
class UsageSummary:
    month: str
    month_start: datetime
    usage: MonthlyUsage
    budget_twd: Decimal

    @property
    def percent(self) -> float:
        return float((self.usage.cost_twd / self.budget_twd * 100).quantize(Decimal("0.1")))


@dataclass(frozen=True)
class EmbeddingStatus:
    name: str
    implemented: bool
    configured: bool
    model: str
    dimensions: int


@dataclass(frozen=True)
class _Prepared:
    provider: Provider
    request: GatewayRequest
    masked_hits: dict[str, int]
    prompt_hash: str


def month_start_of(now: datetime) -> datetime:
    """月上限以 UTC 月計（#24 Implementation Decisions）。"""
    now = now.astimezone(UTC)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _usage_to_json(usage: MonthlyUsage) -> str:
    return json.dumps(
        {
            "calls": usage.calls,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cost_twd": str(usage.cost_twd),
            "unpriced_calls": usage.unpriced_calls,
        }
    )


def _usage_from_json(raw: str) -> MonthlyUsage | None:
    try:
        data = json.loads(raw)
        return MonthlyUsage(
            calls=int(data["calls"]),
            input_tokens=int(data["input_tokens"]),
            output_tokens=int(data["output_tokens"]),
            cost_twd=Decimal(data["cost_twd"]),
            unpriced_calls=int(data["unpriced_calls"]),
        )
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return None


class AIGateway:
    def __init__(
        self,
        settings: GatewaySettings,
        *,
        state: StateStore,
        call_log: CallLogStore,
        providers: list[Provider] | None = None,
        embedding_providers: list[EmbeddingProvider] | None = None,
        masker: Masker | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._state = state
        self._call_log = call_log
        self._providers: dict[str, Provider] = {}
        for provider in providers or []:
            self.set_provider(provider)
        self._embedding_providers: dict[str, EmbeddingProvider] = {}
        for embedding_provider in embedding_providers or []:
            self.set_embedding_provider(embedding_provider)
        self._masker = masker or Masker(rules_from_json(settings.ai_mask_extra_rules_json))
        self._prices = PriceTable(
            parse_prices(settings.anthropic_prices_json), settings.usd_twd_rate
        )
        self._embedding_prices = PriceTable(
            parse_prices(settings.ai_embedding_prices_json), settings.usd_twd_rate
        )
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sleep = sleep
        self._breaker = CircuitBreaker(
            state,
            key_prefix=settings.ai_redis_key_prefix,
            failure_threshold=settings.ai_circuit_failure_threshold,
            open_seconds=settings.ai_circuit_open_seconds,
        )

    # ---- Provider 管理 ----

    def set_provider(self, provider: Provider) -> None:
        """註冊或替換 Provider（測試用來注入 `testing.FakeProvider`）。"""
        self._providers[provider.name] = provider

    def provider(self, name: str) -> Provider | None:
        return self._providers.get(name)

    def set_embedding_provider(self, provider: EmbeddingProvider) -> None:
        """註冊或替換 embedding Provider（測試用來注入 `testing.FakeEmbeddingProvider`）。"""
        self._embedding_providers[provider.name] = provider

    def embedding_provider(self, name: str) -> EmbeddingProvider | None:
        return self._embedding_providers.get(name)

    @property
    def embedding_dimensions(self) -> int:
        return self._settings.ai_embedding_dimensions

    @property
    def embedding_max_batch(self) -> int:
        return self._settings.ai_embedding_max_batch

    def embedding_status(self) -> EmbeddingStatus:
        name = self._settings.ai_embedding_provider
        provider = self._embedding_providers.get(name)
        implemented = provider is not None and provider.implemented
        return EmbeddingStatus(
            name=name,
            implemented=implemented,
            configured=implemented and provider is not None and provider.configured,
            model=self._settings.ai_embedding_model,
            dimensions=self._settings.ai_embedding_dimensions,
        )

    async def aclose(self) -> None:
        """關閉所有 Provider 的連線（api lifespan 結束、worker 任務結束時呼叫）。"""
        for item in (*self._providers.values(), *self._embedding_providers.values()):
            aclose = getattr(item, "aclose", None)
            if aclose is not None:
                await aclose()

    def default_model(self, provider: str) -> str | None:
        return self._settings.anthropic_default_model if provider == "anthropic" else None

    async def provider_statuses(self) -> list[ProviderStatus]:
        return [
            ProviderStatus(
                name=p.name,
                implemented=p.implemented,
                configured=p.implemented and p.configured,
                default_model=self.default_model(p.name),
                circuit_open_seconds=await self._breaker.open_remaining(p.name),
            )
            for p in self._providers.values()
        ]

    # ---- 遮罩 ----

    def mask_text(self, text: str) -> MaskResult:
        """以 Gateway 同一套遮罩規則處理任意文字（例如視覺辨識的回傳結果，存檔前先遮罩）。"""
        return self._masker.mask(text)

    # ---- 用量 ----

    def _usage_key(self, month: str) -> str:
        return f"{self._settings.ai_redis_key_prefix}:usage:{month}"

    async def monthly_usage(self, *, fresh: bool = False) -> UsageSummary:
        start = month_start_of(self._clock())
        month = start.strftime("%Y-%m")
        key = self._usage_key(month)
        usage: MonthlyUsage | None = None
        if not fresh:
            raw = await self._state.get(key)
            usage = None if raw is None else _usage_from_json(raw)
        if usage is None:
            usage = await self._call_log.monthly_usage(start)
            await self._state.set(
                key, _usage_to_json(usage), ttl_seconds=self._settings.ai_usage_cache_seconds
            )
        return UsageSummary(month, start, usage, self._settings.ai_monthly_budget_twd)

    # ---- 呼叫 ----

    async def _prepare(self, request: GatewayRequest) -> _Prepared:
        provider = self._providers.get(request.provider)
        if provider is None or not provider.implemented:
            raise ProviderNotImplementedError(f"模型供應商 {request.provider} 尚未提供")
        if not provider.configured:
            raise ProviderNotConfiguredError(
                f"模型供應商 {request.provider} 尚未設定 API key，請聯絡資訊中心"
            )
        model = request.model or self.default_model(provider.name)
        if not model:
            raise ProviderRequestError("沒有指定模型")

        limit = self._settings.ai_max_tokens_per_call
        if request.max_tokens > limit:
            raise MaxTokensExceededError(f"單次 max_tokens 不可超過 {limit}")
        remaining = request.metadata.task_budget_remaining_tokens
        if remaining is not None and request.max_tokens > remaining:
            raise BudgetExceededError(
                f"任務的 Token 預算剩 {remaining}，不足本次呼叫的 max_tokens {request.max_tokens}"
            )

        summary = await self.monthly_usage()
        if summary.usage.cost_twd >= summary.budget_twd:
            raise BudgetExceededError(
                f"本月 AI 成本已達上限 NT${summary.budget_twd}，新的模型呼叫已停止；請聯絡資訊中心"
            )

        await self._ensure_circuit_closed(provider.name)

        masked, hits = self._masker.mask_request(request.model_copy(update={"model": model}))
        digest_source = json.dumps(
            {
                "system": masked.system,
                "messages": [m.model_dump(mode="json") for m in masked.messages],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        prompt_hash = hashlib.sha256(digest_source.encode("utf-8")).hexdigest()
        return _Prepared(provider, masked, hits, prompt_hash)

    async def _prepare_observed(self, request: GatewayRequest) -> _Prepared:
        try:
            return await self._prepare(request)
        except GatewayError as exc:
            gateway_metrics.record_rejection(provider=request.provider, error_code=exc.code)
            raise

    async def _ensure_circuit_closed(self, provider: str) -> None:
        remaining = await self._breaker.open_remaining(provider)
        if remaining:
            gateway_metrics.record_circuit_rejection(provider)
            raise CircuitOpenError(
                f"模型供應商 {provider} 連續失敗，暫停呼叫 {remaining} 秒後再試",
                retry_after=remaining,
            )

    def _translate(self, exc: ProviderError, attempts: int) -> GatewayError:
        if exc.kind == "rate_limit":
            return ProviderRateLimitedError(
                f"模型供應商限流，已嘗試 {attempts} 次仍失敗，請稍後再試"
            )
        if exc.kind == "timeout":
            seconds = self._settings.ai_request_timeout_seconds
            return ProviderTimeoutError(f"模型回應逾時（超過 {seconds:g} 秒）")
        if exc.kind == "server":
            return ProviderUnavailableError(f"模型供應商暫時無法使用（已嘗試 {attempts} 次）")
        if exc.kind == "auth":
            return ProviderRequestError("模型供應商拒絕認證：API key 無效或沒有權限")
        return ProviderRequestError(f"模型供應商拒絕請求：{exc}")

    async def _handle_failure(self, provider: str, exc: ProviderError, attempts: int) -> bool:
        """記錄失敗；回傳 True 代表可以再重試。"""
        opened = False
        if exc.counts_as_failure:
            opened = await self._breaker.record_failure(provider)
            if opened:
                gateway_metrics.record_circuit_opened(provider)
                logger.warning("llm_circuit_opened provider=%s", provider)
        if opened or not exc.retryable or attempts > self._settings.ai_max_retries:
            return False
        delay = backoff_delay(
            attempts,
            base=self._settings.ai_retry_base_delay_seconds,
            maximum=self._settings.ai_retry_max_delay_seconds,
            retry_after=exc.retry_after,
        )
        logger.info(
            "llm_retry provider=%s kind=%s attempt=%d delay=%.2f",
            provider,
            exc.kind,
            attempts,
            delay,
        )
        await self._sleep(delay)
        return True

    async def _record(
        self,
        prepared: _Prepared,
        *,
        call_id: uuid.UUID,
        status: CallStatus,
        started: float,
        attempts: int,
        stream: bool,
        response: ProviderResponse | None = None,
        error_code: str | None = None,
    ) -> tuple[int, Decimal | None]:
        request = prepared.request
        model = request.model or ""
        latency_ms = int((time.monotonic() - started) * 1000)
        cost: Decimal | None = Decimal(0)
        input_tokens = output_tokens = 0
        stop_reason = None
        if response is not None:
            input_tokens = response.usage.input_tokens
            output_tokens = response.usage.output_tokens
            stop_reason = response.stop_reason
            cost = self._prices.cost_twd(model, response.usage)
            if cost is None and response.model != model:
                cost = self._prices.cost_twd(response.model, response.usage)
            if cost is None:
                logger.warning("llm_price_missing model=%s（成本記為 null）", model)
        metadata = request.metadata
        record = LlmCallRecord(
            id=call_id,
            provider=prepared.provider.name,
            model=model,
            status=status,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            cost_twd=cost,
            attempts=attempts,
            masked_hits=prepared.masked_hits,
            masked_prompt_hash=prepared.prompt_hash,
            stream=stream,
            stop_reason=stop_reason,
            error_code=error_code,
            task_id=metadata.task_id,
            agent_code=metadata.agent_code,
            project_id=metadata.project_id,
            user_id=metadata.user_id,
            metadata=metadata.call_metadata(),
        )
        gateway_metrics.record_call(
            provider=record.provider,
            model=model,
            agent_code=metadata.agent_code,
            status=status,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_twd=cost,
            latency_seconds=latency_ms / 1000,
            error_code=error_code,
        )
        try:
            await self._call_log.record(record)
        except Exception:
            # 呼叫已經花了錢，結果仍回給呼叫端；紀錄失敗只留錯誤日誌（不含內容）。
            logger.exception("llm_call_record_failed call_id=%s", call_id)
        await self._state.delete(self._usage_key(month_start_of(self._clock()).strftime("%Y-%m")))
        return latency_ms, cost

    def _response(
        self,
        prepared: _Prepared,
        call_id: uuid.UUID,
        result: ProviderResponse,
        latency_ms: int,
        cost: Decimal | None,
    ) -> GatewayResponse:
        return GatewayResponse(
            call_id=call_id,
            provider=prepared.provider.name,
            model=prepared.request.model or result.model,
            content=result.content,
            tool_calls=tool_calls_of(result.content),
            usage=result.usage,
            stop_reason=result.stop_reason,
            latency_ms=latency_ms,
            cost_twd=cost,
            masked_hits=prepared.masked_hits,
        )

    async def complete(self, request: GatewayRequest) -> GatewayResponse:
        prepared = await self._prepare_observed(request)
        provider = prepared.provider
        timeout = self._settings.ai_request_timeout_seconds
        call_id = uuid.uuid4()
        started = time.monotonic()
        attempts = 0
        while True:
            attempts += 1
            try:
                if attempts > 1:
                    await self._ensure_circuit_closed(provider.name)
                try:
                    result = await asyncio.wait_for(
                        provider.complete(prepared.request, timeout=timeout), timeout
                    )
                except TimeoutError:
                    raise ProviderError("timeout", "Gateway 逾時") from None
                except NotImplementedError:
                    raise ProviderNotImplementedError(
                        f"模型供應商 {provider.name} 尚未提供"
                    ) from None
            except ProviderError as exc:
                if await self._handle_failure(provider.name, exc, attempts):
                    continue
                error = self._translate(exc, attempts)
                await self._record(
                    prepared,
                    call_id=call_id,
                    status="failed",
                    started=started,
                    attempts=attempts,
                    stream=False,
                    error_code=error.code,
                )
                raise error from None
            except CircuitOpenError as error:
                await self._record(
                    prepared,
                    call_id=call_id,
                    status="failed",
                    started=started,
                    attempts=attempts - 1,
                    stream=False,
                    error_code=error.code,
                )
                raise
            break
        await self._breaker.record_success(provider.name)
        latency_ms, cost = await self._record(
            prepared,
            call_id=call_id,
            status="succeeded",
            started=started,
            attempts=attempts,
            stream=False,
            response=result,
        )
        return self._response(prepared, call_id, result, latency_ms, cost)

    async def stream(self, request: GatewayRequest) -> AsyncGenerator[StreamEvent]:
        """串流：先吐 `TextDelta`，最後一個事件是 `StreamDone`（含完整回應、成本）。

        只有在還沒吐出任何文字前才會重試；逾時是「兩個事件之間」超過設定秒數。
        呼叫端中途停止讀取時，以 `CANCELLED` 記一筆失敗紀錄。
        """
        prepared = await self._prepare_observed(request)
        provider = prepared.provider
        timeout = self._settings.ai_request_timeout_seconds
        call_id = uuid.uuid4()
        started = time.monotonic()
        attempts = 0
        recorded = False
        try:
            while True:
                attempts += 1
                emitted = False
                final: ProviderResponse | None = None
                try:
                    if attempts > 1:
                        await self._ensure_circuit_closed(provider.name)
                    events = provider.stream(prepared.request, timeout=timeout)
                    try:
                        while True:
                            try:
                                event = await asyncio.wait_for(anext(events), timeout)
                            except StopAsyncIteration:
                                break
                            except TimeoutError:
                                raise ProviderError("timeout", "Gateway 逾時") from None
                            except NotImplementedError:
                                raise ProviderNotImplementedError(
                                    f"模型供應商 {provider.name} 尚未提供"
                                ) from None
                            if isinstance(event, TextDelta):
                                emitted = True
                                yield event
                            elif isinstance(event, ProviderStreamDone):
                                final = event.response
                    finally:
                        aclose = getattr(events, "aclose", None)
                        if aclose is not None:
                            await aclose()
                    if final is None:
                        raise ProviderError("server", "串流在完成前結束")
                except ProviderError as exc:
                    if not emitted and await self._handle_failure(provider.name, exc, attempts):
                        continue
                    if (
                        emitted
                        and exc.counts_as_failure
                        and await self._breaker.record_failure(provider.name)
                    ):
                        gateway_metrics.record_circuit_opened(provider.name)
                        logger.warning("llm_circuit_opened provider=%s", provider.name)
                    error = self._translate(exc, attempts)
                    recorded = True
                    await self._record(
                        prepared,
                        call_id=call_id,
                        status="failed",
                        started=started,
                        attempts=attempts,
                        stream=True,
                        error_code=error.code,
                    )
                    raise error from None
                except CircuitOpenError as error:
                    recorded = True
                    await self._record(
                        prepared,
                        call_id=call_id,
                        status="failed",
                        started=started,
                        attempts=attempts - 1,
                        stream=True,
                        error_code=error.code,
                    )
                    raise
                break
            await self._breaker.record_success(provider.name)
            recorded = True
            latency_ms, cost = await self._record(
                prepared,
                call_id=call_id,
                status="succeeded",
                started=started,
                attempts=attempts,
                stream=True,
                response=final,
            )
            yield StreamDone(response=self._response(prepared, call_id, final, latency_ms, cost))
        finally:
            if not recorded:
                await self._record(
                    prepared,
                    call_id=call_id,
                    status="failed",
                    started=started,
                    attempts=attempts,
                    stream=True,
                    error_code="CANCELLED",
                )

    # ---- Embedding（P6-f，#70；ADR-0018）----

    async def embed(
        self,
        texts: list[str],
        *,
        metadata: RequestMetadata | None = None,
        input_type: EmbeddingInputType | None = None,
    ) -> EmbedResponse:
        """把文字轉成向量。每段文字先以同一套規則遮罩，只有遮罩後的文字會送到供應商。

        `texts` 至少一段、最多 `AI_EMBEDDING_MAX_BATCH` 段（呼叫端自己分批）。
        回傳向量順序與 `texts` 相同，維度一定等於 `AI_EMBEDDING_DIMENSIONS`。
        """
        metadata = metadata or RequestMetadata()
        settings = self._settings
        if not texts:
            raise ProviderRequestError("沒有要轉成向量的文字")
        if len(texts) > settings.ai_embedding_max_batch:
            raise ProviderRequestError(
                f"單次 embedding 最多 {settings.ai_embedding_max_batch} 段文字"
            )
        name = settings.ai_embedding_provider
        provider = self._embedding_providers.get(name)
        if provider is None or not provider.implemented:
            raise ProviderNotImplementedError(f"embedding 供應商 {name} 尚未提供")
        if not provider.configured:
            raise ProviderNotConfiguredError(
                f"embedding 供應商 {name} 尚未設定 API key，請聯絡資訊中心"
            )
        summary = await self.monthly_usage()
        if summary.usage.cost_twd >= summary.budget_twd:
            raise BudgetExceededError(
                f"本月 AI 成本已達上限 NT${summary.budget_twd}，新的模型呼叫已停止；請聯絡資訊中心"
            )
        await self._ensure_circuit_closed(provider.name)

        hits: dict[str, int] = {}
        masked_texts: list[str] = []
        for text in texts:
            mask_result = self._masker.mask(text)
            masked_texts.append(mask_result.text)
            for rule, count in mask_result.hits.items():
                hits[rule] = hits.get(rule, 0) + count
        digest = hashlib.sha256(
            json.dumps(masked_texts, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        request = EmbeddingRequest(
            model=settings.ai_embedding_model,
            texts=masked_texts,
            input_type=input_type,
            dimensions=settings.ai_embedding_dimensions,
        )

        timeout = settings.ai_request_timeout_seconds
        call_id = uuid.uuid4()
        started = time.monotonic()
        attempts = 0

        async def record(
            status: CallStatus,
            attempts_made: int,
            response: ProviderEmbeddingResponse | None = None,
            error_code: str | None = None,
        ) -> tuple[int, Decimal | None]:
            latency_ms = int((time.monotonic() - started) * 1000)
            cost: Decimal | None = Decimal(0)
            tokens = 0
            if response is not None:
                tokens = response.usage.input_tokens
                cost = self._embedding_prices.cost_twd(request.model, response.usage)
                if cost is None and response.model and response.model != request.model:
                    cost = self._embedding_prices.cost_twd(response.model, response.usage)
                if cost is None:
                    logger.warning("llm_price_missing model=%s（成本記為 null）", request.model)
            entry = LlmCallRecord(
                id=call_id,
                provider=provider.name,
                model=request.model,
                status=status,
                input_tokens=tokens,
                output_tokens=0,
                latency_ms=latency_ms,
                cost_twd=cost,
                attempts=attempts_made,
                masked_hits=hits,
                masked_prompt_hash=digest,
                stream=False,
                error_code=error_code,
                task_id=metadata.task_id,
                agent_code=metadata.agent_code,
                project_id=metadata.project_id,
                user_id=metadata.user_id,
                call_type="embedding",
            )
            try:
                await self._call_log.record(entry)
            except Exception:
                logger.exception("llm_call_record_failed call_id=%s", call_id)
            await self._state.delete(
                self._usage_key(month_start_of(self._clock()).strftime("%Y-%m"))
            )
            return latency_ms, cost

        while True:
            attempts += 1
            try:
                if attempts > 1:
                    await self._ensure_circuit_closed(provider.name)
                try:
                    result = await asyncio.wait_for(
                        provider.embed(request, timeout=timeout), timeout
                    )
                except TimeoutError:
                    raise ProviderError("timeout", "Gateway 逾時") from None
                except NotImplementedError:
                    raise ProviderNotImplementedError(
                        f"embedding 供應商 {provider.name} 尚未提供"
                    ) from None
                if len(result.vectors) != len(masked_texts) or any(
                    len(vector) != request.dimensions for vector in result.vectors
                ):
                    raise ProviderError(
                        "bad_request",
                        "embedding 維度或數量和設定不符"
                        f"（AI_EMBEDDING_DIMENSIONS={request.dimensions}）",
                    )
            except ProviderError as exc:
                if await self._handle_failure(provider.name, exc, attempts):
                    continue
                error = self._translate(exc, attempts)
                await record("failed", attempts, error_code=error.code)
                raise error from None
            except CircuitOpenError as error:
                await record("failed", attempts - 1, error_code=error.code)
                raise
            break
        await self._breaker.record_success(provider.name)
        latency_ms, cost = await record("succeeded", attempts, response=result)
        return EmbedResponse(
            call_id=call_id,
            provider=provider.name,
            model=request.model,
            vectors=result.vectors,
            usage=result.usage,
            latency_ms=latency_ms,
            cost_twd=cost,
            masked_hits=hits,
            dimensions=request.dimensions,
        )


def build_gateway(
    settings: GatewaySettings,
    *,
    state: StateStore,
    call_log: CallLogStore,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    fake_tool_inputs: Mapping[str, Mapping[str, Any]] | None = None,
) -> AIGateway:
    """正式組裝：Anthropic（依 key 決定是否已設定）＋ OpenAI／Local 佔位；
    embedding：Voyage、OpenAI（各依 key；ADR-0018）。

    `AI_FAKE_PROVIDER=true`（只允許非 production，見 `GatewaySettings`）時，Anthropic 換成
    `LoadTestProvider`（壓力測試用，不連外部）；`fake_tool_inputs` 是它遇到工具呼叫時的固定輸入
    （工具名稱 → 輸入），由呼叫端（worker）提供，Gateway 本身不認識任何 Agent 的工具。
    """
    anthropic_provider: Provider
    if settings.ai_fake_provider:
        anthropic_provider = LoadTestProvider(
            delay_seconds=settings.ai_fake_provider_delay_seconds, tool_inputs=fake_tool_inputs
        )
    else:
        key = settings.anthropic_api_key
        anthropic_provider = AnthropicProvider(
            None if key is None else key.get_secret_value(), base_url=settings.anthropic_base_url
        )
    voyage_key = settings.voyage_api_key
    voyage_provider = VoyageProvider(
        None if voyage_key is None else voyage_key.get_secret_value(),
        base_url=settings.voyage_base_url,
    )
    openai_key = settings.openai_api_key
    openai_embedding_provider = OpenAIEmbeddingProvider(
        None if openai_key is None else openai_key.get_secret_value(),
        base_url=settings.openai_base_url,
    )
    return AIGateway(
        settings,
        state=state,
        call_log=call_log,
        providers=[anthropic_provider, OpenAIProvider(), LocalProvider()],
        embedding_providers=[voyage_provider, openai_embedding_provider],
        clock=clock,
        sleep=sleep,
    )
