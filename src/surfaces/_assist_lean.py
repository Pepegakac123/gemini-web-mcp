"""Lean assist MCP tool registration."""

from typing import Annotated, Literal

from pydantic import Field

from ..adapters import (
    Context,
    MCPServer,
    TextContent,
    domain_error_boundary,
    domain_failure_text,
    domain_text,
    make_progress_callback,
    report_tool_progress,
)
from ..services import (
    MAX_UNDERSTAND_INPUTS,
    ResearchRequest,
    UnderstandInput,
    UnderstandInputKind,
    UnderstandRequest,
)
from ..tools.annotations import DESTRUCTIVE_REMOTE, MUTATES_REMOTE
from ._assist_runtime import (
    SERVER_NAME as SERVER_NAME,
    _IMAGE_EXTS as _IMAGE_EXTS,
    _TRAILING_FOLLOW_UPS as _TRAILING_FOLLOW_UPS,
    _build_chat_service as _build_chat_service,
    _build_research_service as _build_research_service,
    _chat_service as _chat_service,
    _invalid_argument as _invalid_argument,
    _research_service as _research_service,
    _search_service as _search_service,
    _understand_service as _understand_service,
    logger as logger,
    mcp as mcp,
)
from ._assist_ask import (
    _compose_ask_message as _compose_ask_message,
    _render_ask_response as _render_ask_response,
    _ask_text as _ask_text,
    _render_search_result as _render_search_result,
    _render_understand_result as _render_understand_result,
    _render_understand_response as _render_understand_response,
    _ask_notebook as _ask_notebook,
    _reject_ask as _reject_ask,
    _ask_session as _ask_session,
    _normalize_understand_inputs as _normalize_understand_inputs,
)
from ._assist_research import (
    _render_research_start as _render_research_start,
    _start_research as _start_research,
    _handle_research_report_action as _handle_research_report_action,
)

_LEAN_MODEL = Literal["hydrogen", "neon", "carbon", "auto"]
_LEAN_THINKING = Literal["low", "medium", "high"]


def _assist_mod():
    from . import assist
    return assist


async def _ask_via_ui_transport(
    prompt, inputs, notebook_ids, start_session, session_id, retain_chat, model, thinking,
):
    """ask-gemini over the real Gemini UI. Never falls back to the private HTTP endpoints."""
    from ..infrastructure.task_approval_browser import TaskApprovalBrowserUnavailable
    from ..infrastructure.ui_chat_browser import ask_via_ui
    from ..tools.utils import MAX_IMAGE_ATTACHMENT_BYTES, validate_local_file_path

    if notebook_ids:
        return _reject_ask("Notebooks are not available over the UI transport. Set GEMINI_TRANSPORT=http to use them.")
    message, files = prompt, []
    if inputs:
        extra = []
        for item in _normalize_understand_inputs(inputs):
            if item.kind in {UnderstandInputKind.IMAGE, UnderstandInputKind.FILE}:
                if not item.path:
                    return _reject_ask(f"Input {item.id} requires a local file path over the UI transport.")
                valid, resolved_or_err = validate_local_file_path(item.path, max_bytes=MAX_IMAGE_ATTACHMENT_BYTES)
                if not valid:
                    return _reject_ask(resolved_or_err)
                files.append(resolved_or_err)
            elif item.kind == UnderstandInputKind.URL:
                extra.append(f"[{item.id}] {item.url}")
            elif item.text:
                extra.append(f"[{item.id}] {item.text}")
        if extra:
            message = f"{prompt.rstrip()}\n\n" + "\n".join(extra)
    # A multi-turn session needs a saved chat; an explicit retain_chat does too.
    temporary = not (start_session or session_id or retain_chat)
    try:
        reply = await ask_via_ui(
            message, temporary=temporary, files=files, session_id=session_id,
            model=None if session_id else model, thinking=None if session_id else thinking,
        )
    except TaskApprovalBrowserUnavailable as error:
        return [TextContent(type="text", text=f"Error: {error}")]
    text = reply.text
    if (start_session or session_id) and reply.session_id:
        text += f"\n\nSession handle: {reply.session_id}"
    return [TextContent(type="text", text=text)]


_UI_RESEARCH_PREFIX = "ui-research:"


async def _research_via_ui_transport(query, model, thinking, operation_id, report_action, wait_seconds):
    """Deep Research over the real Gemini UI. The handle is `ui-research:<chat id>`."""
    from ..infrastructure.task_approval_browser import TaskApprovalBrowserUnavailable
    from ..infrastructure.ui_chat_browser import research_status, start_research

    if report_action is not None:
        return _reject_ask("report_action is not available over the UI transport. Set GEMINI_TRANSPORT=http.")
    try:
        if query.strip():
            chat = await start_research(query, model=model, thinking=thinking)
            handle = f"{_UI_RESEARCH_PREFIX}{chat}"
            if not wait_seconds:
                return [TextContent(type="text", text=f"Deep Research started. Operation handle: {handle}")]
        elif operation_id and operation_id.startswith(_UI_RESEARCH_PREFIX):
            chat, handle = operation_id[len(_UI_RESEARCH_PREFIX):], operation_id
        else:
            return _reject_ask("Pass a query to start Deep Research, or an operation_id from a previous start.")
        status = await research_status(chat, wait_seconds=wait_seconds)
    except TaskApprovalBrowserUnavailable as error:
        return [TextContent(type="text", text=f"Error: {error}")]
    head = f"Deep Research {status.state}. Operation handle: {handle}"
    return [TextContent(type="text", text=head if status.state != "finished" else f"{head}\n\n{status.text}")]


def register_lean_assist_tools(server: MCPServer) -> None:
    @server.tool(name="ask-gemini", annotations=MUTATES_REMOTE, structured_output=False)
    @domain_error_boundary("ask-gemini", logger)
    async def ask_gemini(
        prompt: str,
        inputs: Annotated[list[str | UnderstandInput], Field(max_length=MAX_UNDERSTAND_INPUTS)] | None = None,
        notebook_ids: list[str] | None = None,
        model: _LEAN_MODEL | None = None,
        thinking_level: _LEAN_THINKING | None = None,
        start_session: bool = False,
        session_id: str | None = None,
        retain_chat: bool | None = None,
        ctx: Context | None = None,
    ) -> list[TextContent]:
        """Chat, analyze images/files/URLs, run multi-turn sessions, or query Notebooks.

        Defaults to model="hydrogen" and thinking_level="medium". Pass `inputs`
        (up to 16 local file/image paths, URLs, or text snippets) for multimodal
        analysis. Pass `start_session=true` to start a multi-turn session, then
        use `session_id` on follow-ups. Chat waits for Gemini; Notebook Chat returns
        an operation handle. Chats auto-clean unless `retain_chat=true`.
        """
        cleaned_inputs = inputs or None
        in_session = start_session or session_id is not None
        if not prompt.strip():
            return _reject_ask("prompt must not be blank.")
        if notebook_ids and in_session:
            return _reject_ask("Choose only one of notebook_ids or a multi-turn session.")
        if notebook_ids and cleaned_inputs:
            return _reject_ask("inputs cannot be combined with notebook_ids.")
        if start_session and session_id is not None:
            return _reject_ask("Use start_session for a new session or session_id to continue.")
        if session_id is not None and (not session_id.strip() or model is not None or thinking_level is not None):
            return _reject_ask("Provide a nonblank session_id and inherit its model and thinking level.")

        resolved_model = "hydrogen" if model is None else model
        resolved_thinking = "medium" if thinking_level is None else thinking_level
        await report_tool_progress(ctx, 0.0, 1.0, "Sending ask-gemini request...")

        from .._cookie_profile import ui_transport
        if ui_transport():
            return await _ask_via_ui_transport(
                prompt, cleaned_inputs, notebook_ids, start_session, session_id, retain_chat,
                resolved_model, resolved_thinking,
            )

        if in_session:
            from ..tools.utils import MAX_IMAGE_ATTACHMENT_BYTES, validate_local_file_path

            session_message = prompt
            session_files: list[str] = []
            if cleaned_inputs:
                normalized = _normalize_understand_inputs(cleaned_inputs)
                extra_text: list[str] = []
                for item in normalized:
                    if item.kind == UnderstandInputKind.URL:
                        return _reject_ask("URL inputs require single-turn ask-gemini; omit start_session and session_id.")
                    if item.kind in {UnderstandInputKind.IMAGE, UnderstandInputKind.FILE}:
                        if not item.path:
                            return _reject_ask(f"Input {item.id} requires a local file path in multi-turn sessions.")
                        valid, resolved_or_err = validate_local_file_path(item.path, max_bytes=MAX_IMAGE_ATTACHMENT_BYTES)
                        if not valid:
                            return _reject_ask(resolved_or_err)
                        session_files.append(resolved_or_err)
                    elif item.text:
                        extra_text.append(f"[{item.id}] {item.text}")
                if extra_text:
                    session_message = f"{prompt.rstrip()}\n\n" + "\n".join(extra_text)
            response = await _assist_mod()._ask_session(
                session_message,
                session_id=session_id,
                model=resolved_model,
                thinking_level=resolved_thinking,
                retain_chat=retain_chat,
                delete_after_seconds=None,
                recover_only=False,
                files=tuple(session_files), compact=True,
            )
            await report_tool_progress(ctx, 1.0, 1.0, "Completed")
            return response

        if cleaned_inputs:
            understand_result = await _assist_mod()._understand_service.understand(
                UnderstandRequest(
                    task=prompt,
                    inputs=_normalize_understand_inputs(cleaned_inputs),
                    model=resolved_model,
                    thinking_level=resolved_thinking,
                    cleanup_source="gemini_understand",
                    retain_chat=bool(retain_chat),
                )
            )
            await report_tool_progress(ctx, 1.0, 1.0, "Completed")
            return _render_understand_response(understand_result, compact=True)

        if notebook_ids:
            response = await _assist_mod()._ask_notebook(
                prompt,
                model=resolved_model,
                thinking_level=resolved_thinking,
                notebook_ids=notebook_ids,
                retain_chat=bool(retain_chat),
                delete_after_seconds=None,
                operation_id=None,
            )
            await report_tool_progress(ctx, 1.0, 1.0, "Completed")
            return response

        response = await _assist_mod()._ask_text(
            prompt, model=resolved_model, thinking_level=resolved_thinking, retain_chat=bool(retain_chat),
            compact=True,
        )
        await report_tool_progress(ctx, 1.0, 1.0, "Completed")
        return response

    from ..services.operations import MAX_RESULT_WAIT_SECONDS

    @server.tool(name="run-research", annotations=DESTRUCTIVE_REMOTE, structured_output=False)
    async def run_research(
        query: str = "",
        model: _LEAN_MODEL = "hydrogen",
        thinking_level: _LEAN_THINKING = "medium",
        operation_id: str | None = None,
        report_action: Literal[
            "list_actions", "webpage", "infographic", "quiz", "flashcards", "audio_overview", "custom_app",
        ] | None = None,
        output_dir: str = "generated_media/research_artifacts",
        wait_seconds: Annotated[int, Field(ge=0, le=MAX_RESULT_WAIT_SECONDS)] = 0,
        retain_chat: bool = False,
        ctx: Context | None = None,
    ) -> list[TextContent]:
        """Start Deep Research and wait for the report (or derive artifacts from operation_id).

        Pass `query` to start Deep Research and get its operation handle.
        Use `wait_seconds` to observe this operation or resume via `get-operation`.
        Pass `operation_id` + `report_action` (with blank query) to list or create derivatives.
        """
        from .._cookie_profile import ui_transport
        if ui_transport():
            return await _research_via_ui_transport(query, model, thinking_level, operation_id, report_action, wait_seconds)
        if report_action is not None:
            if query.strip() or retain_chat:
                return _reject_ask(
                    "When report_action is set, pass operation_id of a completed research job and omit query."
                )
            if operation_id is None or not operation_id.strip():
                return _reject_ask("report_action requires the operation_id of a completed research job.")
            return await _assist_mod()._handle_research_report_action(
                operation_id=operation_id.strip(),
                report_action=report_action,
                output_dir=output_dir,
            )
        if output_dir != "generated_media/research_artifacts":
            return _reject_ask("output_dir only applies when report_action is set.")
        started = await _start_research(ResearchRequest(
            query=query, model=model, thinking_level=thinking_level, retain_chat=retain_chat,
            operation_id=operation_id,
        ), background=True)
        data = started.data
        handle = data.operation_id if data is not None else None
        if not started.ok or data is None:
            text = domain_failure_text(started)
            if handle and data is not None:
                text += f"\nOperation {handle}: {data.state.value}."
            return domain_text(started, text, use_result_data=True)
        if wait_seconds > 0 and handle:
            from ..tools.operations import _present, _service

            service = _service()
            store = getattr(service, "store", None)
            if store is not None and store.get(handle) is not None:
                progress_cb = make_progress_callback(ctx)
                waited = await (
                    service.get_result(handle, wait_seconds=wait_seconds, on_progress=progress_cb)
                    if progress_cb is not None
                    else service.get_result(handle, wait_seconds=wait_seconds)
                )
                return _present(waited, include_text=True, compact=True)
        text = f"Operation {handle}: {data.state.value}." if handle else f"Deep Research: {data.state.value}."
        return domain_text(started, text, use_result_data=True)

__all__ = ['register_lean_assist_tools']
