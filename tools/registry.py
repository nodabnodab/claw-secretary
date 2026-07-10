import os
from datetime import datetime
from pathlib import Path

from openai import OpenAI

from orchestration.types import AgentRun, ToolResult
from tools.document_summary import (
    create_summary_docx,
    extract_document_text,
    summarize_document_text,
)
from tools.help_tool import format_help_message
from tools.pdf_convert import convert_docx_to_pdf
from tools.url_health_check import (
    MAX_URLS,
    build_report_xlsx,
    check_url_targets,
    format_summary,
)


class ToolRegistry:
    def __init__(self, openai_client: OpenAI, session_store):
        self.openai_client = openai_client
        self.session_store = session_store

    def execute(self, tool: str, run: AgentRun) -> ToolResult:
        handlers = {
            "HELP": self._help,
            "UNKNOWN": self._unknown,
            "PDF_CONVERT": self._pdf_convert,
            "TEXT_SUMMARY": self._text_summary,
            "URL_HEALTH_CHECK": self._url_health_check,
        }
        handler = handlers.get(tool)
        if not handler:
            return ToolResult(
                tool=tool,
                ok=False,
                observation="지원하지 않는 도구입니다.",
                error=f"Unknown tool: {tool}",
            )
        return handler(run)

    def _slack(self, run: AgentRun):
        slack = run.context.slack
        if slack is None:
            raise RuntimeError("Slack callbacks가 설정되지 않았습니다.")
        return slack

    def _help(self, run: AgentRun) -> ToolResult:
        slack = self._slack(run)
        text = format_help_message()
        slack.post(slack.channel_id, text, thread_ts=slack.thread_ts)
        return ToolResult(tool="HELP", ok=True, observation="도움말을 전송했습니다.")

    def _unknown(self, run: AgentRun) -> ToolResult:
        slack = self._slack(run)
        text = (
            "❓ 요청을 이해하지 못했습니다.\n"
            "• URL 검진: URL 나열 또는 xlsx 첨부\n"
            "• PDF 변환: docx 첨부 또는 같은 대화에서 `pdf로 바꿔줘`\n"
            "• 요약: docx/xlsx 첨부 또는 같은 대화에서 `요약해줘`\n"
            "• 도움말: `뭐 할 수 있어?`"
        )
        slack.post(slack.channel_id, text, thread_ts=slack.thread_ts)
        return ToolResult(tool="UNKNOWN", ok=False, observation="요청을 이해하지 못했습니다.")

    def _require_file(self, run: AgentRun) -> tuple[str, str]:
        ctx = run.context
        input_path = ctx.input_path or run.artifacts.get("input_path")
        file_name = ctx.file_name or run.artifacts.get("file_name")
        if not input_path or not file_name:
            raise ValueError("파일 경로 또는 파일명이 없습니다.")
        if not os.path.exists(input_path):
            raise FileNotFoundError(f"입력 파일을 찾을 수 없습니다: {input_path}")
        return input_path, file_name

    def _pdf_convert(self, run: AgentRun) -> ToolResult:
        slack = self._slack(run)
        ctx = run.context

        try:
            input_path, file_name = self._require_file(run)
        except (ValueError, FileNotFoundError) as exc:
            return ToolResult(
                tool="PDF_CONVERT",
                ok=False,
                observation="PDF 변환에 필요한 파일이 없습니다.",
                error=str(exc),
            )

        summary_text = run.artifacts.get("summary")
        use_summary = bool(
            summary_text
            and run.steps
            and run.steps[-1].tool == "TEXT_SUMMARY"
            and run.steps[-1].ok
        )

        try:
            if use_summary:
                slack.post(
                    slack.channel_id,
                    "🔄 `PDF_CONVERT` 실행 중... (요약본 → PDF)",
                    thread_ts=slack.thread_ts,
                )
                stem = Path(file_name).stem
                summary_docx_path = os.path.abspath(f"{stem}_summary.docx")
                output_path = os.path.abspath(f"{stem}_summary.pdf")
                create_summary_docx(summary_text, file_name, summary_docx_path)
                run.track_temp(summary_docx_path)
                run.track_temp(output_path)
                convert_docx_to_pdf(summary_docx_path, output_path)
                title = f"{stem}_summary.pdf"
                comment = "✅ 요약본 PDF 생성 완료!"
            else:
                slack.post(
                    slack.channel_id,
                    "🔄 `PDF_CONVERT` 실행 중... (원본 → PDF)",
                    thread_ts=slack.thread_ts,
                )
                output_path = os.path.abspath(file_name.replace(".docx", ".pdf"))
                run.track_temp(output_path)
                convert_docx_to_pdf(input_path, output_path)
                title = file_name.replace(".docx", ".pdf")
                comment = "✅ PDF 변환 완료!"

            slack.upload(
                slack.channel_id,
                output_path,
                title=title,
                initial_comment=comment,
                thread_ts=slack.thread_ts,
            )

            self.session_store.record_tool_result(
                ctx.session_key,
                "PDF_CONVERT",
                file_name=file_name,
                result_summary="PDF 변환 완료",
                user_text=ctx.user_text,
            )

            return ToolResult(
                tool="PDF_CONVERT",
                ok=True,
                observation=f"`{title}` PDF를 생성해 Slack에 업로드했습니다.",
                artifacts={"pdf_path": output_path, "pdf_title": title},
            )
        except Exception as exc:
            slack.post(
                slack.channel_id,
                (
                    f"❌ PDF 변환 실패: {exc}\n"
                    "※ LibreOffice headless로 변환합니다. LibreOffice가 설치되어 있는지 확인하세요."
                ),
                thread_ts=slack.thread_ts,
            )
            return ToolResult(
                tool="PDF_CONVERT",
                ok=False,
                observation=f"PDF 변환 실패: {exc}",
                error=str(exc),
            )

    def _text_summary(self, run: AgentRun) -> ToolResult:
        slack = self._slack(run)
        ctx = run.context

        try:
            input_path, file_name = self._require_file(run)
        except (ValueError, FileNotFoundError) as exc:
            return ToolResult(
                tool="TEXT_SUMMARY",
                ok=False,
                observation="요약에 필요한 파일이 없습니다.",
                error=str(exc),
            )

        slack.post(
            slack.channel_id,
            f"📝 `TEXT_SUMMARY` 실행 중... (`{file_name}`)",
            thread_ts=slack.thread_ts,
        )

        try:
            extracted_text = extract_document_text(input_path, file_name)
            summary = summarize_document_text(self.openai_client, extracted_text, ctx.user_text)
            slack.post(
                slack.channel_id,
                f"📝 *요약 결과* (`{file_name}`)\n\n{summary}",
                thread_ts=slack.thread_ts,
            )

            self.session_store.record_tool_result(
                ctx.session_key,
                "TEXT_SUMMARY",
                file_name=file_name,
                result_summary=summary[:200],
                user_text=ctx.user_text,
            )

            run.artifacts["summary"] = summary
            run.artifacts["input_path"] = input_path
            run.artifacts["file_name"] = file_name

            return ToolResult(
                tool="TEXT_SUMMARY",
                ok=True,
                observation=f"`{file_name}` 요약 완료 ({len(summary)}자).",
                artifacts={"summary": summary, "file_name": file_name},
            )
        except Exception as exc:
            slack.post(
                slack.channel_id,
                f"❌ 문서 요약 실패: {exc}",
                thread_ts=slack.thread_ts,
            )
            return ToolResult(
                tool="TEXT_SUMMARY",
                ok=False,
                observation=f"문서 요약 실패: {exc}",
                error=str(exc),
            )

    def _url_health_check(self, run: AgentRun) -> ToolResult:
        slack = self._slack(run)
        ctx = run.context
        targets = ctx.url_targets or []

        if not targets:
            text = (
                "❌ 검진할 URL을 찾지 못했습니다. 채팅에 URL을 적거나, "
                "URL이 들어 있는 xlsx 파일을 올려 주세요.\n"
                "이전 검진을 이어가려면 같은 대화에서 `아까 그거 다시 검진해줘`처럼 요청해 주세요."
            )
            slack.post(slack.channel_id, text, thread_ts=slack.thread_ts)
            return ToolResult(
                tool="URL_HEALTH_CHECK",
                ok=False,
                observation="검진할 URL이 없습니다.",
            )

        total_found = len(targets)
        check_count = min(total_found, MAX_URLS)
        slack.post(
            slack.channel_id,
            f"🔍 `URL_HEALTH_CHECK` 도구 가동. {check_count}개 URL 검진 시작...",
            thread_ts=slack.thread_ts,
        )

        results = check_url_targets(targets)
        report_name = f"health_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
        report_path = os.path.abspath(report_name)
        summary = format_summary(results, total_found=total_found)

        try:
            build_report_xlsx(results, report_path)
            slack.upload(
                slack.channel_id,
                report_path,
                title=report_name,
                initial_comment=f"✅ URL 검진 완료\n{summary}",
                thread_ts=slack.thread_ts,
            )
            self.session_store.record_tool_result(
                ctx.session_key,
                "URL_HEALTH_CHECK",
                url_targets=targets,
                result_summary=summary.split("\n")[0],
                user_text=ctx.user_text,
            )
            observation = summary.split("\n")[0]
            ok = True
        except Exception as exc:
            slack.post(
                slack.channel_id,
                f"❌ URL 검진 실패: {exc}",
                thread_ts=slack.thread_ts,
            )
            observation = f"URL 검진 실패: {exc}"
            ok = False
        finally:
            if os.path.exists(report_path):
                os.remove(report_path)

        return ToolResult(
            tool="URL_HEALTH_CHECK",
            ok=ok,
            observation=observation,
            error=None if ok else observation,
            artifacts={"url_results": results, "url_targets": targets},
        )
