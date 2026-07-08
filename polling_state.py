import json
from pathlib import Path

from slack_sdk import WebClient

LAST_SEEN_FILE = Path(__file__).resolve().parent / "data" / "last_seen.json"
HISTORY_SCAN_LIMIT = 10
THREAD_REPLY_LIMIT = 20


def collect_channel_candidates(slack_client: WebClient, channel_id: str) -> list[dict]:
    """채널 최근 메시지 + 스레드 reply 후보 수집."""
    history = slack_client.conversations_history(channel=channel_id, limit=HISTORY_SCAN_LIMIT)
    candidates = list(history.get("messages", []))

    for msg in history.get("messages", []):
        if msg.get("reply_count", 0) > 0:
            replies = slack_client.conversations_replies(
                channel=channel_id,
                ts=msg["ts"],
                limit=THREAD_REPLY_LIMIT,
            )
            candidates.extend(replies.get("messages", [])[1:])

    return candidates


def max_message_ts(messages: list[dict]) -> float:
    latest = 0.0
    for msg in messages:
        ts = msg.get("ts")
        if ts:
            latest = max(latest, float(ts))
    return latest


class LastSeenStore:
    """채널별 마지막 처리 메시지 ts를 디스크에 persist."""

    def __init__(self, path: Path | None = None):
        self.path = path or LAST_SEEN_FILE
        self._state: dict[str, float] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            self._state = {}
            return

        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self._state = {key: float(value) for key, value in raw.items()}
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            self._state = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(self._state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def has(self, channel_id: str) -> bool:
        return channel_id in self._state

    def get(self, channel_id: str) -> float:
        return float(self._state.get(channel_id, 0.0))

    def mark(self, channel_id: str, ts: str | float) -> None:
        ts_value = float(ts)
        if ts_value > self.get(channel_id):
            self._state[channel_id] = ts_value
            self._save()

    def seed_channel(self, slack_client: WebClient, channel_id: str) -> float:
        """재시작/신규 채널: 현재 시점까지 읽기만 하고 backlog는 처리하지 않음."""
        candidates = collect_channel_candidates(slack_client, channel_id)
        latest = max_message_ts(candidates)
        if latest > 0:
            self._state[channel_id] = latest
            self._save()
        return latest
