# 第一版 AI Gateway 以 Anthropic Claude 為主要模型供應商，預留 OpenAI

AI Gateway（ADR-0004）定義統一的 provider 介面；第一版只實作 Anthropic provider（預設 `claude-sonnet-5-5`，需要深度推理的 Agent 可設 `claude-opus-5-5`）。OpenAI provider 只保留介面、設定欄位與一個未實作的佔位，不接 API。本地模型 provider 同 ADR-0004，只預留。

## 考慮過的選項

- **OpenAI GPT 為主**：規格書 4.2 寫的是 GPT API，但平台開發與 Agent prompt 都以 Claude 為基準在調，再換一家會多一輪調校。
- **兩家都實作**：Agent 設定可選任一家，但第一版沒有需要雙供應商的情境，而且每家的 tool use、串流格式都要各寫測試。

## 後果

- Agent 的 `model_provider`／`model_name` 欄位值第一版只有 `anthropic` 一種合法值。
- Gateway 的介面要能表達串流、工具呼叫、system prompt、token 用量，才能在之後加 OpenAI 時不改 Agent。
- 成本統計以 Anthropic 的 token 計價表為準，價格放設定不寫死。
