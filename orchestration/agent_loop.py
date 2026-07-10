from openai import OpenAI

from orchestration.initial_action import resolve_first_step_action
from orchestration.planner import decide_next_action
from orchestration.types import AgentContext, AgentRun
from tools.registry import ToolRegistry

MAX_AGENT_STEPS = 8


def run_agent(
    openai_client: OpenAI,
    context: AgentContext,
    registry: ToolRegistry,
) -> AgentRun:
    """Phase 1 에이전트 루프: 매 스텝 관찰 후 다음 행동 결정."""
    run = AgentRun(goal=context.user_text, context=context)

    if context.input_path and context.file_name:
        run.artifacts["input_path"] = context.input_path
        run.artifacts["file_name"] = context.file_name

    while run.status == "running" and len(run.steps) < MAX_AGENT_STEPS:
        action, reason = decide_next_action(openai_client, run)

        if not run.steps:
            resolved_action, resolve_reason = resolve_first_step_action(
                action,
                run.context.user_text,
                has_file=run.context.has_file,
                file_name=run.context.file_name,
                url_targets=run.context.url_targets,
            )
            if resolved_action != action:
                print(f"↪️ [Agent] 첫 스텝 보정: {action} → {resolved_action} ({resolve_reason})")
                action = resolved_action
                reason = resolve_reason

        step_no = len(run.steps) + 1
        print(f"🔄 [Agent Step {step_no}] {action} ({reason})")

        if action == "FINISH":
            run.status = "done"
            break

        result = registry.execute(action, run)
        run.steps.append(result)
        run.artifacts.update(result.artifacts)

        if action in {"HELP", "UNKNOWN"}:
            run.status = "done"
            break

        if not result.ok:
            print(f"⚠️ [Agent Step {step_no}] 실패 관찰: {result.observation}")

    if run.status == "running":
        if len(run.steps) >= MAX_AGENT_STEPS:
            run.status = "done"
            run.final_message = "⚠️ 단계 제한에 도달해 작업을 마쳤습니다."
        elif run.steps and run.steps[-1].ok:
            run.status = "done"

    return run
