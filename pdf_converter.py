import os
import subprocess
import tempfile
from pathlib import Path

LIBREOFFICE_PATHS = [
    Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
    Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
]


def find_libreoffice() -> Path | None:
    for path in LIBREOFFICE_PATHS:
        if path.exists():
            return path
    return None


def convert_docx_to_pdf(input_path: str, output_path: str) -> None:
    """Convert docx to pdf using LibreOffice headless mode."""
    input_file = Path(input_path).resolve()
    output_file = Path(output_path).resolve()

    if not input_file.exists():
        raise FileNotFoundError(f"입력 파일을 찾을 수 없습니다: {input_file}")
    if input_file.suffix.lower() != ".docx":
        raise ValueError("PDF 변환은 .docx 파일만 지원합니다.")

    soffice = find_libreoffice()
    if soffice is None:
        raise RuntimeError(
            "LibreOffice가 설치되어 있지 않습니다. "
            "winget install TheDocumentFoundation.LibreOffice 로 설치하세요."
        )

    output_file.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as temp_dir:
        temp_input = Path(temp_dir) / input_file.name
        temp_input.write_bytes(input_file.read_bytes())

        result = subprocess.run(
            [
                str(soffice),
                "--headless",
                "--nologo",
                "--nofirststartwizard",
                "--convert-to",
                "pdf",
                "--outdir",
                temp_dir,
                str(temp_input),
            ],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )

        if result.returncode != 0:
            stderr = (result.stderr or result.stdout or "").strip()
            raise RuntimeError(
                f"LibreOffice PDF 변환 실패 (code {result.returncode}): {stderr or '알 수 없는 오류'}"
            )

        converted_pdf = Path(temp_dir) / f"{input_file.stem}.pdf"
        if not converted_pdf.exists():
            raise RuntimeError("LibreOffice가 PDF 파일을 생성하지 못했습니다.")

        output_file.write_bytes(converted_pdf.read_bytes())
