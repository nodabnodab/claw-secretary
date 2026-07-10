REFERENTIAL_KEYWORDS = (
    "아까",
    "그거",
    "그 파일",
    "방금",
    "이전",
    "저번",
    "그 문서",
    "위에",
    "올린",
    "그것",
)


def refers_to_previous_context(user_text: str) -> bool:
    text = (user_text or "").lower()
    return any(keyword in text for keyword in REFERENTIAL_KEYWORDS)


def match_file_from_user_text(user_text: str, candidates: list[dict]) -> dict | None:
    text = (user_text or "").strip()
    if not text:
        return None

    lowered = text.lower()
    for file_info in candidates:
        name = file_info.get("name", "")
        if not name:
            continue
        if name.lower() in lowered or lowered in name.lower():
            return file_info
    return None


def format_file_choice_message(candidates: list[dict], *, hint: str) -> str:
    lines = [hint, ""]
    for index, file_info in enumerate(candidates[:5], start=1):
        lines.append(f"{index}. `{file_info.get('name', 'file')}`")
    if len(candidates) > 5:
        lines.append(f"... 외 {len(candidates) - 5}개")
    lines.append("")
    lines.append("원하시는 *파일명*을 답글로 알려주세요.")
    return "\n".join(lines)


def resolve_followup_file(
    candidates: list[dict],
    session: dict,
    user_text: str,
) -> tuple[dict | None, str | None]:
    """후속 텍스트 요청에 사용할 파일 선택. (파일, 확인 질문)"""
    if not candidates:
        return None, None

    if len(candidates) == 1:
        return candidates[0], None

    explicit = match_file_from_user_text(user_text, candidates)
    if explicit:
        return explicit, None

    last_file = session.get("last_file")
    if refers_to_previous_context(user_text) and last_file:
        matches = [item for item in candidates if item.get("name") == last_file]
        if len(matches) == 1:
            return matches[0], None
        return None, format_file_choice_message(
            candidates,
            hint="어떤 파일을 말씀하시는지 확인이 필요해요.",
        )

    newest = candidates[0]
    if last_file and newest.get("name") != last_file:
        last_matches = [item for item in candidates if item.get("name") == last_file]
        if last_matches:
            return None, (
                f"🤔 가장 최근에 올린 파일은 `{newest['name']}`인데, "
                f"이전에 작업한 `{last_file}`을 말씀하시는 건가요?\n\n"
                f"• 최근 파일: `{newest['name']}`\n"
                f"• 이전 파일: `{last_file}`\n\n"
                "원하시는 *파일명*을 답글로 알려주세요."
            )

    return newest, None


def collect_user_files_from_messages(
    messages: list[dict],
    *,
    user_id: str | None = None,
    bot_user_id: str | None = None,
) -> list[dict]:
    """사용자가 올린 첨부 파일을 최신순으로 수집."""
    seen_ids: set[str] = set()
    files: list[dict] = []

    for msg in sorted(messages, key=lambda item: float(item.get("ts", 0)), reverse=True):
        if msg.get("bot_id") or (bot_user_id and msg.get("user") == bot_user_id):
            continue
        if user_id and msg.get("user") != user_id:
            continue
        for file_info in msg.get("files", []):
            file_id = file_info.get("id") or file_info.get("name")
            if not file_id or file_id in seen_ids:
                continue
            if not file_info.get("url_private_download"):
                continue
            seen_ids.add(file_id)
            files.append(file_info)

    return files
