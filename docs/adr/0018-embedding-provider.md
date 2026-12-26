# Embedding 經 AI Gateway 的 `embed()`，第一版用 Voyage AI（voyage-3.5、1024 維）

知識庫（P6-f，#70）需要把文件段落與查詢句轉成向量。Anthropic 沒有 embedding API，官方文件推薦 Voyage AI，所以第一版的 embedding provider 用 Voyage（預設 `voyage-3.5`、1024 維）。

呼叫方式與對話一樣只有一個出口：`AIGateway.embed()`（ADR-0004、0014）。它對每一段文字先套同一套規則遮罩，只把遮罩後的文字送給供應商，再統一做每月成本上限、熔斷、逾時與退避重試，並寫 `llm_calls`（`call_type = embedding`，不存原文）。embedding Provider 與對話 Provider 分開註冊（`EmbeddingProvider` 與 `Provider` 是不同介面），所以 Agent 管理頁的對話 Provider 清單不會出現 voyage。Voyage 以 HTTP API 呼叫（httpx），不加 SDK。

**OpenAI embedding 為第二個可用供應商（#115）。** `OpenAIEmbeddingProvider`（`POST {OPENAI_BASE_URL 或 https://api.openai.com}/v1/embeddings`，httpx，不加 SDK）已實作，以 `AI_EMBEDDING_PROVIDER=openai` 切換；預設模型 `text-embedding-3-small`（也可設 `text-embedding-3-large`），請求帶 `dimensions = AI_EMBEDDING_DIMENSIONS`（預設 1024）與 `encoding_format = float`，所以資料表不用改。`dimensions` 只對 `text-embedding-3-*` 送；`text-embedding-ada-002` 維度固定 1536，不送，與設定不符會被 Gateway 的維度檢查擋下。流程與 Voyage 完全相同（遮罩、每月上限、熔斷、重試、`llm_calls`）。`AI_EMBEDDING_MODEL` 未設定時依供應商取預設（voyage → `voyage-3.5`）。**選擇條件**：預設仍是 Voyage（官方文件推薦、品質佳）；組織已有 OpenAI 合約或帳單、或不想多開 Voyage 帳號時改用 OpenAI。對話 Provider 仍只有 Anthropic（ADR-0014 不變），`OPENAI_API_KEY` 只用在 embedding。**不同供應商或模型的向量不在同一個向量空間**，切換後要把全部文件重新處理；兩家不可混用在同一批文件。

**本地 embedding 不在本票範圍**：因此不能送雲端的資料分級（`KNOWLEDGE_CLOUD_BLOCKED_CLASSIFICATIONS`）不產生向量、標示「不可被 AI 使用」，而不是退回本地模型。

## 考慮過的選項

- **只用 OpenAI text-embedding-3**：品質與價格都可以，但官方文件對 embedding 的建議是 Voyage，所以第一版預設 Voyage；有雙供應商需求後（#115）補上 OpenAI 作為第二個可用供應商，不取代預設。
- **本地 embedding 模型**：資料不出內網，但要自己維運推論服務（GPU 或 CPU 效能、模型更新），第一版沒有這個人力；也和 ADR-0004「本地模型只預留」一致。之後要處理 `confidential` 文件時再開票。
- **pgvector 以外的向量庫**（Qdrant、Milvus…）：多一套要備份與維運的服務，也無法在同一個 SQL 裡一次過濾部門、分級與狀態；知識量在第一版的規模下，pgvector（postgres 已內建、HNSW 索引）足夠。
- **直接在知識庫程式碼呼叫 Voyage**：繞過遮罩、預算與 `llm_calls`，違反 ADR-0004，不採用。

## 後果

- 多一個供應商 key（`VOYAGE_API_KEY`；改用 OpenAI 時是 `OPENAI_API_KEY`）與帳單；key 只由 `GatewaySettings` 讀取，規則同 `ANTHROPIC_API_KEY`。
- 向量維度寫死在 migration（`knowledge_chunks.embedding vector(N)`，N 取 upgrade 當下的 `AI_EMBEDDING_DIMENSIONS`，預設 1024、上限 2000）。換模型或維度要新增 migration 並把全部文件重新處理；處理前會檢查資料庫維度與設定一致，不一致就標失敗。
- 遮罩是規則式（見 `SECURITY.md`），不涵蓋姓名、地址等；知識文件的內文會（遮罩後）送到 Voyage，所以要把不能送雲端的文件設成被封鎖的分級。`knowledge_chunks.content` 在資料庫內保存的是原文（未遮罩），只有送出的版本被遮罩。
- Voyage 的價格是依公開價目預設（voyage-3.5 為 USD 0.06／百萬 token），**需 owner 確認**後以 `AI_EMBEDDING_PRICES_JSON` 覆寫。
- OpenAI 預設價（USD／百萬 token）：`text-embedding-3-small` 0.02、`text-embedding-3-large` 0.13，同樣可用 `AI_EMBEDDING_PRICES_JSON` 覆寫。
- embedding 的成本計入同一個每月上限（`AI_MONTHLY_BUDGET_TWD`）；達上限時文件處理失敗，可在額度恢復後重新處理。
