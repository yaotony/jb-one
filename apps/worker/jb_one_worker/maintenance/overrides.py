"""測試用：換掉 Maintenance Agent 用的外部系統（Loki、Prometheus、部署紀錄）與白名單動作的依賴。

```python
with override_maintenance(clients=fake_ops_clients(loki=FakeLoki([...])), enqueue=lambda _id: None):
    ...
```
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from app.core.ops_config import OpsConfig
from app.services.ops_clients import OpsClients


@dataclass
class _Overrides:
    clients: OpsClients | None = None
    config: OpsConfig | None = None
    enqueue_agent_task: Callable[[uuid.UUID], None] | None = None


current = _Overrides()


@contextmanager
def override_maintenance(
    *,
    clients: OpsClients | None = None,
    config: OpsConfig | None = None,
    enqueue: Callable[[uuid.UUID], None] | None = None,
) -> Iterator[None]:
    previous = _Overrides(current.clients, current.config, current.enqueue_agent_task)
    current.clients, current.config, current.enqueue_agent_task = clients, config, enqueue
    try:
        yield
    finally:
        current.clients = previous.clients
        current.config = previous.config
        current.enqueue_agent_task = previous.enqueue_agent_task
