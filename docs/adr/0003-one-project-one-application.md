# 一個 Project 只產生一個 Application

規格書的 ERD 允許一個 Project 有多個 Application。第一版改成一對一：`applications.project_id` 加上 unique。

- **Project**：開發一個應用的工作空間，放對話、需求、規格文件與 Agent 任務。
- **Application**：產出物，放 Application DSL、程式碼服務、版本與部署。

「修改既有應用」就是回到同一個 Project 繼續對話，不另外開 Project。

## 考慮過的選項

- **一對多**：需求、規格、Agent 任務都要再標註屬於哪個應用，AI 工作區也要多一層「選擇應用」，但目前沒有實際需要多個應用的情境。
- **合併成一個實體**：要改掉 Phase 0/1 已規劃的 `projects` 資料表和「專案管理」選單。而且還沒有任何產出的專案，不適合叫做 Application。

## 後果

將來真的需要「一個專案多個應用」時，拿掉 unique 限制，再補上需求與任務的應用歸屬欄位即可。
