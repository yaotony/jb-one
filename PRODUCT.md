# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Next.js 16 + React 19 + TypeScript，UI 元件採 shadcn/ui（規格書 4.2）。後端 FastAPI。設計稿先以獨立 HTML Artifact 呈現，之後由前端票（yaotony/jb-one#4 起）照稿實作。

## Users

主要使用者：傑報（JB）公司內各部門的一般員工，不會寫程式。他們偶爾進平台，用自然語言提出「幫我建一套 ○○ 管理系統」的需求、看 AI 進度、試用產出的應用，然後回去做本業。使用場景是明亮辦公室裡的公司桌機或筆電（1366～1920 寬），偶爾用手機看進度。

次要使用者：資訊中心（IT Admin、System Admin）管理 Agent、模型、部署、權限與稽核；Project Owner 管理專案與成員；Auditor 唯讀查紀錄。

## Product Purpose

AI Enterprise Builder 讓企業內任何人用自然語言描述需求，由 AI Agent 團隊完成需求分析、設計、開發、測試、部署與維運，產出真正可用的企業應用。成功的定義：部門不再向資訊中心開發需求單排隊，而是自己在平台提需求，標準化的開發由 AI 完成，資訊中心專注平台、資安與高複雜度需求。

## Positioning

不是聊天機器人，也不是 AI coding 工具，而是一支虛擬軟體開發團隊：12 個分工 Agent（Orchestrator、Requirement、Architect、UI、Database、Backend、Frontend、Workflow、QA、Security、DevOps、Maintenance）在使用者眼前依序工作，產出的應用跑在平台的 Metadata Runtime 上，不需要工程師接手。

## Operating Context

- 使用者從提需求到拿到可用應用，中間會多次回到同一個 Project 繼續對話修改（ADR-0003：一個 Project 對一個 Application）。
- AI 任務是非同步長任務，進度以 SSE 即時推播；使用者需要同時看到對話、各 Agent 階段狀態與產出文件（規格 7.3 三欄）。
- 發布到正式環境一律人工核准（ADR-0008），所以「發布申請與核准」是常態操作。
- 簽核流程在 Metadata Runtime 執行，n8n 只做通知、排程、串接（ADR-0011）。
- 登入：公司 Entra ID SSO 或平台帳密，同一帳號（ADR-0013）。

## Capabilities and Constraints

- 功能中心（規格 7.1）：Dashboard、AI 開發工作區、專案管理、AI Agent 中心、應用程式中心、自動化中心、QA 測試中心、DevOps 中心、維運中心、系統管理。
- 側邊選單依權限碼過濾；一般員工只看得到 Dashboard、AI 開發工作區、專案管理、應用程式中心。
- Project 可見性：成員＋部門管理者＋平台管理者（ADR-0010）。
- Agent 的 prompt／工具在程式碼裡，後台只能調啟用、模型、Token 預算、重試（ADR-0005）；沒有「建立 Agent」。
- 應用有兩種組成：Application DSL（Metadata 應用）與附掛的程式碼服務（ADR-0001、0002）。
- 術語依 `GLOSSARY.md`：發布／回復／簽核／自動化流程／程式碼服務／專案成員／應用使用者。
- 介面語言：繁體中文為主，Agent、DSL、Token、API 等技術術語保留英文。
- 未決：Dashboard 的成本指標顯示幣別與精度；知識庫介面細節（Phase 6）。

## Brand Commitments

無既有品牌限制（owner 2026-12-25）。產品名暫用「AI Enterprise Builder」。

## Evidence on Hand

- 規格書：`AI Enterprise Builder－PRD、SRS 與技術開發規格書 v1.0.md`（第七章為 UI 規劃）。
- 決策：`docs/adr/0001～0013`。
- 無真實資料、截圖或客戶案例；設計稿內的專案、任務、成本數字皆為示範資料，須標示。

## Product Principles

- 一般員工不需懂開發流程也能提需求、看懂進度、拿到應用。
- AI 在做什麼永遠看得見：每個 Agent 的階段、狀態、產出都可追溯。
- 不顯示假成果：沒有資料的指標不出現，示範資料要標明。
- 高風險操作（正式發布、刪除、權限）要停下來讓人決定。
- 密度為工作服務：管理者頁面可以密，員工頁面要留白。

## Accessibility & Inclusion

明亮辦公室環境，淺色為預設；文字對比至少 4.5:1；全鍵盤可操作；繁體中文字型需有完整字集。
