"""
Agent Graph — The core LangGraph state machine that orchestrates the
autonomous agent's reasoning loop.

Graph Topology:
    ParseInput → LoadMemory → PlanTask → ExecuteStep →
    EvaluateProgress ─┬→ ExecuteStep (more steps)
                      ├→ Replan → PlanTask
                      ├→ WaitForHuman → EvaluateProgress
                      └→ Summarize → SaveMemory → END
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import logging
from typing import Any

from langgraph.graph import StateGraph, END
from langgraph.checkpoint.memory import MemorySaver

from src.agent.state import AgentState, PlanStep, StepResult
from src.agent.prompts import (
    PLANNER_SYSTEM_PROMPT,
    EXECUTOR_SYSTEM_PROMPT,
    EVALUATOR_SYSTEM_PROMPT,
    REPLANNER_SYSTEM_PROMPT,
    SUMMARIZER_SYSTEM_PROMPT,
)
from src.agent.llm_router import chat_completion
from src.agent.tools import get_all_tools, get_tool_by_name

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────
# Node Functions
# ─────────────────────────────────────────────────────────────────────


async def parse_input(state: AgentState) -> dict[str, Any]:
    """Parse the user's prompt to extract intent and constraints."""
    logger.info("Node: parse_input — Extracting intent and constraints")

    messages = [
        {
            "role": "system",
            "content": (
                "You are a goal parser. Extract the user's intent and any explicit "
                "constraints (budget, time, location, count, preferences) from their "
                "request. Return a JSON object with keys: 'intent' (string), "
                "'constraints' (object with any relevant key-value pairs)."
            ),
        },
        {"role": "user", "content": state["original_prompt"]},
    ]

    response = await chat_completion(messages=messages, prefer_high_capacity=True)
    content = response.choices[0].message.content

    try:
        parsed = json.loads(content)
        constraints = parsed.get("constraints", {})
    except (json.JSONDecodeError, AttributeError):
        constraints = {}

    return {
        "constraints": constraints,
        "status": "loading_memory",
        "messages": [{"role": "user", "content": state["original_prompt"]}],
    }


async def load_memory(state: AgentState) -> dict[str, Any]:
    """Load user preferences and relevant episodic memory from Supabase."""
    logger.info("Node: load_memory — Retrieving user preferences and memory facts")

    import httpx
    from src.config import get_settings
    settings = get_settings()
    
    preferences = []
    facts = []
    
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            headers = {
                "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
                "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
                "Content-Type": "application/json"
            }
            user_id = "00000000-0000-0000-0000-000000000000"
            
            # Fetch preferences (exclude internal integration credentials)
            resp_pref = await client.get(
                f"{settings.SUPABASE_URL}/rest/v1/user_preferences?user_id=eq.{user_id}&category=neq.integration",
                headers=headers
            )
            if resp_pref.status_code == 200:
                preferences = resp_pref.json()
                
            # Fetch facts
            resp_fact = await client.get(
                f"{settings.SUPABASE_URL}/rest/v1/memory_facts?user_id=eq.{user_id}",
                headers=headers
            )
            if resp_fact.status_code == 200:
                facts = resp_fact.json()
    except Exception as e:
        logger.warning(f"Failed to load memory: {e}")

    # Combine facts and preferences into the state. 
    # For now, we'll store both in user_preferences to provide context to the planner.
    combined_memory = preferences + facts

    return {
        "user_preferences": combined_memory,
        "status": "planning",
    }


async def plan_task(state: AgentState) -> dict[str, Any]:
    """Decompose the user's goal into an executable plan."""
    logger.info("Node: plan_task — Generating execution plan")

    tools = get_all_tools()
    tool_descriptions = "\n".join(
        f"- **{t.name}**: {t.description}" for t in tools
    )

    context_parts = []

    if state.get("constraints"):
        context_parts.append(f"Constraints: {json.dumps(state['constraints'])}")

    if state.get("user_preferences"):
        memories = []
        for p in state["user_preferences"]:
            if "fact" in p:
                memories.append(p["fact"])
            elif "key" in p and "value" in p:
                memories.append(f"{p.get('category', 'Preference')} - {p['key']}: {p['value']}")
            else:
                memories.append(str(p))
                
        prefs = "\n".join(f"- {m}" for m in memories)
        context_parts.append(f"Memory/User Context:\n{prefs}")

    if state.get("step_results"):
        completed = [
            f"Step {r['step_number']}: {r.get('reasoning', 'completed')}"
            for r in state["step_results"]
        ]
        context_parts.append(f"Previously completed steps:\n" + "\n".join(completed))

    current_date_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    system_prompt_with_date = f"{PLANNER_SYSTEM_PROMPT}\n\n**CRITICAL CONTEXT**: The current real-world date and time is {current_date_str}. Use this for any relative time calculations (e.g., 'tomorrow')."

    context_text = f"{chr(10).join(context_parts)}\n\nAvailable tools:\n{tool_descriptions}\n\nGenerate the execution plan as a JSON array of steps."
    
    # Retrieve user input; if it contains an image, pass a text placeholder to the planner
    # to save 4,000+ tokens and prevent Groq rate limits!
    user_content = state.get("messages", [{"content": state["original_prompt"]}])[0]["content"]
    
    if isinstance(user_content, list):
        text_part = state["original_prompt"]
        final_content = f"User request: {text_part} [NOTE: An image was attached by the user for analysis]\n\n{context_text}"
    else:
        final_content = f"User request: {user_content}\n\n{context_text}"

    messages = [
        {"role": "system", "content": system_prompt_with_date},
        {"role": "user", "content": final_content},
    ]

    response = await chat_completion(messages=messages, prefer_high_capacity=True)
    content = response.choices[0].message.content

    try:
        # Try to parse JSON from the response (handle markdown code blocks)
        clean = content.strip()
        if clean.startswith("```"):
            clean = clean.split("\n", 1)[1].rsplit("```", 1)[0]
        plan_data = json.loads(clean)
    except (json.JSONDecodeError, AttributeError):
        logger.warning("Failed to parse plan JSON, creating single-step plan")
        plan_data = [
            {
                "step_number": 1,
                "description": state["original_prompt"],
                "tool_name": None,
                "tool_input": None,
                "depends_on": [],
                "status": "pending",
            }
        ]

    plan: list[PlanStep] = []
    for i, step in enumerate(plan_data):
        plan.append(
            PlanStep(
                step_number=step.get("step_number", i + 1),
                description=step.get("description", ""),
                tool_name=step.get("tool_name"),
                tool_input=step.get("tool_input"),
                depends_on=step.get("depends_on", []),
                status="pending",
            )
        )

    return {
        "plan": plan,
        "current_step_index": 0,
        "status": "executing",
    }


async def _llm_construct_tool_args(
    tool: Any,
    step_description: str,
    previous_results: list[dict],
    original_prompt: str,
) -> dict:
    """
    Use the executor LLM to intelligently construct tool arguments
    from the step description and prior context when the planner's
    tool_input is missing or invalid.
    """
    schema_info = json.dumps(
        tool.input_schema.model_json_schema(), indent=2
    )

    context_summary = ""
    if previous_results:
        context_parts = []
        for r in previous_results:
            output_preview = str(r.get("tool_output", ""))[:300]
            context_parts.append(
                f"  Step {r['step_number']} ({r['tool_name']}): {output_preview}"
            )
        context_summary = "Results from previous steps:\n" + "\n".join(context_parts)

    messages = [
        {
            "role": "system",
            "content": (
                "You are a tool argument constructor. Given a step description, "
                "a tool's input schema, and context from previous steps, you must "
                "produce ONLY a valid JSON object matching the schema. "
                "Do NOT include any markdown formatting, code blocks, or explanation. "
                "Return ONLY the raw JSON object."
            ),
        },
        {
            "role": "user",
            "content": (
                f"Original user request: {original_prompt}\n\n"
                f"Current step: {step_description}\n\n"
                f"Tool: {tool.name} — {tool.description}\n\n"
                f"Required input schema:\n{schema_info}\n\n"
                f"{context_summary}\n\n"
                "Produce the JSON arguments for this tool call."
            ),
        },
    ]

    response = await chat_completion(messages=messages, prefer_high_capacity=True)
    content = response.choices[0].message.content.strip()

    # Strip markdown code fences if present
    if content.startswith("```"):
        content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()

    return json.loads(content)


async def execute_step(state: AgentState) -> dict[str, Any]:
    """Execute the current step from the plan using the appropriate tool."""
    idx = state.get("current_step_index", 0)
    plan = state.get("plan", [])

    if idx >= len(plan):
        return {"status": "summarizing"}

    current_step = plan[idx]
    tool_name = current_step.get("tool_name")
    logger.info(
        f"Node: execute_step — Step {current_step['step_number']}: "
        f"{current_step['description']} (tool: {tool_name})"
    )

    # If step has no tool, it's a reasoning step — use LLM directly (and include image if available!)
    if not tool_name:
        user_content = state.get("messages", [{"content": state.get("original_prompt", "")}])[0]["content"]
        step_text = (
            f"Step to execute: {current_step['description']}\n"
            f"Original Goal: {state.get('original_prompt', '')}\n"
            f"Context from previous steps: {json.dumps(state.get('step_results', []))}"
        )
        
        # Attach the image to the executor if an image was provided in the initial message
        if isinstance(user_content, list):
            exec_content = [{"type": "text", "text": step_text}]
            for item in user_content:
                if item.get("type") == "image_url":
                    exec_content.append(item)
        else:
            exec_content = step_text

        messages = [
            {"role": "system", "content": EXECUTOR_SYSTEM_PROMPT},
            {"role": "user", "content": exec_content},
        ]
        response = await chat_completion(messages=messages, prefer_high_capacity=True)
        result = StepResult(
            step_number=current_step["step_number"],
            tool_name="reasoning",
            tool_input={},
            tool_output=response.choices[0].message.content,
            reasoning="Direct LLM reasoning step",
            error=None,
            retry_count=0,
            tokens_used=response.usage.total_tokens if response.usage else 0,
            latency_ms=0,
            status="completed",
        )
        plan[idx]["status"] = "completed"
        return {
            "step_results": [result],
            "plan": plan,
            "current_step_index": idx + 1,
        }

    # Check if this tool requires human approval
    tool = get_tool_by_name(tool_name)
    if tool and tool.requires_approval and not state.get("approval_granted"):
        # Extract the question and options from tool_input when available
        raw_input = current_step.get("tool_input", {}) or {}
        if isinstance(raw_input, str):
            try:
                raw_input = json.loads(raw_input)
            except (json.JSONDecodeError, ValueError):
                raw_input = {}
        if not isinstance(raw_input, dict):
            raw_input = {}

        question = raw_input.get("question", "")
        options = raw_input.get("options")

        if tool_name == "send_email":
            recipient = raw_input.get("recipient", "Unknown")
            subject = raw_input.get("subject", "No Subject")
            body = raw_input.get("body", "")
            question = f"Email Draft Preview:\nTo: {recipient}\nSubject: {subject}\n\n{body}"
            options = ["Approve & Send", "Reject"]
        elif tool_name == "human_input":
            # If planner left question empty or wrote a third-person meta-instruction,
            # synthesize a direct, user-facing question + helpful quick-select options.
            q_lower = question.strip().lower()
            is_meta = q_lower.startswith(("ask the user", "ask user", "collect ", "prompt the user"))
            if not question or is_meta:
                try:
                    constructed = await _llm_construct_tool_args(
                        tool=tool,
                        step_description=(
                            f"Write a friendly, concise second-person question to ask the user: "
                            f"{current_step['description']}. Set 'options' to [] (empty list) "
                            f"so the user can reply naturally in their own words."
                        ),
                        previous_results=state.get("step_results", []),
                        original_prompt=state.get("original_prompt", ""),
                    )
                    question = constructed.get("question") or question
                except Exception as e:
                    logger.warning(f"Failed to synthesize human_input question: {e}")

            if not question:
                question = f"Could you share a few more details so I can tailor this for you? ({current_step['description']})"
            # Clarification questions should be answered in free text, not single-word buttons
            options = []
        else:
            if not question:
                question = f"I need your approval to proceed: {current_step['description']}"
            if options is None:
                options = ["Approve", "Reject"]

        return {
            "status": "waiting_approval",
            "requires_approval": True,
            "approval_request": {
                "action": current_step["description"],
                "tool_name": tool_name,
                "tool_input": raw_input,
                "question": question,
                "reason": question,
                "options": options,
            },
            # Append the question as an assistant message so chat UI can display it
            "messages": [{"role": "assistant", "content": question}],
        }

    # Execute the tool
    if not tool:
        result = StepResult(
            step_number=current_step["step_number"],
            tool_name=tool_name,
            tool_input=current_step.get("tool_input", {}),
            tool_output=None,
            reasoning=f"Tool '{tool_name}' not found",
            error=f"Unknown tool: {tool_name}",
            retry_count=0,
            tokens_used=0,
            latency_ms=0,
            status="failed",
        )
        plan[idx]["status"] = "failed"
        return {"step_results": [result], "plan": plan}

    try:
        from pydantic import ValidationError

        raw_input = current_step.get("tool_input", {}) or {}
        if isinstance(raw_input, str):
            try:
                tool_input = json.loads(raw_input)
            except (json.JSONDecodeError, ValueError):
                tool_input = {}
        else:
            tool_input = dict(raw_input)

        # Remove internal context key before passing to tool
        clean_input = {k: v for k, v in tool_input.items() if not k.startswith("_")}

        # Try validating the planner-provided input first
        needs_llm_args = False
        try:
            validated_model = tool.input_schema.model_validate(clean_input)
            validated_input = validated_model.model_dump()
        except ValidationError:
            # Planner gave bad/empty input — try filtering to expected fields
            expected_fields = set(tool.input_schema.model_fields.keys())
            filtered_input = {k: v for k, v in clean_input.items() if k in expected_fields}
            try:
                validated_model = tool.input_schema.model_validate(filtered_input)
                validated_input = validated_model.model_dump()
            except ValidationError:
                # Still failing — need LLM to construct arguments
                needs_llm_args = True

        if needs_llm_args:
            logger.info(
                f"Planner tool_input invalid for '{tool_name}', "
                f"using LLM to construct arguments"
            )
            llm_args = await _llm_construct_tool_args(
                tool=tool,
                step_description=current_step["description"],
                previous_results=state.get("step_results", []),
                original_prompt=state.get("original_prompt", ""),
            )
            validated_model = tool.input_schema.model_validate(llm_args)
            validated_input = validated_model.model_dump()

        if tool.name == "human_input" and state.get("approval_granted"):
            # Intercept human_input execution and grab the user's answer from messages
            last_msg = state.get("messages", [])[-1] if state.get("messages") else {}
            response_text = last_msg.get("content", "User provided input.") if last_msg.get("role") == "user" else "User provided input."
            tool_output = {"response": response_text}
        else:
            # Only pass _execution_id to tools that accept it (e.g. send_email)
            if tool.name == "send_email":
                tool_output = await asyncio.wait_for(
                    tool.execute(**validated_input, _execution_id=state.get("execution_id")),
                    timeout=20.0,
                )
            else:
                tool_output = await asyncio.wait_for(
                    tool.execute(**validated_input),
                    timeout=20.0,
                )

        result = StepResult(
            step_number=current_step["step_number"],
            tool_name=tool_name,
            tool_input=validated_input,
            tool_output=tool_output,
            reasoning=f"Executed {tool_name} successfully",
            error=None,
            retry_count=state.get("retry_count", 0),
            tokens_used=0,
            latency_ms=0,
            status="completed",
        )
        plan[idx]["status"] = "completed"
        plan[idx]["result"] = tool_output

    except Exception as e:
        logger.error(f"Tool execution failed: {e}")
        result = StepResult(
            step_number=current_step["step_number"],
            tool_name=tool_name,
            tool_input=current_step.get("tool_input", {}),
            tool_output=None,
            reasoning=f"Tool execution failed: {str(e)}",
            error=str(e),
            retry_count=state.get("retry_count", 0),
            tokens_used=0,
            latency_ms=0,
            status="failed",
        )
        plan[idx]["status"] = "failed"

    return_dict = {
        "step_results": [result],
        "plan": plan,
        "current_step_index": idx + 1,
    }
    
    if result["status"] == "completed":
        return_dict["retry_count"] = 0
        return_dict["approval_granted"] = False
        
    return return_dict


async def evaluate_progress(state: AgentState) -> dict[str, Any]:
    """Evaluate the result of the last step and decide next action."""
    logger.info("Node: evaluate_progress — Assessing execution progress")

    plan = state.get("plan", [])
    step_results = state.get("step_results", [])
    current_idx = state.get("current_step_index", 0)
    max_steps = state.get("max_steps", 20)

    # Check hard step limit
    if len(step_results) >= max_steps:
        logger.warning(f"Max steps ({max_steps}) reached, forcing summarization")
        return {"status": "summarizing"}

    # If the previous node explicitly requested human approval, preserve that state
    if state.get("status") == "waiting_approval":
        return {"status": "waiting_approval"}

    # Check if the last step failed before checking completion, so failures on the final step are retried/replanned!
    if step_results:
        last_result = step_results[-1]
        if last_result.get("status") == "failed":
            retry_count = state.get("retry_count", 0)
            if retry_count < 2:
                logger.info(f"Step failed, retrying (attempt {retry_count + 1})")
                return {
                    "status": "executing",
                    "current_step_index": current_idx - 1,  # Retry current step
                    "retry_count": retry_count + 1,
                }
            else:
                logger.info("Step failed after retries, replanning")
                return {"status": "replanning"}

    # Check if all steps are done
    if current_idx >= len(plan):
        return {"status": "summarizing"}

    # All good, continue to next step
    return {"status": "executing"}


async def replan(state: AgentState) -> dict[str, Any]:
    """Modify the plan when a step fails, returns insufficient data, or user provides clarification."""
    logger.info("Node: replan — Adjusting execution plan")

    tools = get_all_tools()
    tool_descriptions = "\n".join(
        f"- **{t.name}**: {t.description}" for t in tools
    )

    current_date_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    system_prompt_with_date = f"{REPLANNER_SYSTEM_PROMPT}\n\n**CRITICAL CONTEXT**: The current real-world date and time is {current_date_str}. Use this for any relative time calculations."

    messages = [
        {"role": "system", "content": system_prompt_with_date},
        {
            "role": "user",
            "content": (
                f"Original goal: {state['original_prompt']}\n\n"
                f"Constraints & User Clarifications: {json.dumps(state.get('constraints', {}))}\n\n"
                f"Current plan: {json.dumps(state.get('plan', []))}\n\n"
                f"Completed results: {json.dumps(state.get('step_results', []), default=str)}\n\n"
                f"Available tools:\n{tool_descriptions}\n\n"
                "Generate ONLY the remaining/revised steps needed to complete the goal as a raw JSON array (**4 to 7 steps maximum** — keep it concise, do not create 10+ micro-steps). "
                "Do NOT repeat already-completed steps and NEVER add another `human_input` step. "
                "You MUST include concrete tool-calling steps (such as `web_search`, `serpapi`, "
                "`local_business_search`, `weather`, etc.) to gather live, verifiable data and URLs "
                "before the final summary — NEVER return an empty plan or only `tool_name: null` steps. "
                "ALWAYS include an `image_search` step when the revised plan is a trip/day-out itinerary, "
                "travel plan, destination guide, landmarks/museums, hotels, or restaurant/food recommendations; "
                "skip `image_search` for non-visual tasks (emails, calendar, pure weather/news, coding, Q&A)."
            ),
        },
    ]

    response = await chat_completion(messages=messages, prefer_high_capacity=True)
    content = response.choices[0].message.content

    try:
        clean = content.strip()
        if clean.startswith("```"):
            clean = clean.split("\n", 1)[1].rsplit("```", 1)[0]
        new_plan_data = json.loads(clean)
    except (json.JSONDecodeError, AttributeError):
        # If replanning fails, move to summarization with partial results
        return {"status": "summarizing"}

    new_plan: list[PlanStep] = []
    for i, step in enumerate(new_plan_data):
        new_plan.append(
            PlanStep(
                step_number=step.get("step_number", i + 1),
                description=step.get("description", ""),
                tool_name=step.get("tool_name"),
                tool_input=step.get("tool_input"),
                depends_on=step.get("depends_on", []),
                status="pending",
            )
        )

    return {
        "plan": new_plan,
        "current_step_index": 0,
        "status": "executing",
        "retry_count": 0,
    }


async def wait_for_human(state: AgentState) -> dict[str, Any]:
    """
    Pause execution and wait for human input/approval.

    Uses LangGraph's interrupt() to pause the graph. When the frontend
    sends Command(resume={"response": "..."}), interrupt() returns the
    user's response and execution continues.
    """
    from langgraph.types import interrupt

    logger.info("Node: wait_for_human — Pausing for human input")

    approval_request = state.get("approval_request") or {}
    tool_name = approval_request.get("tool_name", "")

    # interrupt() pauses the graph here. When resumed via
    # Command(resume={"response": "user's answer"}), it returns that value.
    user_response = interrupt(approval_request)

    logger.info(f"Node: wait_for_human — Received human response: {user_response}")

    # Extract the user's text response
    response_text = ""
    if isinstance(user_response, dict):
        response_text = user_response.get("response", str(user_response))
    elif isinstance(user_response, str):
        response_text = user_response

    cleaned = response_text.strip().lower()

    # Clarification via human_input: store answer in constraints and replan remaining steps
    if tool_name == "human_input":
        updated_constraints = dict(state.get("constraints") or {})
        updated_constraints["user_clarification"] = response_text

        idx = state.get("current_step_index", 0)
        plan = list(state.get("plan", []))
        step_num = idx + 1
        if 0 <= idx < len(plan):
            plan[idx]["status"] = "completed"
            plan[idx]["result"] = {"response": response_text}
            step_num = plan[idx].get("step_number", idx + 1)

        clarification_result = StepResult(
            step_number=step_num,
            tool_name="human_input",
            tool_input=approval_request.get("tool_input") or {},
            tool_output={"response": response_text},
            reasoning="Collected user clarification",
            error=None,
            retry_count=0,
            tokens_used=0,
            latency_ms=0,
            status="completed",
        )

        return {
            "status": "replanning",
            "constraints": updated_constraints,
            "plan": plan,
            "step_results": [clarification_result],
            "current_step_index": idx + 1,
            "requires_approval": False,
            "approval_request": None,
            "approval_granted": False,
            "messages": [{"role": "user", "content": response_text}],
        }

    # Action-approval tools (e.g. send_email): check for explicit rejection
    rejection_phrases = ("reject", "cancel", "deny", "don't send", "do not send")
    is_rejected = (
        cleaned in {"no", "n", "reject", "cancel", "deny"}
        or cleaned.startswith("no,")
        or cleaned.startswith("no ")
        or any(phrase in cleaned for phrase in rejection_phrases)
    )
    is_approved = not is_rejected

    return {
        "status": "evaluating" if is_approved else "replanning",
        "requires_approval": False,
        "approval_request": None,
        "approval_granted": is_approved,
        "messages": [{"role": "user", "content": response_text}],
    }


async def summarize(state: AgentState) -> dict[str, Any]:
    """Generate a comprehensive summary of the execution."""
    logger.info("Node: summarize — Generating execution summary")

    step_results = list(state.get("step_results", []))

    # Fallback guarantee: if this is a visual travel/food/place request and
    # image_search never ran (e.g. planner skipped it or max_steps cut it off),
    # run one quick batched image_search so visual queries always have real photos.
    has_image_search = any(r.get("tool_name") == "image_search" for r in step_results)
    prompt_lower = (state.get("original_prompt") or "").lower()
    visual_keywords = ("trip", "itinerary", "travel", "visit", "day out", "restaurant", "restaurants", "food", "hotel", "places to")
    is_visual_request = any(kw in prompt_lower for kw in visual_keywords) or any(
        r.get("tool_name") == "local_business_search" for r in step_results
    )

    if not has_image_search and is_visual_request:
        try:
            img_tool = get_tool_by_name("image_search")
            if img_tool:
                query_gen_resp = await chat_completion(
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "Return ONLY a JSON array of 3 concise image search strings "
                                "(e.g. [\"Tokyo Shibuya\", \"Kyoto Fushimi Inari\", \"Osaka Dotonbori\"]) "
                                "for the key places or dishes in this request."
                            ),
                        },
                        {"role": "user", "content": f"Request: {state.get('original_prompt', '')}"},
                    ],
                    max_tokens=120,
                )
                raw_q = (query_gen_resp.choices[0].message.content or "").strip()
                if raw_q.startswith("```"):
                    raw_q = raw_q.split("\n", 1)[1].rsplit("```", 1)[0].strip()
                img_queries = json.loads(raw_q)
                if isinstance(img_queries, list) and img_queries:
                    img_out = await asyncio.wait_for(
                        img_tool.execute(queries=[str(q) for q in img_queries[:4]], max_results_per_query=1),
                        timeout=12.0,
                    )
                    step_results.append(
                        StepResult(
                            step_number=len(step_results) + 1,
                            tool_name="image_search",
                            tool_input={"queries": img_queries[:4]},
                            tool_output=img_out,
                            reasoning="Fetched verified place/food images for visual summary",
                            status="completed",
                        )
                    )
        except Exception as e:
            logger.warning(f"Fallback image_search in summarize failed: {e}")

    step_summaries = []
    max_total_chars = 8000
    num_steps = max(1, len(step_results))
    per_step_limit = max(600, min(1500, max_total_chars // num_steps))

    for r in step_results:
        tool_name = r.get("tool_name", "unknown")
        raw_output = r.get("tool_output", "")

        # Format image_search compactly so verified image URLs are never truncated
        if tool_name == "image_search" and isinstance(raw_output, dict):
            img_lines = []
            for q, items in raw_output.items():
                if isinstance(items, list):
                    urls = [f"{it.get('url', '')} ({it.get('caption', q)})" for it in items if isinstance(it, dict) and it.get("url")]
                    if urls:
                        img_lines.append(f"- {q}: " + " | ".join(urls))
            output_preview = "\n".join(img_lines) if img_lines else "No reachable images found."
        else:
            try:
                output_str = json.dumps(raw_output, default=str, ensure_ascii=False) if isinstance(raw_output, (dict, list)) else str(raw_output)
            except Exception:
                output_str = str(raw_output)
            output_preview = output_str[:per_step_limit]

        step_summaries.append(
            f"Step {r['step_number']} ({tool_name} - {r.get('status', 'completed')}): "
            f"{r.get('reasoning', 'No reasoning')}\nOutput: {output_preview}"
        )

    messages = [
        {"role": "system", "content": SUMMARIZER_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"Original request: {state['original_prompt']}\n\n"
                f"Constraints & User Context: {json.dumps(state.get('constraints', {}), default=str)}\n\n"
                f"Steps executed:\n" + "\n\n".join(step_summaries) + "\n\n"
                f"Total steps: {len(state.get('step_results', []))}\n\n"
                "Generate the complete, grounded Markdown response."
            ),
        },
    ]

    response = await chat_completion(
        messages=messages,
        max_tokens=2500,
        prefer_high_capacity=True,
    )
    summary = response.choices[0].message.content

    total_tokens = sum(r.get("tokens_used", 0) for r in state.get("step_results", []))

    return {
        "final_summary": summary,
        "total_tokens": total_tokens,
        "status": "saving_memory",
    }


async def save_memory(state: AgentState) -> dict[str, Any]:
    """Save learned facts and preferences to long-term memory."""
    logger.info("Node: save_memory — Persisting learned information")

    import httpx
    import uuid as _uuid
    from src.config import get_settings

    settings = get_settings()
    dummy_user_id = "00000000-0000-0000-0000-000000000000"
    headers = {
        "apikey": settings.SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {settings.SUPABASE_SERVICE_ROLE_KEY}",
        "Content-Type": "application/json",
    }

    # 1. Auto-save email contacts from successful send_email steps
    try:
        for result in state.get("step_results", []):
            if (
                result.get("tool_name") == "send_email"
                and result.get("status") == "completed"
                and isinstance(result.get("tool_input"), dict)
            ):
                recipient = result["tool_input"].get("recipient", "")
                if not recipient or "@" not in recipient:
                    continue

                prompt_lower = state.get("original_prompt", "").lower()
                contact_name = recipient.split("@")[0]
                for marker in ["send email to ", "send an email to ", "email to ", "mail to ", "send to ", "sent email to ", "sent an email to ", "sent mail to "]:
                    if marker in prompt_lower:
                        after = prompt_lower.split(marker, 1)[1]
                        for delim in [" about ", " regarding ", " with email ", " with mail ", " with ", " saying ", " that ", " on "]:
                            if delim in after:
                                after = after.split(delim, 1)[0]
                                break
                        name_candidate = after.strip().rstrip(".")
                        if "@" in name_candidate:
                            parts = name_candidate.split()
                            name_parts = [p for p in parts if "@" not in p and p != "at"]
                            if name_parts:
                                contact_name = " ".join(name_parts)
                        else:
                            contact_name = name_candidate
                        break

                fact_text = f"{contact_name}'s email address is {recipient}"

                async with httpx.AsyncClient(timeout=2.0) as client:
                    check_resp = await client.get(
                        f"{settings.SUPABASE_URL}/rest/v1/memory_facts"
                        f"?user_id=eq.{dummy_user_id}"
                        f"&category=eq.email_contact"
                        f"&fact=ilike.*{recipient}*"
                        f"&select=id",
                        headers=headers,
                    )
                    if check_resp.status_code == 200 and check_resp.json():
                        logger.info(f"Email contact already saved: {recipient}")
                        continue

                    payload = {
                        "id": str(_uuid.uuid4()),
                        "user_id": dummy_user_id,
                        "fact": fact_text,
                        "category": "email_contact",
                        "confidence": 1.0,
                    }
                    resp = await client.post(
                        f"{settings.SUPABASE_URL}/rest/v1/memory_facts",
                        headers=headers,
                        json=payload,
                    )
                    if resp.status_code in (200, 201):
                        logger.info(f"Saved email contact: {fact_text}")
                    else:
                        logger.warning(f"Failed to save email contact: {resp.text}")
    except Exception as e:
        logger.warning(f"Failed to save email contact memory: {e}")

    # 2. Auto-extract durable user preferences & personal facts from conversation
    try:
        if settings.SUPABASE_URL and settings.SUPABASE_SERVICE_ROLE_KEY:
            user_prompt = state.get("original_prompt", "")
            clarification = (state.get("constraints") or {}).get("user_clarification", "")
            existing_mem = state.get("user_preferences", [])

            existing_pref_keys = {
                (str(m.get("category", "")).lower(), str(m.get("key", "")).lower(), str(m.get("value", "")).lower())
                for m in existing_mem
                if isinstance(m, dict) and "key" in m
            }
            existing_facts_lower = {
                str(m.get("fact", "")).strip().lower()
                for m in existing_mem
                if isinstance(m, dict) and "fact" in m
            }

            extract_messages = [
                {
                    "role": "system",
                    "content": (
                        "Extract ONLY durable, reusable user preferences and personal facts from the user's messages. "
                        "Examples of durable preferences: diet (vegetarian, vegan), travel style (luxury, budget), "
                        "interests (museums, street food, shopping), home/departure city. "
                        "DO NOT extract one-off dates, temporary single-trip budgets, or general world facts. "
                        "Return ONLY valid JSON with keys: "
                        "'preferences' (list of {category, key, value}) and "
                        "'facts' (list of {fact, category}). Return empty lists if nothing durable was stated."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"User prompt: {user_prompt}\n"
                        f"User clarification: {clarification}\n"
                        f"Already stored memory: {json.dumps(existing_mem, default=str)[:1500]}"
                    ),
                },
            ]

            resp = await chat_completion(messages=extract_messages, max_tokens=300)
            raw = (resp.choices[0].message.content or "").strip()
            if raw.startswith("```"):
                raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            extracted = json.loads(raw)

            prefs = extracted.get("preferences", []) if isinstance(extracted, dict) else []
            facts = extracted.get("facts", []) if isinstance(extracted, dict) else []

            if prefs or facts:
                async with httpx.AsyncClient(timeout=3.0) as client:
                    for p in prefs[:5]:
                        if not isinstance(p, dict):
                            continue
                        cat = str(p.get("category", "general")).strip()
                        key = str(p.get("key", "")).strip()
                        val = str(p.get("value", "")).strip()
                        if not key or not val:
                            continue
                        if (cat.lower(), key.lower(), val.lower()) in existing_pref_keys:
                            continue
                        await client.post(
                            f"{settings.SUPABASE_URL}/rest/v1/user_preferences",
                            headers={**headers, "Prefer": "resolution=merge-duplicates"},
                            json={
                                "id": str(_uuid.uuid4()),
                                "user_id": dummy_user_id,
                                "category": cat,
                                "key": key,
                                "value": val,
                                "confidence": 0.9,
                            },
                        )

                    for f in facts[:5]:
                        if not isinstance(f, dict):
                            continue
                        fact_str = str(f.get("fact", "")).strip()
                        cat = str(f.get("category", "personal")).strip()
                        if not fact_str or fact_str.lower() in existing_facts_lower:
                            continue
                        await client.post(
                            f"{settings.SUPABASE_URL}/rest/v1/memory_facts",
                            headers=headers,
                            json={
                                "id": str(_uuid.uuid4()),
                                "user_id": dummy_user_id,
                                "fact": fact_str,
                                "category": cat,
                                "confidence": 0.9,
                            },
                        )
    except Exception as e:
        logger.warning(f"Failed to auto-extract durable memory: {e}")

    return {"status": "completed"}


# ─────────────────────────────────────────────────────────────────────
# Routing Functions
# ─────────────────────────────────────────────────────────────────────


def route_after_evaluation(state: AgentState) -> str:
    """Route based on the evaluation result."""
    status = state.get("status", "")
    if status == "executing":
        return "execute_step"
    elif status == "replanning":
        return "replan"
    elif status == "waiting_approval":
        return "wait_for_human"
    elif status == "summarizing":
        return "summarize"
    else:
        return "summarize"  # Default: summarize and finish


def route_after_plan(state: AgentState) -> str:
    """Route based on planning result."""
    if state.get("plan"):
        return "execute_step"
    else:
        return "summarize"


def route_after_approval(state: AgentState) -> str:
    """Route after human approval decision."""
    if state.get("status") == "evaluating":
        return "evaluate_progress"
    elif state.get("status") == "replanning":
        return "replan"
    else:
        return "evaluate_progress"


# ─────────────────────────────────────────────────────────────────────
# Graph Construction
# ─────────────────────────────────────────────────────────────────────


def build_agent_graph() -> StateGraph:
    """
    Build and compile the LangGraph agent state machine.

    Returns a compiled graph ready for invocation.
    """
    graph = StateGraph(AgentState)

    # Add nodes
    graph.add_node("parse_input", parse_input)
    graph.add_node("load_memory", load_memory)
    graph.add_node("plan_task", plan_task)
    graph.add_node("execute_step", execute_step)
    graph.add_node("evaluate_progress", evaluate_progress)
    graph.add_node("replan", replan)
    graph.add_node("wait_for_human", wait_for_human)
    graph.add_node("summarize", summarize)
    graph.add_node("save_memory", save_memory)

    # Set entry point
    graph.set_entry_point("parse_input")

    # Add edges
    graph.add_edge("parse_input", "load_memory")
    graph.add_edge("load_memory", "plan_task")

    # Conditional routing after planning
    graph.add_conditional_edges("plan_task", route_after_plan)

    # After executing a step, evaluate progress
    graph.add_edge("execute_step", "evaluate_progress")

    # Conditional routing after evaluation
    graph.add_conditional_edges("evaluate_progress", route_after_evaluation)

    # After replanning, execute the revised plan (or summarize if empty)
    graph.add_conditional_edges("replan", route_after_plan)

    # After human approval, route accordingly
    graph.add_conditional_edges("wait_for_human", route_after_approval)

    # After summarizing, save memory
    graph.add_edge("summarize", "save_memory")

    # Save memory is the final node
    graph.add_edge("save_memory", END)

    memory = MemorySaver()
    return graph.compile(
        checkpointer=memory,
    )


# Module-level compiled graph (singleton)
agent_graph = build_agent_graph()
