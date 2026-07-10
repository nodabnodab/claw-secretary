from orchestration.types import AgentRun, ToolResult


def format_observations(run: AgentRun) -> str:
    """에이전트 루프의 이전 스텝 결과를 플래너용 텍스트로 변환."""
    if not run.steps:
        return "[이전 스텝 없음] 첫 번째 행동을 선택하세요."

    lines = ["[이전 스텝 결과]"]
    for index, step in enumerate(run.steps, start=1):
        status = "성공" if step.ok else "실패"
        lines.append(f"{index}. {step.tool} ({status}): {step.observation[:400]}")
        if step.error:
            lines.append(f"   오류: {step.error[:300]}")

    if run.artifacts:
        artifact_keys = ", ".join(sorted(run.artifacts.keys()))
        lines.append(f"[현재 산출물] {artifact_keys}")

    return "\n".join(lines)
