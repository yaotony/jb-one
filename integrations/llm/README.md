# integrations/llm — AI Gateway（`jb-one-llm`）

平台唯一能呼叫模型的出口（ADR-0004、0014）。apps/api 以 path dependency 引用（`apps/api/pyproject.toml` 的 `[tool.uv.sources]`），
`apps/agent-engine`、`apps/worker` 也照同樣方式引用（worker 程序內執行 Gateway），所以獨立成套件，不放在 apps/api 裡。

| 模組 | 內容 |
|---|---|
| `gateway.py` | `AIGateway.complete()`／`stream()`：遮罩 → 預算 → 熔斷 → Provider（逾時、429／5xx 退避重試）→ 寫 `llm_calls`；`embed()`：同一流程，對象是 embedding Provider（ADR-0018） |
| `types.py` | `GatewayRequest`、`GatewayResponse`、`Message`、內容區塊、串流事件 |
| `masking.py` | 規則式遮罩（身分證、居留證、手機、市話、Email、信用卡、銀行帳號、統編），可由設定追加規則 |
| `pricing.py` | 價格表 × 匯率 → NT$ |
| `providers/` | `AnthropicProvider`（官方 SDK，支援 tool use 與串流）；`OpenAIProvider`、`LocalProvider` 只有骨架。embedding：`EmbeddingProvider` protocol（`base.py`）、`VoyageProvider`（`voyage.py`，httpx 呼叫 `POST /v1/embeddings`，不用 SDK）、`OpenAIEmbeddingProvider`（`openai_embedding.py`，httpx 呼叫 `POST {OPENAI_BASE_URL}/v1/embeddings`，已實作） |
| `resilience.py` | 熔斷器（狀態存在 Redis）、退避計算 |
| `metrics.py` | Prometheus 指標（#45）：呼叫、失敗、Token、成本、耗時、熔斷開路／拒絕；由 api 的 `/metrics` 與 worker 的指標 server 匯出 |
| `store.py` | `StateStore`（Redis 實作）與 `CallLogStore` 介面（SQL 實作在 `apps/api/app/services/llm_calls.py`） |
| `settings.py` | `GatewaySettings`：API key 只在這裡讀 |
| `agents_catalog.py` | 12 個 Agent 的清單，seed 依此同步 `agents` 表 |
| `testing.py` | `FakeProvider`、`FakeEmbeddingProvider`、記憶體版 store、`make_test_gateway()`，給後續票的測試重用 |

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

## Embedding（`embed()`，知識庫用）

```python
response = await gateway.embed(
    ["第一段文字", "第二段文字"],
    metadata=RequestMetadata(user_id=user.id, project_id=project.id),
    input_type="document",  # 文件段落用 "document"，查詢句用 "query"，不分用 None
)
response.vectors  # list[list[float]]，順序同輸入，維度一定等於 AI_EMBEDDING_DIMENSIONS
response.usage, response.cost_twd, response.masked_hits, response.dimensions, response.call_id
```

- 流程：embedding Provider 檢查（未實作 501、未設定 503）→ 每月成本上限 → 熔斷 → **逐段遮罩**（與對話同一套規則）→ Provider（逾時、429／5xx 退避重試，同 `complete()`）→ 檢查向量數量與維度（不符回 `AI_PROVIDER_REJECTED`、不重試）→ 寫 `llm_calls`。
- `llm_calls`：`call_type = embedding`、`input_tokens`、`output_tokens = 0`、成本、遮罩命中、遮罩後內容的 SHA-256；不存原文與向量。
- 單次最多 `AI_EMBEDDING_MAX_BATCH`（預設 64）段，呼叫端自己分批。
- `EmbeddingProvider`（`providers/base.py`）和對話的 `Provider` 是不同介面，用 `gateway.set_embedding_provider()` 註冊；對話 Provider 清單（Agent 管理頁、`GET /ai/providers`）不會出現 voyage、openai embedding。
- `OpenAIEmbeddingProvider`：`Authorization: Bearer OPENAI_API_KEY`，body 含 `model`、`input`（批次）、`dimensions`（只對 `text-embedding-3-*` 送；`text-embedding-ada-002` 不送，維度不符由 Gateway 擋下）、`encoding_format: "float"`；回應依 `index` 還原順序，用量取 `usage.prompt_tokens`。401／403 → `AI_PROVIDER_REJECTED`，訊息不含 key；429／5xx／逾時由 Gateway 退避重試與熔斷。
- `VoyageProvider`：`Authorization: Bearer VOYAGE_API_KEY`，body 含 `input`、`model`、`truncation: true`、`input_type`、`output_dimension`（`output_dimension` 只對 voyage-3.5、voyage-3-large、voyage-code-3、voyage-4 系列送）。錯誤轉成 `ProviderError`，訊息不含 key 與內容。
- 維度寫死在資料庫 `knowledge_chunks.embedding vector(N)`，N 是 migration 0021 執行當下的 `AI_EMBEDDING_DIMENSIONS`；換模型或維度要新 migration 並重新處理全部文件。
- 測試用 `FakeEmbeddingProvider`（`jb_one_llm.testing`）：以特徵雜湊產生確定性向量，共用詞越多越相近；`script` 可放 `FakeStep.error(...)`、`FakeStep.timeout()` 先失敗幾次，`dimensions` 可刻意回錯誤維度，`requests` 留下收到的（已遮罩）請求。

```python
from jb_one_llm.testing import FakeEmbeddingProvider

gateway.set_embedding_provider(FakeEmbeddingProvider())
```

## 環境變數

見根目錄 `.env.example` 的「AI Gateway」與「Embedding」段落。`ANTHROPIC_API_KEY`、`VOYAGE_API_KEY`、`OPENAI_API_KEY` 只由 `GatewaySettings` 讀取，不會出現在回應、日誌或稽核。embedding 相關：`AI_EMBEDDING_PROVIDER`（`voyage`／`openai`，預設 `voyage`）、`AI_EMBEDDING_MODEL`（留空 = 依供應商：voyage → `voyage-3.5`、openai → `text-embedding-3-small`）、`AI_EMBEDDING_DIMENSIONS`（預設 1024，上限 2000）、`AI_EMBEDDING_MAX_BATCH`（64）、`AI_EMBEDDING_PRICES_JSON`（預設 voyage-3.5 0.06、voyage-3.5-lite 0.02、voyage-3-large 0.18、voyage-3 0.06、text-embedding-3-small 0.02、text-embedding-3-large 0.13 USD／百萬 token）、`VOYAGE_API_KEY`、`VOYAGE_BASE_URL`（一般不設）、`OPENAI_API_KEY`、`OPENAI_BASE_URL`（選填，相容端點）。

## 測試

測試放在 `apps/api/tests/test_llm_*.py`（沿用 apps/api 的 pytest 設定與 CI）。lint／型別檢查從 apps/api 執行：

```bash
cd apps/api
uv run ruff check ../../integrations/llm && uv run mypy ../../integrations/llm
```
