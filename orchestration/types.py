from dataclasses import dataclass, field
from typing import Callable


@dataclass
class ToolResult:
    tool: str
    ok: bool
    observation: str
    error: str | None = None
    artifacts: dict = field(default_factory=dict)


@dataclass
class SlackCallbacks:
    post: Callable[..., object]
    upload: Callable[..., object]
    channel_id: str
    thread_ts: str | None = None


@dataclass
class AgentContext:
    user_text: str
    session_key: str
    session: dict
    session_context: str
    recent_messages: str
    has_file: bool = False
    file_name: str | None = None
    input_path: str | None = None
    url_targets: list[dict] | None = None
    slack: SlackCallbacks | None = None
    temp_paths: list[str] = field(default_factory=list)


@dataclass
class AgentRun:
    goal: str
    context: AgentContext
    steps: list[ToolResult] = field(default_factory=list)
    artifacts: dict = field(default_factory=dict)
    status: str = "running"
    final_message: str | None = None

    def track_temp(self, path: str | None) -> None:
        if path and path not in self.context.temp_paths:
            self.context.temp_paths.append(path)
