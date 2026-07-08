import os
import time
import requests
from datetime import datetime
from dotenv import load_dotenv
from slack_sdk import WebClient
from pdf_converter import convert_docx_to_pdf
from document_summarizer import (
    extract_document_text,
    is_supported_summary_file,
    summarize_document_text,
)
from health_check import (
    MAX_URLS,
    build_report_xlsx,
    check_url_targets,
    extract_url_targets_from_text,
    extract_url_targets_from_xlsx,
    format_summary,
)
from orchestrator import select_tool
from session_memory import (
    SessionStore,
    format_recent_messages,
    format_session_context,
    make_session_key,
)
from polling_state import LastSeenStore, collect_channel_candidates
from openai import OpenAI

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

auth_info = slack_client.auth_test()
BOT_USER_ID = auth_info["user_id"]
BOT_ID = auth_info.get("bot_id")

headers = {"Authorization": f"Bearer {SLACK_TOKEN}"}
last_seen_store = LastSeenStore()
cached_member_channels = []
channels_cache_time = 0
CHANNELS_CACHE_TTL = 60
RECENT_MESSAGE_LIMIT = 8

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


def format_help_message():
    tool_lines = "\n".join(
        f"• *{tool['name']}* — {tool['description']}\n  예: {tool['example']}"
        for tool in AVAILABLE_TOOLS
    )
    return (
        "안녕하세요! 저는 *ClawSecretary* 입니다. 아래 작업을 도와드릴 수 있어요.\n\n"
        f"{tool_lines}\n\n"
        "📎 *사용 방법:* 파일을 올리거나 채팅에 URL을 적고 원하는 작업을 말해 주세요.\n"
        "💬 *맥락 기억:* 같은 대화에서 `아까 그 URL 다시 검진해줘`처럼 이어서 요청할 수 있어요.\n"
        "❓ *도움말:* `뭐 할 수 있어?` 라고 물어보시면 이 목록을 다시 보여드려요."
    )


def fetch_recent_messages(channel_id, thread_ts, current_ts, limit=RECENT_MESSAGE_LIMIT):
    """Phase 2: 스레드 또는 채널 최근 메시지 로드 (현재 메시지 제외)."""
    try:
        if thread_ts:
            response = slack_client.conversations_replies(
                channel=channel_id,
                ts=thread_ts,
                limit=limit + 1,
            )
        else:
            response = slack_client.conversations_history(
                channel=channel_id,
                limit=limit + 1,
            )
        messages = list(reversed(response.get("messages", [])))
        messages = [msg for msg in messages if msg.get("ts") != current_ts]
        return messages[-limit:]
    except Exception as e:
        print(f"최근 메시지 로드 실패: {e}")
        return []


def build_orchestrator_context(session_key, channel_id, thread_ts, current_ts):
    session = session_store.get(session_key)
    recent = fetch_recent_messages(channel_id, thread_ts, current_ts)
    return (
        format_session_context(session),
        format_recent_messages(recent, BOT_USER_ID),
        session,
    )


def collect_pending_messages(channel_id, last_seen):
    """채널 메시지 + 스레드 reply 중 아직 처리하지 않은 메시지 수집."""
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
    except Exception as e:
        print(f"메시지 수집 실패 #{channel_id}: {e}")
    return pending


def initialize_channel_cursors(channels):
    """저장된 커서가 없는 채널만 최신 메시지 시점으로 seed."""
    for channel in channels:
        channel_id = channel["id"]
        if last_seen_store.has(channel_id):
            continue
        latest_ts = last_seen_store.seed_channel(slack_client, channel_id)
        channel_name = channel.get("name", channel_id)
        print(f"📍 #{channel_name} 커서 초기화 (ts={latest_ts})")


def resolve_health_check_targets(user_text, session):
    targets = extract_url_targets_from_text(user_text)
    if targets:
        return targets
    return list(session.get("last_urls") or [])


def run_url_health_check(channel_id, targets, source_label="요청", session_key=None, user_text=""):
    if not targets:
        slack_client.chat_postMessage(
            channel=channel_id,
            text=(
                "❌ 검진할 URL을 찾지 못했습니다. 채팅에 URL을 적거나, "
                "URL이 들어 있는 xlsx 파일을 올려 주세요.\n"
                "이전 검진을 이어가려면 같은 대화에서 `아까 그거 다시 검진해줘`처럼 요청해 주세요."
            ),
        )
        return

    total_found = len(targets)
    check_count = min(total_found, MAX_URLS)
    slack_client.chat_postMessage(
        channel=channel_id,
        text=f"🔍 [오케스트레이터 호출]: `URL_HEALTH_CHECK` 도구 가동. {source_label}에서 {check_count}개 URL 검진 시작...",
    )

    results = check_url_targets(targets)
    report_name = f"health_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    report_path = os.path.abspath(report_name)
    summary = format_summary(results, total_found=total_found)

    try:
        build_report_xlsx(results, report_path)
        slack_client.files_upload_v2(
            channel=channel_id,
            file=report_path,
            title=report_name,
            initial_comment=f"✅ URL 검진 완료\n{summary}",
        )
        if session_key:
            session_store.record_tool_result(
                session_key,
                "URL_HEALTH_CHECK",
                url_targets=targets,
                result_summary=summary.split("\n")[0],
                user_text=user_text,
            )
    except Exception as e:
        slack_client.chat_postMessage(channel=channel_id, text=f"❌ URL 검진 실패: {e}")
    finally:
        if os.path.exists(report_path):
            os.remove(report_path)


def handle_text_message(channel_id, user_text, message, session_key):
    thread_ts = message.get("thread_ts")
    current_ts = message.get("ts")
    session_context, recent_messages, session = build_orchestrator_context(
        session_key, channel_id, thread_ts, current_ts
    )

    decision, reason = select_tool(
        openai_client,
        user_text,
        has_file=False,
        session_context=session_context,
        recent_messages=recent_messages,
    )
    print(f"💬 [LLM 오케스트레이터] {decision} ({reason}) session={session_key}")

    if decision == "HELP":
        slack_client.chat_postMessage(channel=channel_id, text=format_help_message())
        return

    if decision == "URL_HEALTH_CHECK":
        targets = resolve_health_check_targets(user_text, session)
        run_url_health_check(
            channel_id,
            targets,
            source_label="채팅",
            session_key=session_key,
            user_text=user_text,
        )
        return

    if decision in {"PDF_CONVERT", "TEXT_SUMMARY"}:
        hint = ""
        if session.get("last_file"):
            hint = f"\n(참고: 이전에 `{session['last_file']}` 파일을 사용했지만, 파일은 다시 첨부해야 합니다.)"
        slack_client.chat_postMessage(
            channel=channel_id,
            text=f"📎 이 작업은 *파일 첨부*가 필요해요. docx 또는 xlsx 파일을 올리면서 요청해 주세요.{hint}",
        )
        return

    print("⏭️ 텍스트 메시지: 응답하지 않음")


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


def process_file_with_orchestration(file_info, channel_id, user_text, message, session_key):
    file_name = file_info["name"]
    file_url = file_info["url_private_download"]
    thread_ts = message.get("thread_ts")
    current_ts = message.get("ts")
    session_context, recent_messages, _ = build_orchestrator_context(
        session_key, channel_id, thread_ts, current_ts
    )

    decision, reason = select_tool(
        openai_client,
        user_text,
        has_file=True,
        file_name=file_name,
        session_context=session_context,
        recent_messages=recent_messages,
    )
    print(f"🤖 [LLM 오케스트레이터] {decision} ({reason}) file={file_name} session={session_key}")

    if decision == "UNKNOWN":
        slack_client.chat_postMessage(
            channel=channel_id,
            text=(
                "❓ 요청을 이해하지 못했습니다.\n"
                "• URL 검진: xlsx 올리고 `검증해줘` / `검진해줘`\n"
                "• PDF 변환: docx 올리고 `pdf로 바꿔줘`\n"
                "• 요약: docx/xlsx 올리고 `요약해줘`"
            ),
        )
        return

    if decision == "HELP":
        slack_client.chat_postMessage(channel=channel_id, text=format_help_message())
        return

    if decision == "URL_HEALTH_CHECK":
        if not file_name.lower().endswith(".xlsx"):
            slack_client.chat_postMessage(
                channel=channel_id,
                text="❌ URL 검진용 Excel은 *xlsx* 파일이 필요합니다. URL이 들어 있는 xlsx를 올려 주세요.",
            )
            return

        response = requests.get(file_url, headers=headers)
        input_path = os.path.abspath(file_name)
        with open(input_path, "wb") as f:
            f.write(response.content)

        try:
            targets = extract_url_targets_from_xlsx(input_path)
            run_url_health_check(
                channel_id,
                targets,
                source_label=f"`{file_name}`",
                session_key=session_key,
                user_text=user_text,
            )
        finally:
            if os.path.exists(input_path):
                os.remove(input_path)
        return

    response = requests.get(file_url, headers=headers)
    input_path = os.path.abspath(file_name)
    with open(input_path, "wb") as f:
        f.write(response.content)

    if decision == "PDF_CONVERT":
        if not file_name.endswith(".docx"):
            slack_client.chat_postMessage(channel=channel_id, text="❌ PDF 변환은 docx 파일만 지원합니다.")
            os.remove(input_path)
            return

        slack_client.chat_postMessage(
            channel=channel_id,
            text="🔄 [오케스트레이터 호출]: `PDF_CONVERT` 도구를 가동합니다. 백그라운드 변환 시작.",
        )
        output_path = os.path.abspath(file_name.replace(".docx", ".pdf"))

        try:
            convert_docx_to_pdf(input_path, output_path)
            slack_client.files_upload_v2(
                channel=channel_id,
                file=output_path,
                title=file_name.replace(".docx", ".pdf"),
                initial_comment="✅ PDF 변환 완료!",
            )
            session_store.record_tool_result(
                session_key,
                "PDF_CONVERT",
                file_name=file_name,
                result_summary="PDF 변환 완료",
                user_text=user_text,
            )
        except Exception as e:
            slack_client.chat_postMessage(
                channel=channel_id,
                text=(
                    f"❌ PDF 변환 실패: {e}\n"
                    "※ LibreOffice headless로 변환합니다. LibreOffice가 설치되어 있는지 확인하세요."
                ),
            )
        finally:
            if os.path.exists(input_path):
                os.remove(input_path)
            if os.path.exists(output_path):
                os.remove(output_path)

    elif decision == "TEXT_SUMMARY":
        if not is_supported_summary_file(file_name):
            slack_client.chat_postMessage(
                channel=channel_id,
                text="❌ 요약은 *docx*(Word) 또는 *xlsx*(Excel) 파일만 지원합니다.",
            )
            os.remove(input_path)
            return

        slack_client.chat_postMessage(
            channel=channel_id,
            text=f"📝 [오케스트레이터 호출]: `TEXT_SUMMARY` 도구를 가동. `{file_name}` 분석 중...",
        )

        try:
            extracted_text = extract_document_text(input_path, file_name)
            summary = summarize_document_text(openai_client, extracted_text, user_text)
            slack_client.chat_postMessage(
                channel=channel_id,
                text=f"📝 *요약 결과* (`{file_name}`)\n\n{summary}",
            )
            session_store.record_tool_result(
                session_key,
                "TEXT_SUMMARY",
                file_name=file_name,
                result_summary=summary[:200],
                user_text=user_text,
            )
        except Exception as e:
            slack_client.chat_postMessage(
                channel=channel_id,
                text=f"❌ 문서 요약 실패: {e}",
            )
        finally:
            if os.path.exists(input_path):
                os.remove(input_path)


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
    except Exception as e:
        print(f"채널 목록 가져오기 실패: {e}")
        if cached_member_channels:
            return cached_member_channels
    return member_channels


print("⚡ 에이전트 대기중 (세션 메모리 + 폴링 커서 활성)")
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
                session_key = make_session_key(channel_id, user_id, thread_ts)

                try:
                    if "files" in message:
                        print(f"📨 #{channel.get('name', channel_id)} 새 파일 메시지 감지: {user_text!r}")
                        for file_info in message["files"]:
                            process_file_with_orchestration(
                                file_info, channel_id, user_text, message, session_key
                            )
                    else:
                        print(f"💬 #{channel.get('name', channel_id)} 텍스트 메시지 감지: {user_text!r}")
                        handle_text_message(channel_id, user_text, message, session_key)
                except Exception as e:
                    print(f"❌ #{channel.get('name', channel_id)} 처리 실패: {e}")
                    try:
                        slack_client.chat_postMessage(
                            channel=channel_id,
                            text=f"❌ 요청 처리 중 오류가 발생했습니다: {e}",
                        )
                    except Exception as post_error:
                        print(f"슬랙 오류 메시지 전송 실패: {post_error}")

                last_seen_store.mark(channel_id, msg_ts)
                channel_last_ts = last_seen_store.get(channel_id)

        except Exception as e:
            print(f"#{channel.get('name', channel_id)} 폴링 오류: {e}")
    time.sleep(5)
