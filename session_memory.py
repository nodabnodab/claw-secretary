import json
from datetime import datetime, timedelta
from pathlib import Path

SESSION_FILE = Path(__file__).resolve().parent / "data" / "sessions.json"
SESSION_TTL_HOURS = 24
MAX_URLS_STORED = 50
MAX_SUMMARY_CHARS = 500


def make_session_key(
    channel_id: str,
    user_id: str,
    thread_ts: str | None = None,
    message_ts: str | None = None,
) -> str:
    """스레드/본문 메시지 앵커 기준. 파일 업로드 본문과 그 아래 reply가 같은 세션."""
    anchor = thread_ts or message_ts
    if anchor:
        return f"{channel_id}:{anchor}"
    return f"{channel_id}:user:{user_id}"


def _empty_session() -> dict:
    return {
        "last_tool": None,
        "last_file": None,
        "last_urls": [],
        "last_result_summary": None,
        "conversation_summary": "",
        "updated_at": None,
    }


class SessionStore:
    def __init__(self, path: Path | None = None):
        self.path = path or SESSION_FILE
        self._sessions: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            self._sessions = {}
            return

        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            self._sessions = {}
            return

        cutoff = datetime.now() - timedelta(hours=SESSION_TTL_HOURS)
        sessions = {}
        for key, session in raw.items():
            updated_at = session.get("updated_at")
            if not updated_at:
                continue
            try:
                updated = datetime.strptime(updated_at, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if updated >= cutoff:
                sessions[key] = {**_empty_session(), **session}
        self._sessions = sessions

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self._sessions, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def get(self, session_key: str) -> dict:
        session = self._sessions.get(session_key)
        if not session:
            return _empty_session()
        return {**_empty_session(), **session}

    def update(self, session_key: str, **fields) -> dict:
        session = self.get(session_key)
        session.update(fields)
        session["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self._sessions[session_key] = session
        self._save()
        return session

    def record_tool_result(
        self,
        session_key: str,
        tool: str,
        *,
        file_name: str | None = None,
        url_targets: list[dict] | None = None,
        result_summary: str | None = None,
        user_text: str = "",
    ) -> dict:
        updates = {"last_tool": tool}

        if file_name:
            updates["last_file"] = file_name
        if url_targets is not None:
            updates["last_urls"] = url_targets[:MAX_URLS_STORED]
        if result_summary:
            updates["last_result_summary"] = result_summary[:MAX_SUMMARY_CHARS]

        line = f"{tool}: {user_text[:80]}"
        if result_summary:
            line += f" -> {result_summary[:120]}"
        prev = self.get(session_key).get("conversation_summary") or ""
        combined = f"{prev}\n{line}".strip()
        updates["conversation_summary"] = combined[-MAX_SUMMARY_CHARS:]

        return self.update(session_key, **updates)


def format_session_context(session: dict) -> str:
    """오케스트레이터 프롬프트용 세션 상태 텍스트."""
    lines = ["[세션 상태]"]
    last_tool = session.get("last_tool")
    if not last_tool:
        lines.append("- 이전 작업 없음")
        return "\n".join(lines)

    lines.append(f"- 마지막 도구: {last_tool}")
    if session.get("last_file"):
        lines.append(f"- 마지막 파일: {session['last_file']}")
    if session.get("last_result_summary"):
        lines.append(f"- 마지막 결과: {session['last_result_summary']}")

    urls = session.get("last_urls") or []
    if urls:
        preview = ", ".join(item.get("url", "") for item in urls[:5])
        if len(urls) > 5:
            preview += f" 외 {len(urls) - 5}개"
        lines.append(f"- 마지막 URL ({len(urls)}개): {preview}")

    summary = session.get("conversation_summary")
    if summary:
        lines.append(f"- 대화 요약:\n{summary}")

    return "\n".join(lines)


def format_recent_messages(messages: list[dict], bot_user_id: str) -> str:
    """스레드/채널 최근 메시지를 오케스트레이터용 텍스트로 변환."""
    if not messages:
        return ""

    lines = ["[최근 대화]"]
    for msg in messages:
        role = "bot" if msg.get("user") == bot_user_id or msg.get("bot_id") else "user"
        text = (msg.get("text") or "").strip()
        if not text and msg.get("files"):
            names = ", ".join(f.get("name", "file") for f in msg["files"])
            text = f"(파일 첨부: {names})"
        if not text:
            continue
        lines.append(f"- {role}: {text[:300]}")

    return "\n".join(lines) if len(lines) > 1 else ""
