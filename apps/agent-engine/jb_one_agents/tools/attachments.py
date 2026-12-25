"""內部工具 `read_attachment_text`：附件 → 文字。

- 已有抽出文字（PDF／Word／Excel／純文字）：直接用。
- 圖片且沒有文字：把圖片 base64 放進 content block 經 Gateway 視覺辨識；回傳文字先套 Gateway 的
  遮罩規則，再寫回 `attachments.extracted_text`（之後的任務不必重新辨識）。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Literal, cast

from jb_one_agents.agents.base import AgentRuntime, AttachmentInput
from jb_one_llm import GatewayRequest, ImageBlock, Message, TextBlock

# Anthropic 單張圖片上限 5 MB
IMAGE_MAX_BYTES = 5 * 1024 * 1024
VISION_MAX_TOKENS = 2048
VISION_PROMPT = (
    "這是使用者為了說明系統需求而上傳的圖片（可能是表單、流程圖、系統截圖或白板照片）。"
    "請用繁體中文完整列出圖片中的文字、欄位、表格內容與流程步驟，保留原本的結構（標題、清單、表格），"
    "最後用一兩句話說明這張圖在描述什麼。不要推測圖片以外的內容。"
)

ImageMediaType = Literal["image/png", "image/jpeg", "image/gif", "image/webp"]
_VISION_TYPES: frozenset[str] = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


@dataclass(frozen=True)
class AttachmentText:
    attachment: AttachmentInput
    text: str | None
    recognized: bool = False
    note: str | None = None


async def read_attachment_text(
    runtime: AgentRuntime, attachment: AttachmentInput, *, step: str = "vision"
) -> AttachmentText:
    if attachment.extracted_text:
        return AttachmentText(attachment, attachment.extracted_text)
    if not attachment.is_image:
        return AttachmentText(attachment, None, note="沒有可讀的文字")
    if attachment.mime not in _VISION_TYPES:
        return AttachmentText(attachment, None, note="不支援的圖片格式")

    data = await runtime.read_attachment_bytes(attachment.id)
    if len(data) > IMAGE_MAX_BYTES:
        await runtime.log(
            "tool",
            tool="read_attachment_text",
            attachment_id=str(attachment.id),
            skipped="image_too_large",
        )
        return AttachmentText(attachment, None, note="圖片超過 5 MB，未辨識")

    response = await runtime.complete(
        GatewayRequest(
            messages=[
                Message(
                    role="user",
                    content=[
                        ImageBlock(
                            media_type=cast(ImageMediaType, attachment.mime),
                            data=base64.b64encode(data).decode("ascii"),
                        ),
                        TextBlock(text=VISION_PROMPT),
                    ],
                )
            ],
            max_tokens=VISION_MAX_TOKENS,
        ),
        step=step,
    )
    masked = runtime.mask(response.text.strip())
    await runtime.save_attachment_text(attachment.id, masked.text)
    await runtime.log(
        "tool",
        tool="read_attachment_text",
        attachment_id=str(attachment.id),
        recognized=True,
        masked_hits=masked.hits,
        characters=len(masked.text),
    )
    return AttachmentText(attachment, masked.text, recognized=True)
