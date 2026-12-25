# integrations/llm — AI Gateway（`jb-one-llm`）

平台唯一能呼叫模型的出口（ADR-0004、0014）。apps/api 以 path dependency 引用（`apps/api/pyproject.toml` 的 `[tool.uv.sources]`），
`apps/agent-engine`、`apps/worker` 也照同樣方式引用（worker 程序內執行 Gateway），所以獨立成套件，不放在 apps/api 裡。

| 模組 | 內容 |
|---|---|
| `gateway.py` | `AIGateway.complete()`／`stream()`：遮罩 → 預算 → 熔斷 → Provider（逾時、429／5xx 退避重試）→ 寫 `llm_calls` |
| `types.py` | `GatewayRequest`、`GatewayResponse`、`Message`、內容區塊、串流事件 |
| `masking.py` | 規則式遮罩（身分證、居留證、手機、市話、Email、信用卡、銀行帳號、統編），可由設定追加規則 |
| `pricing.py` | 價格表 × 匯率 → NT$ |
| `providers/` | `AnthropicProvider`（官方 SDK，支援 tool use 與串流）；`OpenAIProvider`、`LocalProvider` 只有骨架 |
| `resilience.py` | 熔斷器（狀態存在 Redis）、退避計算 |
| `metrics.py` | Prometheus 指標（#45）：呼叫、失敗、Token、成本、耗時、熔斷開路／拒絕；由 api 的 `/metrics` 與 worker 的指標 server 匯出 |
| `store.py` | `StateStore`（Redis 實作）與 `CallLogStore` 介面（SQL 實作在 `apps/api/app/services/llm_calls.py`） |
| `settings.py` | `GatewaySettings`：API key 只在這裡讀 |
| `agents_catalog.py` | 12 個 Agent 的清單，seed 依此同步 `agents` 表 |
| `testing.py` | `FakeProvider`、記憶體版 store、`make_test_gateway()`，給後續票的測試重用 |

## 呼叫方式

```python
from jb_one_llm import GatewayRequest, Message, RequestMetadata

response = await gateway.complete(
    GatewayRequest(
        system="你是需求分析師…",
        messages=[Message(role="user", content="幫我建一套設備管理系統")],
        max_tokens=8000,
        metadata=RequestMetadata(task_id=task.id, agent_code="A02", project_id=project.id),
    )
)
response.text, response.tool_calls, response.usage, response.cost_twd, response.masked_hits

async for event in gateway.stream(request):
    if event.type == "text_delta":
        ...
    else:
        final = event.response  # StreamDone
```

強制工具呼叫（結構化輸出）用 `tool_choice=ToolChoice(type="tool", name="submit_…")`；
要存檔的模型回傳文字（例如圖片辨識結果）用 `gateway.mask_text(text)` 套同一套遮罩規則。

失敗一律丟 `GatewayError` 的子類，`code`（例如 `AI_BUDGET_EXCEEDED`、`AI_CIRCUIT_OPEN`、`AI_PROVIDER_TIMEOUT`）
與 `http_status` 固定，`message` 可直接給使用者看。

## 環境變數

見根目錄 `.env.example` 的「AI Gateway」段落。`ANTHROPIC_API_KEY` 只由 `GatewaySettings` 讀取，不會出現在回應、日誌或稽核。

## 測試

測試放在 `apps/api/tests/test_llm_*.py`（沿用 apps/api 的 pytest 設定與 CI）。lint／型別檢查從 apps/api 執行：

```bash
cd apps/api
uv run ruff check ../../integrations/llm && uv run mypy ../../integrations/llm
```
