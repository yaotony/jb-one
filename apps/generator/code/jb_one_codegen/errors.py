"""模板渲染與合約驗證的錯誤。"""

from __future__ import annotations


class CodegenError(ValueError):
    """合約、服務種類或名稱不合格時丟出；訊息是給人與 Agent 看的中文說明。"""
