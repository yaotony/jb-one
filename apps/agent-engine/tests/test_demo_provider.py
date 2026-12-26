"""DemoProvider（worker `AI_PROVIDER=demo`，P5-g #71）：不連模型也能跑完 Requirement Agent。"""

from __future__ import annotations

from jb_one_agents.agents import ConversationMessage
from jb_one_agents.agents.architect.contract import SUBMIT_CONTRACT_TOOL_NAME
from jb_one_agents.agents.requirement import run_requirement_agent
from jb_one_agents.testing import DemoProvider, InMemoryAgentRuntime
from jb_one_llm import GatewayRequest, Message, ToolDefinition
from jb_one_llm.testing import make_test_gateway


async def test_demo_provider_completes_requirement_agent_every_time() -> None:
    demo = DemoProvider()
    gateway = make_test_gateway(providers=[demo])
    for request in ("幫我建一套設備管理系統", "建立教育訓練管理系統"):
        runtime = InMemoryAgentRuntime(gateway, messages=[ConversationMessage("user", request)])
        await run_requirement_agent(runtime)
        assert len(runtime.documents) == 6  # 五份 Markdown 文件＋結構化 JSON
    assert demo.calls >= 2


async def test_demo_provider_replies_text_when_no_submit_tool() -> None:
    demo = DemoProvider()
    request = GatewayRequest(
        model="demo", messages=[Message(role="user", content="hi")], max_tokens=10
    )
    response = await demo.complete(request, timeout=1.0)
    assert response.content[0].type == "text"
    assert "demo" in response.content[0].text


async def test_demo_provider_submits_contract_without_services() -> None:
    demo = DemoProvider()
    tool = ToolDefinition(name=SUBMIT_CONTRACT_TOOL_NAME, description="", input_schema={})
    request = GatewayRequest(
        model="demo", messages=[Message(role="user", content="hi")], max_tokens=10, tools=[tool]
    )
    response = await demo.complete(request, timeout=1.0)
    block = response.content[0]
    assert block.type == "tool_use"
    assert block.name == SUBMIT_CONTRACT_TOOL_NAME
    assert block.input["services"] == []
