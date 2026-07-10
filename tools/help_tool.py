AVAILABLE_TOOLS = [
    {
        "name": "PDF_CONVERT",
        "description": "docx 파일을 PDF로 변환합니다.",
        "example": "docx 파일을 올리고 `이거 PDF로 바꿔줘`",
    },
    {
        "name": "TEXT_SUMMARY",
        "description": "Word(docx) / Excel(xlsx) 파일 내용을 요약합니다.",
        "example": "docx 또는 xlsx 파일을 올리고 `3줄로 요약해줘`",
    },
    {
        "name": "URL_HEALTH_CHECK",
        "description": "URL 목록 또는 Excel의 URL들을 검진하고 결과 Excel을 반환합니다.",
        "example": "xlsx를 올리고 `여기 url들 검진해줘` 또는 채팅에 URL 나열",
    },
]


def format_help_message() -> str:
    tool_lines = "\n".join(
        f"• *{tool['name']}* — {tool['description']}\n  예: {tool['example']}"
        for tool in AVAILABLE_TOOLS
    )
    return (
        "안녕하세요! 저는 *ClawSecretary* 입니다. 아래 작업을 도와드릴 수 있어요.\n\n"
        f"{tool_lines}\n\n"
        "📎 *사용 방법:* 파일을 올리거나 채팅에 URL을 적고 원하는 작업을 말해 주세요.\n"
        "💬 *맥락 기억:* 같은 대화에서 `아까 그 URL 다시 검진해줘`처럼 이어서 요청할 수 있어요.\n"
        "🔗 *에이전트 루프:* 여러 단계 작업을 순서대로 실행하고 결과를 보고 다음 행동을 결정해요.\n"
        "❓ *도움말:* `뭐 할 수 있어?` 라고 물어보시면 이 목록을 다시 보여드려요."
    )
