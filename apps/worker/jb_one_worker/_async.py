"""在同步的 Celery 任務裡執行 coroutine。

正常 worker 程序沒有 event loop，直接 `asyncio.run`；測試的 eager 模式是在 api 的 event loop 裡
同步呼叫，這時改在新執行緒開自己的 loop（資料庫連線、Redis client 都在那個 loop 裡建立與關閉）。
新執行緒沿用呼叫端的 contextvars（日誌的 request_id、task_id 等，#45）。
"""

from __future__ import annotations

import asyncio
import contextvars
import threading
from collections.abc import Coroutine
from typing import Any


def run_sync[T](coroutine: Coroutine[Any, Any, T]) -> T:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)

    result: list[T] = []
    errors: list[BaseException] = []
    context = contextvars.copy_context()

    def target() -> None:
        try:
            result.append(context.run(asyncio.run, coroutine))
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=target, name="jb-one-agent-task")
    thread.start()
    thread.join()
    if errors:
        raise errors[0]
    return result[0]
