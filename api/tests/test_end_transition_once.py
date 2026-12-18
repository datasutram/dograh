"""The end transition runs once, even when the LLM requests it twice at once."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from api.services.workflow.pipecat_engine import PipecatEngine


@pytest.fixture
def engine(three_node_workflow_no_variable_extraction):
    workflow = three_node_workflow_no_variable_extraction
    engine = PipecatEngine(
        task=SimpleNamespace(queue_frame=AsyncMock()),
        workflow=workflow,
        call_context_vars={},
    )
    engine.active_agent.current_node = workflow.nodes["agent"]

    async def set_node(node_id, **_):
        engine.active_agent.current_node = workflow.nodes[node_id]

    engine.set_node = AsyncMock(side_effect=set_node)
    engine._perform_variable_extraction_if_needed = AsyncMock()
    return engine


async def call(transition):
    result = AsyncMock()
    await transition(SimpleNamespace(arguments={}, result_callback=result))
    return result.await_args


@pytest.mark.asyncio
@pytest.mark.parametrize("parallel", [True, False])
async def test_duplicate_end_transition_is_ignored(engine, parallel):
    transition = await engine._create_transition_func("end_conversation", "end")
    if parallel:
        first, second = await asyncio.gather(call(transition), call(transition))
    else:
        first = await call(transition)
        second = await call(transition)

    assert first.args == ({"status": "done"},)
    assert "properties" in first.kwargs
    # The duplicate reports success without registering a second goodbye.
    assert second.args == ({"status": "done"},)
    assert "properties" not in second.kwargs
    assert engine.set_node.await_count == 1
    assert len(engine.speech_playback.pending) == 1


@pytest.mark.asyncio
async def test_failed_end_transition_can_be_retried(engine):
    engine.set_node.side_effect = RuntimeError("boom")
    transition = await engine._create_transition_func("end_conversation", "end")
    failed = await call(transition)
    assert failed.args[0]["status"] == "error"

    engine.set_node.side_effect = None
    retried = await call(transition)
    assert retried.args == ({"status": "done"},)
    assert "properties" in retried.kwargs
