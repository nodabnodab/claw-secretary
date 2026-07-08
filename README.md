# ClawSecretary

Slack 채널에서 자연어로 요청하면 LLM이 도구를 선택해 실행하는 개인 비서 봇 PoC입니다.

## Features

- **URL Health Check** — 채팅 URL 또는 xlsx 목록 HTTP 검진 → 결과 Excel 반환
- **PDF Convert** — docx → PDF (LibreOffice headless)
- **Text Summary** — docx/xlsx 내용 LLM 요약
- **Session Memory** — `아까 그 URL 다시 검진해줘` 같은 연속 대화 지원
- **Polling Cursor** — 재시작 시 과거 메시지 재처리 방지

## Architecture

```
Slack message
  → polling_state (last_seen cursor)
  → session_memory (context)
  → orchestrator (GPT function calling → tool 선택)
  → tool 실행 (health_check / pdf_converter / document_summarizer)
```

## Requirements

- Python 3.11+
- [LibreOffice](https://www.libreoffice.org/) (PDF 변환용)
- Slack Bot Token + OpenAI API Key

### Slack Bot Scopes

`channels:read`, `groups:read`, `channels:history`, `chat:write`, `files:read`, `files:write`

봇을 채널에 초대: `/invite @봇이름`

## Setup

```powershell
git clone <your-repo-url>
cd clawsecretary

python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt

copy .env.example .env
# .env 에 SLACK_BOT_TOKEN, OPENAI_API_KEY 입력
```

LibreOffice (Windows):

```powershell
winget install TheDocumentFoundation.LibreOffice
```

## Run

```powershell
.\venv\Scripts\Activate.ps1
python main.py
```

## Usage Examples

| 요청 | 동작 |
|------|------|
| `뭐 할 수 있어?` | 도움말 |
| `https://example.com 검진해줘` | URL 헬스체크 |
| xlsx 업로드 + `url 검진해줘` | Excel URL 일괄 검진 |
| docx 업로드 + `pdf로 바꿔줘` | PDF 변환 |
| docx 업로드 + `3줄로 요약해줘` | 문서 요약 |
| `아까 그거 다시 검진해줘` | 세션에 저장된 URL 재검진 |

## Project Structure

```
main.py                 # Slack 폴링 루프, 도구 라우팅
orchestrator.py         # LLM 도구 선택 (function calling)
health_check.py         # URL 검진 + Excel 리포트
pdf_converter.py        # docx → PDF
document_summarizer.py  # docx/xlsx 요약
session_memory.py       # 대화 세션 상태
polling_state.py        # 채널별 메시지 커서
data/                   # 런타임 상태 (git 제외)
```

## Security Notes

- `.env`는 절대 커밋하지 마세요.
- 토큰이 노출됐다면 Slack/OpenAI 키를 재발급하세요.
- `data/` 폴더에는 로컬 세션·폴링 상태가 저장됩니다.

## License

Personal portfolio / learning project.
