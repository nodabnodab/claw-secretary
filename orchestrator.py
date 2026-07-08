import json

from openai import OpenAI

VALID_TOOLS = {"HELP", "URL_HEALTH_CHECK", "PDF_CONVERT", "TEXT_SUMMARY", "UNKNOWN"}

SYSTEM_PROMPT = """\
너는 ClawSecretary의 오케스트레이터 에이전트다.
사용자 요청, 첨부 파일, 세션 상태, 최근 대화를 보고 실행할 도구를 select_tool 함수로 선택한다.

도구 설명:
- HELP: 사용 가능한 기능, 도움말, 인사, 처음 사용
- URL_HEALTH_CHECK: URL/링크/사이트 상태 검진, 검증, 헬스체크, 접속 확인
  (채팅에 URL이 있거나, URL 목록 xlsx를 올리고 검증/검진/체크를 요청할 때)
  세션에 last_urls가 있고 "아까", "그거", "다시", "방금" 등 이어서 검진을 요청하면 URL_HEALTH_CHECK
- PDF_CONVERT: docx를 PDF로 변환
- TEXT_SUMMARY: docx/xlsx 문서 내용 요약, 번역, 분석
- UNKNOWN: 위 도구에 해당하지 않거나, 필요한 파일/URL/세션 정보가 없을 때

판단 예시:
- "뭐 할 수 있어?" -> HELP
- "<slack link> 이 url 검진해줘" -> URL_HEALTH_CHECK
- "간단하게 검증해봐" + urls.xlsx -> URL_HEALTH_CHECK
- docx + "pdf로 바꿔줘" -> PDF_CONVERT
- docx + "3줄 요약해줘" -> TEXT_SUMMARY
- 세션 last_urls 있음 + "아까 그거 다시 검진해줘" -> URL_HEALTH_CHECK
- 세션 last_file 있음 + "방금 올린 파일 요약해줘" but 첨부 없음 -> UNKNOWN (파일 재첨부 필요)
- "채널을 보관했습니다" 같은 시스템성 문장 -> UNKNOWN

Slack 링크 형식(<url|label>)도 URL 검진 요청으로 이해한다.
세션 상태와 최근 대화에서 "그 URL", "아까", "다시" 같은 지시대명사는 이전 맥락을 참고한다.
"""

SELECT_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "select_tool",
        "description": "사용자 요청에 맞는 도구를 선택한다.",
        "parameters": {
            "type": "object",
            "properties": {
                "tool": {
                    "type": "string",
                    "enum": sorted(VALID_TOOLS),
                    "description": "실행할 도구 이름",
                },
                "reason": {
                    "type": "string",
                    "description": "선택 이유 (한 줄)",
                },
            },
            "required": ["tool"],
        },
    },
}


def build_user_context(
    user_text: str,
    has_file: bool = False,
    file_name: str | None = None,
    session_context: str = "",
    recent_messages: str = "",
) -> str:
    lines = [
        f"첨부 파일: {'있음' if has_file else '없음'}",
    ]
    if file_name:
        lines.append(f"파일명: {file_name}")
        lines.append(f"확장자: {file_name.rsplit('.', 1)[-1].lower() if '.' in file_name else 'unknown'}")
    if session_context:
        lines.append("")
        lines.append(session_context)
    if recent_messages:
        lines.append("")
        lines.append(recent_messages)
    lines.append("")
    lines.append(f"사용자 요청: {user_text or '(텍스트 없음)'}")
    return "\n".join(lines)


def normalize_tool_name(raw: str) -> str:
    cleaned = (raw or "").strip().upper().replace("`", "")
    if cleaned in VALID_TOOLS:
        return cleaned
    return "UNKNOWN"


def select_tool(
    openai_client: OpenAI,
    user_text: str,
    has_file: bool = False,
    file_name: str | None = None,
    session_context: str = "",
    recent_messages: str = "",
) -> tuple[str, str]:
    """LLM function calling으로 도구 선택. (tool_name, reason) 반환"""
    response = openai_client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": build_user_context(
                    user_text,
                    has_file=has_file,
                    file_name=file_name,
                    session_context=session_context,
                    recent_messages=recent_messages,
                ),
            },
        ],
        tools=[SELECT_TOOL_SCHEMA],
        tool_choice={"type": "function", "function": {"name": "select_tool"}},
        temperature=0,
    )

    message = response.choices[0].message
    if message.tool_calls:
        args = json.loads(message.tool_calls[0].function.arguments)
        tool = normalize_tool_name(args.get("tool", "UNKNOWN"))
        reason = args.get("reason", "")
        return tool, reason

    return normalize_tool_name(message.content or "UNKNOWN"), ""
