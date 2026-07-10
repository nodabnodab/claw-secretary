from tools.document_summary import is_supported_summary_file

FILE_TOOL_NAMES = {"PDF_CONVERT", "TEXT_SUMMARY"}


def validate_file_tool_chain(tools: list[str], file_name: str) -> str | None:
    """도구 체인 유효성 검사. 문제 있으면 에러 메시지 반환."""
    if tools == ["UNKNOWN"] or not tools:
        return None

    if "HELP" in tools:
        return None

    if len(tools) > 1 and "URL_HEALTH_CHECK" in tools:
        return "❌ URL 검진은 다른 작업과 함께 체인 실행할 수 없습니다."

    if "PDF_CONVERT" in tools and not file_name.endswith(".docx"):
        return "❌ PDF 변환은 docx 파일만 지원합니다."

    if "TEXT_SUMMARY" in tools and not is_supported_summary_file(file_name):
        return "❌ 요약은 *docx*(Word) 또는 *xlsx*(Excel) 파일만 지원합니다."

    if "URL_HEALTH_CHECK" in tools and not file_name.lower().endswith(".xlsx"):
        return "❌ URL 검진용 Excel은 *xlsx* 파일이 필요합니다."

    return None


def validate_single_tool(tool: str, file_name: str | None) -> str | None:
    if tool not in FILE_TOOL_NAMES:
        return None
    if not file_name:
        return "❌ 파일 정보가 없습니다."
    return validate_file_tool_chain([tool], file_name)
