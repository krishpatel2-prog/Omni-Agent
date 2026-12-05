import pytest
from src.agent.graph import execute_step, parse_input, plan_task, evaluate_progress
from unittest.mock import patch, AsyncMock, MagicMock

@pytest.mark.asyncio
async def test_execute_step_resilient_to_extra_kwargs():
    # Verify our Pydantic schema validation ignores unexpected hallucinated kwargs from LLM
    state = {
        "current_step_index": 0,
        "step_results": [],
        "retry_count": 0,
        "plan": [
            {
                "step_number": 1,
                "description": "Get map location for Paris",
                "tool_name": "maps_geocode",
                # LLM hallucinates an extra 'country' parameter not in GeocodeInput schema
                "tool_input": {"address": "Paris", "country": "France", "extra_hallucination": True},
                "depends_on": [],
                "status": "pending"
            }
        ]
    }

    mock_response = MagicMock()
    mock_response.json.return_value = [{"lat": "48.8566", "lon": "2.3522", "display_name": "Paris, France"}]
    import httpx
    with patch.object(httpx.AsyncClient, "get", new_callable=AsyncMock, return_value=mock_response):
        result_state = await execute_step(state)
        assert len(result_state["step_results"]) == 1
        step_res = result_state["step_results"][0]
        # Should complete successfully without TypeError
        assert step_res["status"] == "completed"
        assert step_res["tool_name"] == "maps_geocode"
        # Verify extra kwargs were cleanly filtered out in tool_input
        assert "extra_hallucination" not in step_res["tool_input"]
        assert step_res["tool_input"]["address"] == "Paris"

@pytest.mark.asyncio
async def test_evaluate_progress_retry_logic():
    state = {
        "plan": [{"step_number": 1}],
        "step_results": [{"step_number": 1, "status": "failed", "error": "API timed out"}],
        "current_step_index": 1,
        "retry_count": 0,
        "max_steps": 20
    }
    next_state = await evaluate_progress(state)
    assert next_state["status"] == "executing"
    assert next_state["current_step_index"] == 0
    assert next_state["retry_count"] == 1


@pytest.mark.asyncio
async def test_wait_for_human_clarification_triggers_replan():
    from src.agent.graph import wait_for_human

    state = {
        "current_step_index": 0,
        "plan": [{"step_number": 1, "description": "Ask user preferences", "tool_name": "human_input", "status": "pending"}],
        "constraints": {},
        "approval_request": {"tool_name": "human_input", "tool_input": {"question": "How many days?"}},
    }

    with patch("langgraph.types.interrupt", return_value={"response": "7 days, mid-range, no beaches"}):
        result = await wait_for_human(state)

    assert result["status"] == "replanning"
    assert result["constraints"]["user_clarification"] == "7 days, mid-range, no beaches"
    assert result["current_step_index"] == 1
    assert result["plan"][0]["status"] == "completed"


@pytest.mark.asyncio
async def test_summarize_preserves_full_tool_output():
    from src.agent.graph import summarize

    long_url = "https://example.com/" + ("a" * 300)
    state = {
        "original_prompt": "Plan a trip",
        "constraints": {"user_clarification": "7 days"},
        "step_results": [
            {
                "step_number": 1,
                "tool_name": "web_search",
                "status": "completed",
                "reasoning": "Searched Japan guides",
                "tool_output": [{"title": "Guide", "url": long_url}],
            }
        ],
    }

    mock_resp = MagicMock()
    mock_resp.choices = [MagicMock(message=MagicMock(content="### Japan Plan"))]

    with patch("src.agent.graph.chat_completion", new_callable=AsyncMock, return_value=mock_resp) as mock_chat:
        result = await summarize(state)

    assert result["final_summary"] == "### Japan Plan"
    sent_user_msg = mock_chat.call_args.kwargs["messages"][1]["content"]
    assert long_url in sent_user_msg
    assert mock_chat.call_args.kwargs["max_tokens"] == 2500
    assert mock_chat.call_args.kwargs["prefer_high_capacity"] is True


@pytest.mark.asyncio
async def test_save_memory_extracts_durable_preferences_and_facts():
    from src.agent.graph import save_memory

    state = {
        "original_prompt": "Plan a Mumbai day out with vegetarian food",
        "constraints": {"user_clarification": "Prefer indoor museums"},
        "user_preferences": [],
        "step_results": [],
    }

    extracted_json = (
        '{"preferences": [{"category": "diet", "key": "dietary_preference", "value": "vegetarian"}], '
        '"facts": [{"fact": "User enjoys indoor museums", "category": "interests"}]}'
    )
    mock_llm_resp = MagicMock()
    mock_llm_resp.choices = [MagicMock(message=MagicMock(content=extracted_json))]
    mock_settings = MagicMock(SUPABASE_URL="https://example.supabase.co", SUPABASE_SERVICE_ROLE_KEY="test-key")
    mock_post_resp = MagicMock(status_code=201)

    with patch("src.config.get_settings", return_value=mock_settings):
        with patch("src.agent.graph.chat_completion", new_callable=AsyncMock, return_value=mock_llm_resp):
            with patch("httpx.AsyncClient.post", new_callable=AsyncMock, return_value=mock_post_resp) as mock_post:
                result = await save_memory(state)

    assert result["status"] == "completed"
    assert mock_post.call_count == 2
