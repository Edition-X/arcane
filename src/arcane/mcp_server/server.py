"""MCP server exposing all Arcane tools for coding agents."""

from __future__ import annotations

import inspect
import json
import logging
import os
import time
import uuid
from collections.abc import Callable
from typing import Any

import anyio
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    GetPromptRequestParams,
    GetPromptResult,
    ListPromptsResult,
    ListResourcesResult,
    ListResourceTemplatesResult,
    ListToolsResult,
    PaginatedRequestParams,
    Prompt,
    PromptArgument,
    PromptMessage,
    ReadResourceRequestParams,
    ReadResourceResult,
    ResourceTemplate,
    TextContent,
    TextResourceContents,
    Tool,
    ToolAnnotations,
)

from arcane import __version__
from arcane.domain.enums import RelationType
from arcane.domain.scope import READ_SCOPES, WIDEN_BELOW, slugify
from arcane.infra.config import ConfigError
from arcane.mcp_server.prompts import (
    PROMPTS,
    build_catchup_prompt,
    build_journey_prompt,
    build_recall_prompt,
)
from arcane.mcp_server.resources import RESOURCE_TEMPLATE_URI, _parse_project_from_uri
from arcane.mcp_server.schemas import memory_save_schema
from arcane.mcp_server.tools.artifact_tools import handle_artifact_details, handle_artifact_search
from arcane.mcp_server.tools.content_tools import handle_draft_adr, handle_draft_blog
from arcane.mcp_server.tools.ingestion_tools import (
    handle_analyze,
    handle_ingest_gha,
    handle_ingest_git,
    handle_ingest_linear,
)
from arcane.mcp_server.tools.intelligence_tools import handle_insights, handle_insights_ack
from arcane.mcp_server.tools.journey_tools import (
    handle_journey_abandon,
    handle_journey_complete,
    handle_journey_delete,
    handle_journey_list,
    handle_journey_show,
    handle_journey_start,
    handle_journey_update,
)
from arcane.mcp_server.tools.memory_tools import (
    CONTEXT_DESCRIPTION,
    SAVE_DESCRIPTION,
    SEARCH_DESCRIPTION,
    handle_context,
    handle_delete,
    handle_details,
    handle_save,
    handle_search,
    handle_update,
)
from arcane.mcp_server.tools.plugin_tools import handle_plugins
from arcane.mcp_server.tools.relationship_tools import handle_link, handle_trace
from arcane.mcp_server.usage import RECORDED_TOOLS, record_tool_call
from arcane.plugins.registry import plugins_for
from arcane.services.container import ServiceContainer, create_container, start_embedding_backend
from arcane.services.journey import JourneyService
from arcane.services.memory import MemoryService

logger = logging.getLogger(__name__)

# The `scope` argument as agents read it, shared by the memory_search and
# memory_context schemas.
READ_SCOPE_DESCRIPTION = (
    "project: this project only. org: org-level memories only. global: global memories only. "
    "all: every project in every org, and it ignores include_global=false. "
    f"Omit for the project + org + global chain, widened to the org's other projects when the project has "
    f"fewer than {WIDEN_BELOW} matches."
)

# Tools advertised by default. Everything else ("full" profile only) was
# called fewer than ten times across every harness and all time, per usage
# data reviewed for the "Tool profiles: core by default" decision.
CORE_TOOLS = frozenset(
    {
        "memory_save",
        "memory_search",
        "memory_context",
        "memory_details",
        "memory_update",
        "journey_start",
        "journey_update",
        "journey_complete",
        "journey_abandon",
        "journey_list",
        "journey_show",
        "artifact_search",
        "insights",
    }
)

# Tools that only read the store, advertised with readOnlyHint. Claude Code's
# plan mode ignores permission allow rules for MCP tools and runs only tools
# marked read-only, so an unmarked lookup asks for approval on every call.
# A tool belongs here only if no code path it runs changes stored memories,
# journeys, artifacts, insights or links; the usage log the server writes for
# every lookup (usage.py) is not stored data. Leave out anything unsure.
READ_ONLY_TOOLS = frozenset(
    {
        "memory_search",
        "memory_context",
        "memory_details",
        "journey_list",
        "journey_show",
        "artifact_search",
        "artifact_details",
        "insights",
        "trace",
    }
)


def _tool_profile() -> str:
    """Read the active tool profile from the environment at call time.

    Read on each call (not cached at import) so tests can toggle it with
    monkeypatch.setenv/delenv without recreating the server.
    """
    value = os.environ.get("ARCANE_TOOL_PROFILE", "core").strip().lower()
    return value if value in {"core", "full"} else "core"


def _create_server(container: ServiceContainer) -> Server:
    """Create and configure the MCP server with all tools."""
    mem_svc = MemoryService(container)
    journey_svc = JourneyService(container)
    # One stdio server is one agent session; lookups are grouped by it.
    session_id = str(uuid.uuid4())

    def _client_name(ctx: ServerRequestContext[Any]) -> str | None:
        """Best-effort slug of the connecting MCP client's name (e.g. "claude-code").

        Clients on the 2026-07-28 protocol may send no client info at all, so
        any attribute along the path may be missing.
        """
        try:
            params = ctx.session.client_params
            name = params.client_info.name if params and params.client_info else None
        except AttributeError:
            return None
        return slugify(name) if name else None

    def _tool_definitions() -> list[Tool]:
        all_tools = [
            # ── Memory tools (backward-compatible) ──
            Tool(
                name="memory_save",
                description=SAVE_DESCRIPTION,
                input_schema=memory_save_schema(),
            ),
            Tool(
                name="memory_search",
                description=SEARCH_DESCRIPTION,
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "limit": {"type": "integer", "default": 5},
                        "project": {"type": "string"},
                        "org": {"type": "string", "description": "Org slug. Omit to auto-detect from the git remote."},
                        "scope": {
                            "type": "string",
                            "enum": list(READ_SCOPES),
                            "description": READ_SCOPE_DESCRIPTION,
                        },
                        "include_org": {"type": "boolean", "default": True},
                        "include_global": {"type": "boolean", "default": True},
                        "detail": {
                            "type": "string",
                            "enum": ["minimal", "standard", "full"],
                            "default": "standard",
                            "description": (
                                "minimal: id, title, category, score. "
                                "standard: adds what, tags, project, date, has_details. "
                                "full: adds why and impact."
                            ),
                        },
                    },
                    "required": ["query"],
                },
            ),
            Tool(
                name="memory_context",
                description=CONTEXT_DESCRIPTION,
                input_schema={
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "limit": {"type": "integer", "default": 10},
                        "detail": {
                            "type": "string",
                            "enum": ["minimal", "standard", "full"],
                            "default": "standard",
                            "description": (
                                "Level of detail per memory. "
                                "minimal=title+category (~500 tokens), "
                                "standard=+tags+what (default), "
                                "full=all fields."
                            ),
                        },
                        "query": {
                            "type": "string",
                            "description": (
                                "Optional topic query. When provided, returns semantically relevant "
                                "memories for this topic instead of most-recent."
                            ),
                        },
                        "org": {"type": "string", "description": "Org slug. Omit to auto-detect from the git remote."},
                        "scope": {
                            "type": "string",
                            "enum": list(READ_SCOPES),
                            "description": READ_SCOPE_DESCRIPTION,
                        },
                        "include_org": {"type": "boolean", "default": True},
                        "include_global": {"type": "boolean", "default": True},
                    },
                },
            ),
            Tool(
                name="memory_details",
                description=(
                    "Get the whole record of a memory by ID or prefix: what, why, impact, related_files, "
                    "journeys, supersedes and superseded_by, provenance and the details body. "
                    "Works when the memory has no details body (`has_details` false, `body` empty)."
                ),
                input_schema={
                    "type": "object",
                    "properties": {"memory_id": {"type": "string"}},
                    "required": ["memory_id"],
                },
            ),
            Tool(
                name="memory_update",
                description=(
                    "Update an existing memory in place — what, why, impact, tags, revisit_when, or appended "
                    "details. Prefer this over memory_save when a near_duplicate warning points "
                    "at an existing memory. Changing why or details returns warnings for what "
                    "a decision still lacks."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "memory_id": {"type": "string", "description": "Memory ID or prefix."},
                        "what": {"type": "string"},
                        "why": {"type": "string"},
                        "impact": {"type": "string"},
                        "tags": {"type": "array", "items": {"type": "string"}},
                        "details_append": {"type": "string", "description": "Text appended to details."},
                        "supersedes": {
                            "type": "string",
                            "description": "ID or prefix of an earlier memory this one replaces.",
                        },
                        "revisit_when": {
                            "type": "string",
                            "description": "YYYY-MM-DD: memory_context lists it from then on. Empty string clears.",
                        },
                    },
                    "required": ["memory_id"],
                },
            ),
            Tool(
                name="memory_delete",
                description="Delete a memory by ID or prefix.",
                input_schema={
                    "type": "object",
                    "properties": {"memory_id": {"type": "string"}},
                    "required": ["memory_id"],
                },
            ),
            # ── Journey tools ──
            Tool(
                name="journey_start",
                description="Start tracking a decision journey.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "project": {"type": "string"},
                        "linear_issue_id": {"type": "string"},
                    },
                    "required": ["title"],
                },
            ),
            Tool(
                name="journey_update",
                description="Update an active journey with new context.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "journey_id": {"type": "string"},
                        "summary": {"type": "string"},
                    },
                    "required": ["journey_id"],
                },
            ),
            Tool(
                name="journey_complete",
                description="Mark a journey as completed with a summary.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "journey_id": {"type": "string"},
                        "summary": {"type": "string"},
                    },
                    "required": ["journey_id"],
                },
            ),
            Tool(
                name="journey_abandon",
                description="Mark a journey as abandoned (dead end, superseded, or test junk).",
                input_schema={
                    "type": "object",
                    "properties": {
                        "journey_id": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["journey_id"],
                },
            ),
            Tool(
                name="journey_delete",
                description="Delete a journey and its relationships. Linked memories survive.",
                input_schema={
                    "type": "object",
                    "properties": {"journey_id": {"type": "string"}},
                    "required": ["journey_id"],
                },
            ),
            Tool(
                name="journey_list",
                description="List decision journeys.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "status": {"type": "string", "enum": ["active", "completed", "abandoned"]},
                        "limit": {"type": "integer", "default": 10},
                    },
                },
            ),
            Tool(
                name="journey_show",
                description=(
                    "Get full details for a journey — title, status, summary, append-only event history, and "
                    "all linked memories and artifacts. Use instead of trace + memory_details loops."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "journey_id": {"type": "string", "description": "Journey ID or prefix."},
                    },
                    "required": ["journey_id"],
                },
            ),
            # ── Artifact tools ──
            Tool(
                name="artifact_search",
                description="Search ingested artifact titles, external IDs, and raw content.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "project": {"type": "string"},
                        "artifact_type": {"type": "string"},
                        "limit": {"type": "integer", "default": 10},
                    },
                    "required": ["query"],
                },
            ),
            Tool(
                name="artifact_details",
                description="Get full ingested artifact data by ID or prefix.",
                input_schema={
                    "type": "object",
                    "properties": {"artifact_id": {"type": "string"}},
                    "required": ["artifact_id"],
                },
            ),
            # ── Relationship tools ──
            Tool(
                name="link",
                description="Create a relationship between two entities.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "source_type": {"type": "string", "enum": ["memory", "journey", "artifact"]},
                        "source_id": {"type": "string"},
                        "target_type": {"type": "string", "enum": ["memory", "journey", "artifact"]},
                        "target_id": {"type": "string"},
                        "relation": {"type": "string", "enum": [r.value for r in RelationType]},
                    },
                    "required": ["source_type", "source_id", "target_type", "target_id", "relation"],
                },
            ),
            Tool(
                name="trace",
                description="Walk the relationship graph from an entity.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "entity_type": {"type": "string", "enum": ["memory", "journey", "artifact"]},
                        "entity_id": {"type": "string"},
                        "max_depth": {"type": "integer", "default": 5},
                    },
                    "required": ["entity_type", "entity_id"],
                },
            ),
            # ── Intelligence tools ──
            Tool(
                name="insights",
                description="Get recent unacknowledged insights for a project.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "limit": {"type": "integer", "default": 10},
                    },
                },
            ),
            Tool(
                name="insights_ack",
                description="Acknowledge an insight.",
                input_schema={
                    "type": "object",
                    "properties": {"insight_id": {"type": "string"}},
                    "required": ["insight_id"],
                },
            ),
            # ── Ingestion tools ──
            Tool(
                name="ingest_git",
                description="Ingest commits from a git repository as artifacts.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "project": {"type": "string"},
                        "repo_path": {"type": "string", "description": "Path to git repo."},
                        "max_count": {"type": "integer", "default": 100},
                        "journey_id": {"type": "string"},
                    },
                },
            ),
            Tool(
                name="ingest_gha",
                description="Ingest CI runs from GitHub Actions.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "owner": {"type": "string"},
                        "repo": {"type": "string"},
                        "project": {"type": "string"},
                        "journey_id": {"type": "string"},
                    },
                    "required": ["owner", "repo"],
                },
            ),
            Tool(
                name="ingest_linear",
                description="Ingest tickets from Linear.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "team_id": {"type": "string"},
                        "project": {"type": "string"},
                        "journey_id": {"type": "string"},
                    },
                    "required": ["team_id"],
                },
            ),
            # ── Analysis tools ──
            Tool(
                name="analyze",
                description=(
                    "Run an installed intelligence analysis plugin. "
                    "Use plugins to discover names and constructor options."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "plugin_name": {"type": "string", "enum": sorted(plugins_for("intelligence"))},
                        "project": {"type": "string"},
                    },
                    "required": ["plugin_name"],
                },
            ),
            Tool(
                name="plugins",
                description=(
                    "List installed ingestion, intelligence and content plugins with constructor options. "
                    "Omit plugin_name to list; provide kind and plugin_name to run one. "
                    "Pass constructor settings in options, and content generation input in context."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": ["ingestion", "intelligence", "content"]},
                        "plugin_name": {"type": "string"},
                        "options": {"type": "object", "description": "Plugin constructor keyword arguments."},
                        "context": {"type": "object", "description": "Content plugin generation context."},
                        "project": {"type": "string"},
                        "journey_id": {"type": "string"},
                    },
                },
            ),
            # ── Content tools ──
            Tool(
                name="draft_blog",
                description="Generate a structured blog brief from a journey.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "journey_id": {"type": "string"},
                        "project": {"type": "string"},
                    },
                },
            ),
            Tool(
                name="draft_adr",
                description="Generate a structured ADR from a decision memory.",
                input_schema={
                    "type": "object",
                    "properties": {"memory_id": {"type": "string"}},
                    "required": ["memory_id"],
                },
            ),
        ]
        read_only = ToolAnnotations(read_only_hint=True)
        return [
            tool.model_copy(update={"annotations": read_only}) if tool.name in READ_ONLY_TOOLS else tool
            for tool in all_tools
        ]

    all_tools = _tool_definitions()
    # SDK v2's low-level server no longer checks arguments against inputSchema,
    # so enums and bounds are enforced here, before any handler runs.
    validators = {tool.name: Draft202012Validator(tool.input_schema) for tool in all_tools}

    def _schema_error(name: str, args: dict[str, Any]) -> str | None:
        validator = validators.get(name)
        error = best_match(validator.iter_errors(args)) if validator else None
        return f"Input validation error: {error.message}" if error else None

    async def on_list_tools(ctx: ServerRequestContext[Any], params: PaginatedRequestParams | None) -> ListToolsResult:
        if _tool_profile() == "core":
            return ListToolsResult(tools=[tool for tool in all_tools if tool.name in CORE_TOOLS])
        return ListToolsResult(tools=all_tools)

    # Tool name → (handler, first positional argument). Every handler is a
    # synchronous function called as handler(target, **arguments).
    handlers: dict[str, tuple[Callable[..., str], Any]] = {
        "memory_save": (handle_save, mem_svc),
        "memory_search": (handle_search, mem_svc),
        "memory_context": (handle_context, mem_svc),
        "memory_details": (handle_details, mem_svc),
        "memory_update": (handle_update, mem_svc),
        "memory_delete": (handle_delete, mem_svc),
        "journey_start": (handle_journey_start, journey_svc),
        "journey_update": (handle_journey_update, journey_svc),
        "journey_complete": (handle_journey_complete, journey_svc),
        "journey_abandon": (handle_journey_abandon, journey_svc),
        "journey_delete": (handle_journey_delete, journey_svc),
        "journey_list": (handle_journey_list, journey_svc),
        "journey_show": (handle_journey_show, container),
        "artifact_search": (handle_artifact_search, container),
        "artifact_details": (handle_artifact_details, container),
        "ingest_git": (handle_ingest_git, container),
        "ingest_gha": (handle_ingest_gha, container),
        "ingest_linear": (handle_ingest_linear, container),
        "analyze": (handle_analyze, container),
        "plugins": (handle_plugins, container),
        "link": (handle_link, container),
        "trace": (handle_trace, container),
        "insights": (handle_insights, container),
        "insights_ack": (handle_insights_ack, container),
        "draft_blog": (handle_draft_blog, container),
        "draft_adr": (handle_draft_adr, container),
    }

    async def on_call_tool(ctx: ServerRequestContext[Any], params: CallToolRequestParams) -> CallToolResult:
        name = params.name
        args: dict[str, Any] = dict(params.arguments or {})
        client = _client_name(ctx)
        schema_error = _schema_error(name, args)
        if name == "memory_save":
            # Stamp the connecting client as the source unless the caller set one.
            args = {**args, "source": args.get("source") or client}
            # Out-of-band: where the call came from, never taken from the agent's arguments.
            args["caller"] = {"meta": params.meta}

        spec = handlers.get(name)
        is_error = False
        started = time.monotonic()
        if spec and _tool_profile() == "core" and name not in CORE_TOOLS:
            logger.warning("Tool '%s' requested outside the core profile", name)
            result = json.dumps(
                {"error": f"Tool '{name}' is not enabled. Start the server with ARCANE_TOOL_PROFILE=full to use it."}
            )
            is_error = True
        elif spec and schema_error:
            result = json.dumps({"error": schema_error})
            is_error = True
        elif spec:
            handler, target = spec
            try:
                # Reject arguments the handler does not take with a message the
                # agent can act on, instead of a TypeError reported as an
                # internal error.
                inspect.signature(handler).bind(target, **args)
            except TypeError as exc:
                result = json.dumps({"error": f"Invalid arguments for tool '{name}': {exc}"})
                is_error = True
            else:
                try:
                    # Handlers are synchronous (SQLite + subprocess work). Run them
                    # in a worker thread so the asyncio event loop is never blocked.
                    result = await anyio.to_thread.run_sync(lambda: handler(target, **args))
                except Exception:
                    logger.error("Tool '%s' failed", name, exc_info=True)
                    result = json.dumps({"error": f"Internal error in tool '{name}'. Check server logs."})
                    is_error = True
        else:
            logger.warning("Unknown MCP tool requested: %s", name)
            result = json.dumps({"error": f"Unknown tool: {name}"})
            is_error = True

        # Detect logical errors returned as {"error": "..."} JSON payloads
        if not is_error:
            try:
                data = json.loads(result)
                if isinstance(data, dict) and "error" in data:
                    is_error = True
            except (json.JSONDecodeError, TypeError):
                pass

        if name in RECORDED_TOOLS:
            await _record(name, args, result, is_error, started, client)

        return CallToolResult(content=[TextContent(type="text", text=result)], is_error=is_error)

    async def _record(
        tool: str, args: dict[str, Any], result: str, is_error: bool, started: float, client: str | None
    ) -> None:
        duration_ms = int((time.monotonic() - started) * 1000)
        await anyio.to_thread.run_sync(
            lambda: record_tool_call(
                container,
                session_id=session_id,
                client=client,
                tool=tool,
                arguments=args,
                result_text=result,
                is_error=is_error,
                duration_ms=duration_ms,
            )
        )

    async def on_list_resource_templates(
        ctx: ServerRequestContext[Any], params: PaginatedRequestParams | None
    ) -> ListResourceTemplatesResult:
        return ListResourceTemplatesResult(
            resource_templates=[
                ResourceTemplate(
                    uri_template=RESOURCE_TEMPLATE_URI,
                    name="Project memory context",
                    description=(
                        "Recent memories and decisions for a project. Pre-fetched by MCP hosts at session start."
                    ),
                    mime_type="application/json",
                )
            ]
        )

    async def on_list_resources(
        ctx: ServerRequestContext[Any], params: PaginatedRequestParams | None
    ) -> ListResourcesResult:
        """Arcane exposes dynamic project context through resource templates."""
        return ListResourcesResult(resources=[])

    async def on_read_resource(ctx: ServerRequestContext[Any], params: ReadResourceRequestParams) -> ReadResourceResult:
        uri = str(params.uri)
        project = _parse_project_from_uri(uri)
        started = time.monotonic()
        text = await anyio.to_thread.run_sync(lambda: handle_context(mem_svc, project=project, detail="standard"))
        await _record("resource_context", {"project": project}, text, False, started, _client_name(ctx))
        return ReadResourceResult(contents=[TextResourceContents(uri=uri, mime_type="application/json", text=text)])

    async def on_list_prompts(
        ctx: ServerRequestContext[Any], params: PaginatedRequestParams | None
    ) -> ListPromptsResult:
        prompts = [
            Prompt(
                name=p["name"],
                description=p["description"],
                arguments=[
                    PromptArgument(
                        name=a["name"],
                        description=a["description"],
                        required=a.get("required", False),
                    )
                    for a in p.get("arguments", [])
                ],
            )
            for p in PROMPTS
        ]
        return ListPromptsResult(prompts=prompts)

    async def on_get_prompt(ctx: ServerRequestContext[Any], params: GetPromptRequestParams) -> GetPromptResult:
        name = params.name
        args = dict(params.arguments or {})
        builders = {
            "recall": build_recall_prompt,
            "catchup": build_catchup_prompt,
            "journey": build_journey_prompt,
        }
        builder = builders.get(name)
        if builder is None:
            return GetPromptResult(
                description=f"Unknown prompt: {name}",
                messages=[
                    PromptMessage(
                        role="user",
                        content=TextContent(type="text", text=f"Unknown prompt: {name}"),
                    )
                ],
            )
        try:
            raw = await anyio.to_thread.run_sync(lambda: builder(args))
        except Exception:
            logger.error("Prompt '%s' builder failed", name, exc_info=True)
            return GetPromptResult(
                description=f"Error building prompt: {name}",
                messages=[
                    PromptMessage(
                        role="user",
                        content=TextContent(type="text", text=f"Error building prompt '{name}'."),
                    )
                ],
            )
        messages = [
            PromptMessage(
                role=m["role"],
                content=TextContent(type="text", text=m["content"]["text"]),
            )
            for m in raw["messages"]
        ]
        return GetPromptResult(description=raw.get("description", ""), messages=messages)

    return Server(
        "arcane",
        version=__version__,
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
        on_list_resources=on_list_resources,
        on_list_resource_templates=on_list_resource_templates,
        on_read_resource=on_read_resource,
        on_list_prompts=on_list_prompts,
        on_get_prompt=on_get_prompt,
    )


async def run_server() -> None:
    """Run the MCP server with stdio transport."""
    try:
        container = create_container()
    except ConfigError as exc:
        # The client only sees that the server died, so the reason has to be
        # one readable line on stderr rather than a traceback.
        logger.error("Arcane cannot start: %s", exc)
        raise SystemExit(1) from exc
    start_embedding_backend(container.config)
    try:
        container.retrieval_repo.prune(container.config.usage.retention_days)
    except Exception:
        logger.warning("Could not prune old usage records", exc_info=True)
    try:
        server = _create_server(container)
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())
    finally:
        container.close()
