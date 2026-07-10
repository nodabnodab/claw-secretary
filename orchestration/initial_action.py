import re

HELP_KEYWORDS = ("도움", "뭐 할 수", "help", "기능 알려", "사용법")
URL_CHECK_KEYWORDS = ("검진", "검증", "체크", "health", "헬스", "접속", "확인")
PDF_KEYWORDS = ("pdf", "변환", "convert")
SUMMARY_KEYWORDS = ("요약", "summary", "정리", "분석")

CHAIN_CONNECTORS = ("다음", "하고", "뒤에", "이후", "then")


def _text_has_any(text: str, keywords: tuple[str, ...]) -> bool:
    return any(keyword in text for keyword in keywords)


def _first_keyword_index(text: str, keywords: tuple[str, ...]) -> int | None:
    indices = [text.find(keyword) for keyword in keywords if keyword in text]
    return min(indices) if indices else None


def infer_action_from_request(
    user_text: str,
    *,
    has_file: bool = False,
    file_name: str | None = None,
    url_targets: list | None = None,
) -> str | None:
    """사용자 메시지에서 명확한 첫 도구를 휴리스틱으로 추론."""
    text = (user_text or "").lower()

    if _text_has_any(text, HELP_KEYWORDS):
        return "HELP"

    if url_targets:
        return "URL_HEALTH_CHECK"

    if re.search(r"https?://", text) and _text_has_any(text, URL_CHECK_KEYWORDS):
        return "URL_HEALTH_CHECK"

    if not has_file and not file_name:
        return None

    name = (file_name or "").lower()

    if name.endswith(".xlsx") and _text_has_any(text, URL_CHECK_KEYWORDS):
        return "URL_HEALTH_CHECK"

    wants_pdf = _text_has_any(text, PDF_KEYWORDS)
    wants_summary = _text_has_any(text, SUMMARY_KEYWORDS)

    if wants_pdf and wants_summary:
        pdf_at = _first_keyword_index(text, PDF_KEYWORDS)
        summary_at = _first_keyword_index(text, SUMMARY_KEYWORDS)
        if pdf_at is not None and summary_at is not None:
            if summary_at < pdf_at or _text_has_any(text, CHAIN_CONNECTORS):
                return "TEXT_SUMMARY"
            return "PDF_CONVERT"
        return None

    if wants_pdf and name.endswith(".docx"):
        return "PDF_CONVERT"

    if wants_summary:
        return "TEXT_SUMMARY"

    return None


def resolve_first_step_action(
    llm_action: str,
    user_text: str,
    *,
    has_file: bool = False,
    file_name: str | None = None,
    url_targets: list | None = None,
) -> tuple[str, str]:
    """첫 스텝: 명확한 휴리스틱이 있으면 LLM 선택보다 우선."""
    inferred = infer_action_from_request(
        user_text,
        has_file=has_file,
        file_name=file_name,
        url_targets=url_targets,
    )

    if inferred is None:
        return llm_action, "LLM"

    if llm_action == inferred:
        return llm_action, "LLM+휴리스틱 일치"

    if llm_action in {"FINISH", "UNKNOWN"} or llm_action != inferred:
        return inferred, f"신규 요청 휴리스틱 (LLM {llm_action} → {inferred})"

    return llm_action, "LLM"
