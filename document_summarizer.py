from pathlib import Path

from docx import Document
from openpyxl import load_workbook

SUPPORTED_EXTENSIONS = {".docx", ".xlsx"}
MAX_EXTRACT_CHARS = 12000
MAX_EXCEL_ROWS = 200
MAX_EXCEL_COLS = 30


def is_supported_summary_file(file_name: str) -> bool:
    return Path(file_name).suffix.lower() in SUPPORTED_EXTENSIONS


def extract_text_from_docx(file_path: str) -> str:
    document = Document(file_path)
    parts = []

    for paragraph in document.paragraphs:
        text = paragraph.text.strip()
        if text:
            parts.append(text)

    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                parts.append(" | ".join(cells))

    return "\n".join(parts)


def extract_text_from_xlsx(file_path: str) -> str:
    workbook = load_workbook(file_path, read_only=True, data_only=True)
    parts = []

    for sheet_name in workbook.sheetnames:
        sheet = workbook[sheet_name]
        parts.append(f"[시트: {sheet_name}]")

        for row_idx, row in enumerate(sheet.iter_rows(values_only=True), start=1):
            if row_idx > MAX_EXCEL_ROWS:
                parts.append("... (행 수 제한으로 일부 생략)")
                break

            values = []
            for col_idx, value in enumerate(row, start=1):
                if col_idx > MAX_EXCEL_COLS:
                    break
                if value is None:
                    continue
                values.append(str(value).strip())

            if values:
                parts.append(" | ".join(values))

    workbook.close()
    return "\n".join(parts)


def extract_document_text(file_path: str, file_name: str) -> str:
    extension = Path(file_name).suffix.lower()

    if extension == ".docx":
        return extract_text_from_docx(file_path)
    if extension == ".xlsx":
        return extract_text_from_xlsx(file_path)

    raise ValueError(f"요약을 지원하지 않는 파일 형식입니다: {extension}")


def summarize_document_text(openai_client, extracted_text: str, user_request: str) -> str:
    if not extracted_text.strip():
        return "문서에서 읽을 수 있는 텍스트를 찾지 못했습니다."

    clipped_text = extracted_text[:MAX_EXTRACT_CHARS]
    if len(extracted_text) > MAX_EXTRACT_CHARS:
        clipped_text += "\n\n... (문서가 길어 일부만 요약에 사용했습니다.)"

    response = openai_client.chat.completions.create(
        model="gpt-4o-mini",
        messages=[
            {
                "role": "system",
                "content": (
                    "너는 문서 요약 비서야. 사용자 요청에 맞게 핵심만 간결하게 한국어로 요약해. "
                    "기본은 3~5개 bullet point로 정리하고 사용자가 줄 수를 지정하면 그에 맞춰."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"사용자 요청: {user_request}\n\n"
                    f"문서 내용:\n{clipped_text}"
                ),
            },
        ],
        temperature=0.3,
    )
    return response.choices[0].message.content.strip()
