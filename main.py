import os
import time

from dotenv import load_dotenv
from openai import OpenAI
from slack_sdk import WebClient

from orchestration.dispatcher import MessageDispatcher
from polling_state import LastSeenStore, collect_channel_candidates
from session_memory import SessionStore, make_session_key

load_dotenv()
SLACK_TOKEN = os.getenv("SLACK_BOT_TOKEN")
OPENAI_KEY = os.getenv("OPENAI_API_KEY", "").removeprefix("OPENAI_API_KEY=")

if not SLACK_TOKEN:
    raise ValueError("SLACK_BOT_TOKEN이 .env에 없습니다.")
if not OPENAI_KEY or not OPENAI_KEY.startswith("sk-"):
    raise ValueError("OPENAI_API_KEY 형식이 잘못되었습니다. sk- 로 시작하는 키인지 확인하세요.")

slack_client = WebClient(token=SLACK_TOKEN)
openai_client = OpenAI(api_key=OPENAI_KEY)
session_store = SessionStore()
dispatcher = MessageDispatcher(
    openai_client=openai_client,
    session_store=session_store,
    slack_client=slack_client,
    bot_user_id="",
    auth_headers={"Authorization": f"Bearer {SLACK_TOKEN}"},
)

auth_info = slack_client.auth_test()
BOT_USER_ID = auth_info["user_id"]
dispatcher.bot_user_id = BOT_USER_ID

last_seen_store = LastSeenStore()
cached_member_channels = []
channels_cache_time = 0
CHANNELS_CACHE_TTL = 60

SLACK_SYSTEM_SUBTYPES = {
    "bot_message",
    "file_share",
    "channel_join",
    "channel_leave",
    "channel_archive",
    "channel_unarchive",
    "channel_name",
    "channel_topic",
    "channel_purpose",
    "group_join",
    "group_leave",
    "group_archive",
    "group_unarchive",
    "group_name",
    "message_changed",
    "message_deleted",
}


def is_bot_message(message):
    if message.get("bot_id"):
        return True
    if message.get("user") == BOT_USER_ID:
        return True
    if message.get("subtype") in SLACK_SYSTEM_SUBTYPES:
        return True
    text = (message.get("text") or "").strip()
    if text in {"채널을 보관했습니다", "채널 보관을 취소했습니다"}:
        return True
    return False


def collect_pending_messages(channel_id, last_seen):
    pending = []
    try:
        candidates = collect_channel_candidates(slack_client, channel_id)
        seen_ts = set()
        for msg in sorted(candidates, key=lambda item: float(item["ts"])):
            ts = msg.get("ts")
            if not ts or ts in seen_ts:
                continue
            seen_ts.add(ts)
            if float(ts) <= last_seen:
                continue
            pending.append(msg)
    except Exception as exc:
        print(f"메시지 수집 실패 #{channel_id}: {exc}")
    return pending


def initialize_channel_cursors(channels):
    for channel in channels:
        channel_id = channel["id"]
        if last_seen_store.has(channel_id):
            continue
        latest_ts = last_seen_store.seed_channel(slack_client, channel_id)
        channel_name = channel.get("name", channel_id)
        print(f"📍 #{channel_name} 커서 초기화 (ts={latest_ts})")


def get_member_channels():
    global cached_member_channels, channels_cache_time

    now = time.time()
    if cached_member_channels and now - channels_cache_time < CHANNELS_CACHE_TTL:
        return cached_member_channels

    member_channels = []
    try:
        response = slack_client.conversations_list(types="public_channel,private_channel", limit=200)
        for channel in response.get("channels", []):
            if channel.get("is_member"):
                member_channels.append(channel)
        cached_member_channels = member_channels
        channels_cache_time = now
    except Exception as exc:
        print(f"채널 목록 가져오기 실패: {exc}")
        if cached_member_channels:
            return cached_member_channels
    return member_channels


print("⚡ 에이전트 대기중 (Phase 1 루프 + orchestration/tools 패키지)")
monitored = get_member_channels()
if monitored:
    print(f"👀 감시 중인 채널: {', '.join('#' + ch['name'] for ch in monitored)}")
    initialize_channel_cursors(monitored)
else:
    print("⚠️ 봇이 참여한 채널이 없습니다. /invite @봇이름 으로 채널에 초대하세요.")

while True:
    for channel in get_member_channels():
        channel_id = channel["id"]
        if not last_seen_store.has(channel_id):
            last_seen_store.seed_channel(slack_client, channel_id)
            print(f"📍 #{channel.get('name', channel_id)} 신규 채널 커서 초기화")
            continue

        channel_last_ts = last_seen_store.get(channel_id)
        try:
            pending_messages = collect_pending_messages(channel_id, channel_last_ts)
            if not pending_messages:
                continue

            for message in pending_messages:
                msg_ts = message["ts"]
                if is_bot_message(message):
                    last_seen_store.mark(channel_id, msg_ts)
                    channel_last_ts = last_seen_store.get(channel_id)
                    continue

                user_text = message.get("text", "")
                user_id = message.get("user", "unknown")
                thread_ts = message.get("thread_ts")
                session_key = make_session_key(channel_id, user_id, thread_ts, msg_ts)

                try:
                    if "files" in message:
                        print(f"📨 #{channel.get('name', channel_id)} 새 파일 메시지 감지: {user_text!r}")
                        for file_info in message["files"]:
                            dispatcher.handle_file_message(
                                file_info, channel_id, user_text, message, session_key
                            )
                    else:
                        print(f"💬 #{channel.get('name', channel_id)} 텍스트 메시지 감지: {user_text!r}")
                        dispatcher.handle_text_message(channel_id, user_text, message, session_key)
                except Exception as exc:
                    print(f"❌ #{channel.get('name', channel_id)} 처리 실패: {exc}")
                    try:
                        dispatcher.post(
                            channel_id,
                            f"❌ 요청 처리 중 오류가 발생했습니다: {exc}",
                            thread_ts=dispatcher.resolve_reply_thread_ts(message),
                        )
                    except Exception as post_error:
                        print(f"슬랙 오류 메시지 전송 실패: {post_error}")

                last_seen_store.mark(channel_id, msg_ts)
                channel_last_ts = last_seen_store.get(channel_id)

        except Exception as exc:
            print(f"#{channel.get('name', channel_id)} 폴링 오류: {exc}")
    time.sleep(5)
