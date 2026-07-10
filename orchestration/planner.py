import json

from openai import OpenAI

from orchestration.observations import format_observations
from orchestration.types import AgentRun

VALID_ACTIONS = {"HELP", "URL_HEALTH_CHECK", "PDF_CONVERT", "TEXT_SUMMARY", "FINISH", "UNKNOWN"}

PLANNER_SYSTEM_PROMPT = """\
너는 ClawSecretary의 에이전트 플래너다.
사용자 목표, 세션 상태, 최근 대화, 이전 스텝 결과를 보고 **다음 한 가지 행동**만 decide_next_action으로 선택한다.

행동(action):
- HELP: 사용 가능한 기능 안내 (단독 1회 후 FINISH)
- URL_HEALTH_CHECK: URL/링크 검진 (채팅 URL 또는 xlsx 파일)
- PDF_CONVERT: docx → PDF 변환
- TEXT_SUMMARY: docx/xlsx 요약·분석
- FINISH: 사용자 요청이 모두 완료되었거나 더 할 일이 없음
- UNKNOWN: 요청을 이해하지 못함 (단독 1회 후 FINISH)

에이전트 루프 규칙:
- 매 스텝 **하나의 action**만 선택한다. (도구 배열을 한꺼번에 고르지 않는다)
- **이전 스텝이 없으면 FINISH를 절대 선택하지 않는다.**
- 사용자가 "pdf", "변환"만 요청했으면 TEXT_SUMMARY를 선택하지 않는다. 요약/정리/분석 키워드가 있을 때만 TEXT_SUMMARY.
- "pdf로 변환"만 요청 → PDF_CONVERT 한 번 후 FINISH.
- 이전 스텝 결과를 반드시 참고한다 (이번 에이전트 런 안에서만 완료로 간주).
- TEXT_SUMMARY 성공 후 사용자가 요약본 PDF를 원하면 다음 스텝에서 PDF_CONVERT를 선택한다.
- PDF_CONVERT 후 원본 기준 요약이 필요하면 TEXT_SUMMARY를 선택한다 (요약은 원본 문서 기준).
- **이번 런에서** 도구가 성공했고 사용자 목표가 충족되면 FINISH를 선택한다.
- 이전 스텝이 실패했으면: 대안이 있으면 다른 action, 없으면 FINISH (관찰에 실패 이유 포함).
- xlsx는 PDF_CONVERT 불가. xlsx + PDF 요청이면 TEXT_SUMMARY만 하거나 FINISH.

판단 예시:
- 첫 스텝 + docx + "pdf로 바꿔줘" -> PDF_CONVERT
- 첫 스텝 + docx + "요약해줘" -> TEXT_SUMMARY
- TEXT_SUMMARY 성공 + 사용자가 "요약한다음 pdf" 요청 -> PDF_CONVERT
- PDF_CONVERT 성공 + "pdf로 바꾼다음 요약" -> TEXT_SUMMARY
- URL 검진 완료 -> FINISH
- "뭐 할 수 있어?" -> HELP
"""

DECIDE_NEXT_ACTION_SCHEMA = {
    "type": "function",
    "function": {
        "name": "decide_next_action",
        "description": "다음에 실행할 단일 행동을 선택한다.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": sorted(VALID_ACTIONS),
                },
                "reason": {
                    "type": "string",
                    "description": "선택 이유 (한 줄)",
                },
            },
            "required": ["action", "reason"],
        },
    },
}


def build_planner_context(run: AgentRun) -> str:
    ctx = run.context
    lines = [
        f"사용자 목표: {ctx.user_text or '(텍스트 없음)'}",
        f"첨부 파일: {'있음' if ctx.has_file else '없음'}",
        f"이번 에이전트 런 스텝 수: {len(run.steps)}",
    ]
    if not run.steps:
        lines.append("⚠️ 이번 런 첫 스텝: FINISH 금지. 사용자 목표에 맞는 도구를 선택하세요.")
    if ctx.file_name:
        lines.append(f"파일명: {ctx.file_name}")
    if ctx.url_targets:
        lines.append(f"URL 대상: {len(ctx.url_targets)}개")
    if ctx.session_context:
        lines.append("")
        lines.append(ctx.session_context)
    if ctx.recent_messages:
        lines.append("")
        lines.append(ctx.recent_messages)
    lines.append("")
    lines.append(format_observations(run))
    return "\n".join(lines)


def normalize_action(raw: str) -> str:
    cleaned = (raw or "").strip().upper().replace("`", "")
    if cleaned in VALID_ACTIONS:
        return cleaned
    return "UNKNOWN"


def decide_next_action(openai_client: OpenAI, run: AgentRun) -> tuple[str, str]:
    """다음 단일 행동 선택. (action, reason)"""
    response = openai_client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
            {"role": "user", "content": build_planner_context(run)},
        ],
        tools=[DECIDE_NEXT_ACTION_SCHEMA],
        tool_choice={"type": "function", "function": {"name": "decide_next_action"}},
        temperature=0,
    )

    message = response.choices[0].message
    if message.tool_calls:
        args = json.loads(message.tool_calls[0].function.arguments)
        return normalize_action(args.get("action")), args.get("reason", "")

    return normalize_action(message.content or "UNKNOWN"), ""
