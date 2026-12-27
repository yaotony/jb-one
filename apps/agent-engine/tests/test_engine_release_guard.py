"""AI 不能發布（P5-e2 #77；ADR-0008、規格 12.2 第 9 條）：Agent 的工具清單沒有任何發布、核准或
正式環境回復的工具；唯一碰到部署的是 A12 的唯讀查詢。"""

from __future__ import annotations

from jb_one_agents.agents import AGENT_DEFINITIONS
from jb_one_agents.tools import AGENT_TOOLS, TOOLS

FORBIDDEN_WORDS = ("publish", "approve", "rollback", "production", "release_request", "deploy")


def _tool_names() -> set[str]:
    names = set(TOOLS)
    for tools in AGENT_TOOLS.values():
        names.update(tools)
    for definition in AGENT_DEFINITIONS.values():
        names.update(definition.tools)
        names.update(definition.model_tools)
    return names


def test_no_agent_tool_can_publish_approve_or_roll_back() -> None:
    for name in _tool_names():
        lowered = name.lower()
        if name == "query_deployments":
            continue
        assert not any(word in lowered for word in FORBIDDEN_WORDS), name
    for spec in TOOLS.values():
        assert spec.category not in ("release", "releases", "production"), spec.name


def test_the_only_deployment_tool_is_read_only() -> None:
    deployment_tools = [spec for spec in TOOLS.values() if spec.category == "deployments"]
    assert [spec.name for spec in deployment_tools] == ["query_deployments"]
    assert all(spec.read_only for spec in deployment_tools)
