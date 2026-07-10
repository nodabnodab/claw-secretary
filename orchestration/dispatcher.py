import os

import requests
from openai import OpenAI

from orchestration.agent_loop import run_agent
from orchestration.file_resolver import (
    collect_user_files_from_messages,
    resolve_followup_file,
)
from orchestration.types import AgentContext, SlackCallbacks
from session_memory import SessionStore, format_recent_messages, format_session_context
from tools.document_summary import is_supported_summary_file
from tools.registry import ToolRegistry
from tools.url_health_check import (
    extract_url_targets_from_text,
    extract_url_targets_from_xlsx,
)

FILE_TOOL_NAMES = {"PDF_CONVERT", "TEXT_SUMMARY"}
CONTEXT_FILE_FETCH_LIMIT = 20
RECENT_MESSAGE_LIMIT = 8


class MessageDispatcher:
    def __init__(
        self,
        *,
        openai_client: OpenAI,
        session_store: SessionStore,
        slack_client,
        bot_user_id: str,
        auth_headers: dict,
    ):
        self.openai_client = openai_client
        self.session_store = session_store
        self.slack_client = slack_client
        self.bot_user_id = bot_user_id
        self.auth_headers = auth_headers
        self.registry = ToolRegistry(openai_client, session_store)

    def post(self, channel_id: str, text: str, *, thread_ts: str | None = None):
        payload = {"channel": channel_id, "text": text}
        if thread_ts:
            payload["thread_ts"] = thread_ts
        return self.slack_client.chat_postMessage(**payload)

    def upload(self, channel_id: str, file_path: str, *, thread_ts: str | None = None, **kwargs):
        payload = {"channel": channel_id, "file": file_path, **kwargs}
        if thread_ts:
            payload["thread_ts"] = thread_ts
        return self.slack_client.files_upload_v2(**payload)

    @staticmethod
    def resolve_reply_thread_ts(message: dict) -> str | None:
        if not message:
            return None
        return message.get("thread_ts") or message.get("ts")

    def fetch_recent_messages(self, channel_id, thread_ts, current_ts, limit=RECENT_MESSAGE_LIMIT):
        try:
            if thread_ts:
                response = self.slack_client.conversations_replies(
                    channel=channel_id,
                    ts=thread_ts,
                    limit=limit + 1,
                )
            else:
                response = self.slack_client.conversations_history(
                    channel=channel_id,
                    limit=limit + 1,
                )
            messages = list(reversed(response.get("messages", [])))
            messages = [msg for msg in messages if msg.get("ts") != current_ts]
            return messages[-limit:]
        except Exception as exc:
            print(f"최근 메시지 로드 실패: {exc}")
            return []

    def fetch_context_messages(self, channel_id, thread_ts):
        try:
            if thread_ts:
                response = self.slack_client.conversations_replies(
                    channel=channel_id,
                    ts=thread_ts,
                    limit=CONTEXT_FILE_FETCH_LIMIT,
                )
            else:
                response = self.slack_client.conversations_history(
                    channel=channel_id,
                    limit=CONTEXT_FILE_FETCH_LIMIT,
                )
            messages = response.get("messages", [])
            return sorted(messages, key=lambda item: float(item.get("ts", 0)))
        except Exception as exc:
            print(f"맥락 메시지 로드 실패: {exc}")
            return []

    def build_orchestrator_context(self, session_key, channel_id, thread_ts, current_ts):
        session = self.session_store.get(session_key)
        recent = self.fetch_recent_messages(channel_id, thread_ts, current_ts)
        return (
            format_session_context(session),
            format_recent_messages(recent, self.bot_user_id),
            session,
        )

    def download_slack_file(self, file_info: dict) -> tuple[str, str]:
        file_name = file_info["name"]
        file_url = file_info["url_private_download"]
        response = requests.get(file_url, headers=self.auth_headers)
        response.raise_for_status()
        input_path = os.path.abspath(file_name)
        with open(input_path, "wb") as file_handle:
            file_handle.write(response.content)
        return input_path, file_name

    def resolve_health_check_targets(self, user_text: str, session: dict) -> list[dict]:
        targets = extract_url_targets_from_text(user_text)
        if targets:
            return targets
        return list(session.get("last_urls") or [])

    def _filter_eligible_files(self, candidates: list[dict]) -> list[dict]:
        eligible = []
        for file_info in candidates:
            name = file_info.get("name", "")
            if name.endswith(".docx") or is_supported_summary_file(name):
                eligible.append(file_info)
        return eligible

    def _try_resolve_text_file(
        self,
        channel_id,
        user_text,
        message,
        session,
        reply_thread_ts,
    ) -> tuple[str | None, str | None, str | None]:
        """텍스트 후속 요청용 파일 재조회. (input_path, file_name, clarify_message)"""
        thread_ts = message.get("thread_ts")
        context_messages = self.fetch_context_messages(channel_id, thread_ts)
        candidates = collect_user_files_from_messages(
            context_messages,
            user_id=message.get("user"),
            bot_user_id=self.bot_user_id,
        )
        eligible = self._filter_eligible_files(candidates)
        chosen, clarify = resolve_followup_file(eligible, session, user_text)

        if clarify:
            return None, None, clarify

        if not chosen:
            return None, None, None

        input_path, file_name = self.download_slack_file(chosen)
        return input_path, file_name, None

    def _cleanup_temp_paths(self, paths: list[str]) -> None:
        for path in paths:
            if path and os.path.exists(path):
                os.remove(path)

    def _run_and_finalize(self, context: AgentContext, reply_thread_ts: str | None) -> None:
        run = run_agent(self.openai_client, context, self.registry)

        tools_used = [step.tool for step in run.steps if step.ok]
        if len(tools_used) > 1 and context.file_name:
            self.session_store.record_tool_result(
                context.session_key,
                "+".join(tools_used),
                file_name=context.file_name,
                result_summary=run.steps[-1].observation[:200] if run.steps else "체인 완료",
                user_text=context.user_text,
            )

        if run.final_message:
            self.post(context.slack.channel_id, run.final_message, thread_ts=reply_thread_ts)

        self._cleanup_temp_paths(context.temp_paths)
        if context.input_path and os.path.exists(context.input_path):
            if context.input_path not in context.temp_paths:
                os.remove(context.input_path)

    def handle_text_message(self, channel_id, user_text, message, session_key):
        thread_ts = message.get("thread_ts")
        current_ts = message.get("ts")
        reply_thread_ts = self.resolve_reply_thread_ts(message)
        session_context, recent_messages, session = self.build_orchestrator_context(
            session_key, channel_id, thread_ts, current_ts
        )

        url_targets = self.resolve_health_check_targets(user_text, session)
        input_path = None
        file_name = None

        if not url_targets:
            input_path, file_name, clarify = self._try_resolve_text_file(
                channel_id, user_text, message, session, reply_thread_ts
            )
            if clarify:
                self.post(channel_id, clarify, thread_ts=reply_thread_ts)
                return

        slack = SlackCallbacks(
            post=self.post,
            upload=self.upload,
            channel_id=channel_id,
            thread_ts=reply_thread_ts,
        )
        context = AgentContext(
            user_text=user_text,
            session_key=session_key,
            session=session,
            session_context=session_context,
            recent_messages=recent_messages,
            has_file=bool(input_path),
            file_name=file_name,
            input_path=input_path,
            url_targets=url_targets or None,
            slack=slack,
        )
        if input_path:
            context.temp_paths.append(input_path)
            self.post(
                channel_id,
                f"📎 대화에서 `{file_name}` 파일을 찾았습니다. 에이전트를 시작할게요.",
                thread_ts=reply_thread_ts,
            )

        print(f"💬 [Agent 시작] text session={session_key} file={file_name}")
        self._run_and_finalize(context, reply_thread_ts)

    def handle_file_message(self, file_info, channel_id, user_text, message, session_key):
        file_name = file_info["name"]
        thread_ts = message.get("thread_ts")
        current_ts = message.get("ts")
        reply_thread_ts = self.resolve_reply_thread_ts(message)
        session_context, recent_messages, session = self.build_orchestrator_context(
            session_key, channel_id, thread_ts, current_ts
        )

        try:
            input_path, file_name = self.download_slack_file(file_info)
        except Exception as exc:
            self.post(
                channel_id,
                f"❌ 파일 다운로드 실패: {exc}",
                thread_ts=reply_thread_ts,
            )
            return

        url_targets = None
        if file_name.lower().endswith(".xlsx"):
            try:
                url_targets = extract_url_targets_from_xlsx(input_path)
            except Exception as exc:
                self.post(
                    channel_id,
                    f"❌ Excel URL 추출 실패: {exc}",
                    thread_ts=reply_thread_ts,
                )
                self._cleanup_temp_paths([input_path])
                return

        slack = SlackCallbacks(
            post=self.post,
            upload=self.upload,
            channel_id=channel_id,
            thread_ts=reply_thread_ts,
        )
        context = AgentContext(
            user_text=user_text,
            session_key=session_key,
            session=session,
            session_context=session_context,
            recent_messages=recent_messages,
            has_file=True,
            file_name=file_name,
            input_path=input_path,
            url_targets=url_targets,
            slack=slack,
            temp_paths=[input_path],
        )

        print(f"📨 [Agent 시작] file={file_name} session={session_key}")
        self._run_and_finalize(context, reply_thread_ts)
