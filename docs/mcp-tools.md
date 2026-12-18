# MCP Tools Reference

Arcane exposes 26 tools, 1 resource template, and 3 prompts to MCP-compatible agents. 13 are in the default `core` tool profile; the rest require `ARCANE_TOOL_PROFILE=full` (see `ARCANE_TOOL_PROFILE` in the environment variable table).

These lookups carry the MCP `readOnlyHint` annotation: `memory_search`, `memory_context`, `memory_details`, `journey_list`, `journey_show`, `artifact_search`, `artifact_details`, `insights` and `trace`. Clients that gate tools by it, such as Claude Code's plan mode, run them without asking. Every tool that saves, changes or deletes stored data carries no annotation and still asks.

A call with an argument the tool does not accept returns an `Invalid arguments for tool '<name>'` error naming the argument.

---

## Memory tools

### `memory_save`

**Profile:** `core`

Save a memory for future sessions. Call this before ending any session where you made changes, fixed bugs, made decisions, or learned something.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `title` | string | yes | Short title, max 60 characters |
| `what` | string | yes | 1–2 sentences — the essence of the memory |
| `why` | string | no | The reasoning: why this was chosen. "User asked for X" says who, not why |
| `impact` | string | no | What changed or what it affects |
| `tags` | array of strings | no | 2–5 relevant tags |
| `category` | string | no | One of: `decision`, `bug`, `pattern`, `learning`, `context`, `poc`, `milestone` |
| `related_files` | array of strings | no | File paths relevant to this memory |
| `details` | string | no | Full context — options considered, tradeoffs, follow-up. A decision's alternatives go here |
| `project` | string | no | Project name (defaults to current directory name). Worktree-style variants of the current repo (`<repo>-<suffix>`) collapse to `<repo>`. |
| `journey_id` | string | no | Journey ID or unambiguous prefix to link this memory to. An unknown or ambiguous ID adds a `journey_not_found`/`journey_not_linked` warning and saves the memory unlinked. |
| `supersedes` | string | no | ID or unambiguous prefix of an earlier memory this one replaces (a reversed decision, a newer fix). Search then marks the old one `superseded_by` and ranks it lower; context leaves it out. A bad reference adds a `supersedes_not_found`/`supersedes_not_linked` warning and saves unlinked. |
| `ttl_days` | integer | no | Days until this memory expires from search results. Omit for permanent memories. |
| `confidence` | number | no | Confidence in accuracy 0.0–1.0. Omit if not applicable. |
| `revisit_when` | string | no | A real date as `YYYY-MM-DD`. From that day on, `memory_context` lists the memory in its `revisit` block until it is replaced or expires. A bad date is an error. |

A `decision` that records too little reasoning saves anyway and adds a warning for each gap: `no_why` (empty why), `why_only_says_who_asked` (why names who asked, no reason after it), `no_options` (details names no alternatives). A `decision` or `bug` with no details gets `no_details`, and a decision then gets no `no_options`. Each warning names `memory_update` as the fix.

**Prior decisions.** Saving a `decision` that names `related_files` adds `prior_decisions` to the reply: up to 5 current and up to 3 replaced decisions of the same project that name one of the same files, newest first. The memory just saved and any it replaces through `supersedes` are left out. Two paths name the same file when they are equal or one ends with `/` plus the other, so an absolute path from another checkout matches a repo-relative one. Each entry has `id`, `title`, `date`, `shared_files`, `superseded_by` (replaced ones only) and `options`, about 300 characters from the details sections headed "Options considered", "Options", "Rejected", "Rejected options" or "Alternatives", joined in order, a later one led by its heading (left out when there is none). It also comes back when the save updates a same-titled memory. It is left out when empty and never blocks or changes the save. `arcane save` prints it too.

**Categories:**

| Category | Use for |
|---|---|
| `decision` | Architectural or design decisions — include tradeoffs in `details` |
| `bug` | Bugs you fixed — root cause, fix, and how to recognise it |
| `pattern` | Reusable patterns or best practices |
| `learning` | Things you discovered or figured out |
| `context` | Background knowledge about a project or system |
| `poc` | Proof-of-concept or spike findings |
| `milestone` | Significant work shipped |

**In `details`, prefer this structure:** Context, Options considered, Decision, Tradeoffs, Follow-up.

**Recorded automatically.** The server stores where each save came from, with no parameters from you: `commit_sha`, `branch` and `dirty` (tracked files differ from HEAD; untracked files do not count) of the working directory, and `session_id` and `thread_id` of the agent session. Limits:

- The commit, branch and dirty flag are stored only when the memory belongs to the working directory's own project. A save with another `project`, or with `scope` `org` or `global`, keeps the session and thread ids and no commit.
- A folder that is not a git repo stores no commit, branch or dirty flag. A detached HEAD stores the commit and no branch.
- `session_id` comes from the call's `_meta` (Codex) or from `CLAUDE_CODE_SESSION_ID` (Claude Code). The environment is read when the server starts, so after `/clear` or a resume in Claude Code it is still the session that started the server. `thread_id` is `T3CODE_THREAD_ID` when T3 Code set it, else the client's own `threadId`. A client that sends neither stores nothing.
- A same-titled save that updates an existing memory replaces its provenance with the new save's.

---

### `memory_search`

**Profile:** `core`

Search memories using keyword and vector search. Call at session start and whenever the user's request relates to a topic with prior context.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `query` | string | yes | Search query (natural language or keywords) |
| `limit` | integer | no | Number of results to return (default: 5) |
| `project` | string | no | Restrict search to a specific project. Worktree-style variants of the current repo (`<repo>-<suffix>`) collapse to `<repo>`. An empty string means no project, so a search without `scope` reads every project of the org. |
| `org` | string | no | Org slug, lowercased before use. Omit to detect it from the git remote. |
| `include_org` | boolean | no | Include org-level memories (default: true). `false` also turns automatic widening off. |
| `include_global` | boolean | no | Include global memories (default: true). `scope="all"` ignores it and reads every memory. |
| `scope` | string | no | `project`, `org` (org-level memories only), `global` or `all` (every project in every org). Omit for automatic widening, below. |
| `detail` | string | no | Level of detail per hit — see below |

**`detail` levels:**

| Level | Fields returned |
|---|---|
| `minimal` | `id`, `title`, `category`, `score`, `project`, `org`, `scope_match` |
| `standard` | `id`, `title`, `category`, `score`, `what`, `tags`, `related_files`, `project`, `org`, `scope_match`, `date`, `has_details` |
| `full` | `id`, `title`, `what`, `why`, `impact`, `category`, `tags`, `related_files`, `project`, `org`, `scope_match`, `created_at`, `score`, `has_details`, `ttl_days`, `confidence` |

`standard` and `full` hits also carry `revisit_when` when the memory has one.

**Widening.** When the current project has fewer than 3 memories matching the query's key words, a search without `scope` also reads the org's other projects, and ranks all hits by relevance; the project's own hits win only near-ties, unless one of them holds every key word of the query and the other hit does not. It never crosses into another org on its own. `scope_match` says where a hit came from: `project`, `org`, `global`, `other_project` or `other_org`. An explicit `scope` of `project`, `org` or `global` never widens, and neither does `include_org=false`.

**Empty result.** A search that matches nothing and was not `scope="all"` replies `{"results": [], "message": "..."}` instead of `[]`. The message says what was searched (the project, the org's projects, or global memories, as the service settled on) and names `scope="all"` as the wider option, which is how an agent learns it exists. A search that finds something, and any `scope="all"` search, replies with a plain list of hits.

Default is `standard`, which omits `why`/`impact` to keep results small — call `memory_details` for the whole record of a specific hit. `related_files` is listed at `standard` and `full` when the memory has any, and left out when it has none. Use `full` if your integration already depends on the previous shape.

Search reads the whole memory, `memory_details` body included: words that appear only in a memory's details find it. A match in the title, `what`, `why`, `impact` or tags outranks the same match in details (the details column has a quarter of their weight in the keyword ranking).

A memory's `related_files` are searched too, at the weight of the other fields: a file path in the query, such as `src/arcane/infra/db/schema.py`, finds the memories that name it. The query's path stays one term, and a hit needs every part of it in order, so `schema.py` alone also matches, but `db/schema.py` does not match `infra/schema.py` by keyword.

Every search runs both backends. The keyword search always runs; the query is also embedded once and its nearest vectors are merged with the keyword hits by score. Embedding a query takes about 10 ms with a local Ollama. If the provider is `none`, down, or slower than 2 seconds, the search returns keyword results and no error, and skips the provider for the next 30 seconds so a hung server costs one wait, not one per search. A query too long for the embedding model also gets keyword results only, with the warning `Query too long to embed` in the server log; that does not pause the provider, so the next query is embedded as usual.

At every level, a memory that a newer one replaced carries `superseded_by` (`id`, `title`, `date`) and its score is halved, so it stays findable as history but ranks below current answers. It also earns no whole-query bonus (the one for holding every key word of the query), even when it holds them all.

---

### `memory_context`

**Profile:** `core`

Get memory context for the current project. Call at session start to load prior decisions, bugs, and context.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `project` | string | no | Project name (defaults to current directory name). Worktree-style variants of the current repo (`<repo>-<suffix>`) collapse to `<repo>`. |
| `limit` | integer | no | Number of memories to return (default: 10) |
| `detail` | string | no | Level of detail per memory — see below |
| `query` | string | no | Topic to rank by instead of recency |
| `org` | string | no | Org slug, lowercased before use. |
| `scope` | string | no | Same values and meaning as on `memory_search`. |
| `include_org` | boolean | no | Same as on `memory_search`. |
| `include_global` | boolean | no | Same as on `memory_search`. |

**`detail` levels:**

| Level | Fields returned | Approx tokens (10 memories) |
|---|---|---|
| `minimal` | `id`, `title`, `category`, `project`, `org`, `scope_match` | ~600 |
| `standard` | `id`, `title`, `category`, `tags`, `date`, `what`, `project`, `org`, `scope_match` | ~1 600 |
| `full` | All fields including `why` and `impact` | ~3 100 |

Context widens like search: with a query, when fewer than 3 of the project's memories match; without one, when the project holds fewer than 3 memories. The `scope` block of the reply then reads `{"org", "project", "reach": "org", "widened": true}`; otherwise `reach` is `layers` and `widened` is `false`. `scope="all"` reports `reach: "all"`.

Default is `standard`. Use `minimal` when token budget is tight; use `full` when you need the complete picture for a small result set.

When `detail` is not `minimal` and a project resolves, the response also includes a
`stale_journeys` field: up to 5 active journeys idle for more than 14 days, each with
`id`, `title`, and `last_update` (the journey's last `updated_at` date). The `message`
field gains a one-line prompt to call `journey_complete` or `journey_abandon` on them.
The key is omitted entirely when no journeys are stale.

When any current memory in the scope the call reads (settled as for a call with no `query`, so a query never widens it) has a `revisit_when` date of today or earlier, the response starts with a `revisit` block: up to 5 entries of `id`, `title`, `category`, `revisit_when` and `project`, oldest date first. It is the same whatever `query` and `detail` are, and is omitted when nothing is due. Replaced and expired memories are left out. Today comes from the local date, or from `ARCANE_TODAY` (`YYYY-MM-DD`) when set. `arcane context` prints the same block above its memory list.

---

### `memory_details`

**Profile:** `core`

Get the whole record of a memory. The reply holds `memory_id`, `title`, `category`, `tags`, `date`, `what`, `why`, `impact`, `related_files`, `journeys` (each `id`, `title`, `status`, oldest link first; empty when the memory is in none), `has_details` and `body` (the extended `details` text). It adds `revisit_when` when one is set, `superseded_by` when a newer memory replaced this one, and `supersedes` listing the memories this one replaced.

A memory saved without `details` has no body: `has_details` is `false` and `body` is `""`, not an error. An ID that matches no memory is an error.

The reply also carries `provenance`: `commit_sha`, `branch`, `dirty`, `session_id` and `thread_id`, recorded by the server when the memory was saved. A field is `null` when unknown (a folder that is not a git repo, a client that sends no session id). `dirty` means tracked files differed from HEAD.

`arcane details <id>` prints the same record; `--json` prints it as the tool returns it.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `memory_id` | string | yes | Memory ID or unambiguous prefix |

---

### `memory_update`

**Profile:** `core`

Update a memory in place. Prefer this over `memory_save` when a save warns `near_duplicate`, or to fix a `no_why`, `why_only_says_who_asked`, `no_options` or `no_details` warning. When the update changes `why` or `details_append`, the reply carries `warnings` for whatever still applies, and omits the key when nothing does. An update of only `what`, `impact`, `tags` or `supersedes` returns no warnings.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `memory_id` | string | yes | Memory ID or unambiguous prefix |
| `what` / `why` / `impact` | string | no | Replace that field |
| `tags` | array of strings | no | Replace the tags |
| `details_append` | string | no | Text appended to the details |
| `supersedes` | string | no | ID or prefix of an earlier memory this one replaces. An unknown ID is an error. |
| `revisit_when` | string | no | `YYYY-MM-DD` to set the date `memory_context` lists the memory from; an empty string clears it. A bad date is an error. |

---

### `memory_delete`

**Profile:** `full`

Delete a memory permanently.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `memory_id` | string | yes | Memory ID or unambiguous prefix |

---

## Journey tools

Journeys are decision narrative arcs — use them for multi-step investigations, technology evaluations, or hard debugging sessions.

### `journey_start`

**Profile:** `core`

Begin tracking a decision journey.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `title` | string | yes | Short description of the investigation |
| `project` | string | no | Project name |
| `linear_issue_id` | string | no | Link to a Linear issue |

---

### `journey_update`

**Profile:** `core`

Add a progress update to an active journey.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `journey_id` | string | yes | Journey ID or prefix |
| `summary` | string | no | What you found or decided at this step |

---

### `journey_complete`

**Profile:** `core`

Mark a journey as completed with a final outcome summary.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `journey_id` | string | yes | Journey ID or prefix |
| `summary` | string | no | Final outcome and what was decided |

---

### `journey_list`

**Profile:** `core`

List journeys, optionally filtered by project or status.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `project` | string | no | Filter by project |
| `status` | string | no | One of: `active`, `completed`, `abandoned` |
| `limit` | integer | no | Number to return (default: 10) |

---

### `journey_show`

**Profile:** `core`

Get full details for a journey — title, status, summary, append-only event history, and all linked memories and artifacts. Use instead of `trace` + `memory_details` loops.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `journey_id` | string | yes | Journey ID or prefix |

---

### `journey_abandon`

**Profile:** `core`

Mark a journey as abandoned — a dead end, superseded work, or test junk. The journey stays searchable; it just stops counting as active.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `journey_id` | string | yes | Journey ID or prefix |
| `reason` | string | no | Why it was abandoned |

---

### `journey_delete`

**Profile:** `full`

Delete a journey and its relationships. Linked memories survive.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `journey_id` | string | yes | Journey ID or prefix |

---

## Artifact tools

Artifacts are ingested evidence — commits, CI runs, and tickets. The ingestion tools below write them; these two read them back.

### `artifact_search`

**Profile:** `core`

Search ingested artifact titles, external IDs, and raw content.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `query` | string | yes | Search terms |
| `project` | string | no | Filter by project |
| `artifact_type` | string | no | Filter by type, for example `commit`, `ci_run`, `ticket` |
| `limit` | integer | no | Number to return (default: 10) |

---

### `artifact_details`

**Profile:** `full`

Get the full ingested artifact record by ID or prefix.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `artifact_id` | string | yes | Artifact ID or unambiguous prefix |

---

## Relationship tools

### `link`

**Profile:** `full`

Create a typed relationship between two entities (memory, journey, or artifact).

| Parameter | Type | Required | Description |
|---|---|---|---|
| `source_type` | string | yes | `memory`, `journey`, or `artifact` |
| `source_id` | string | yes | Source entity ID or unambiguous prefix (stored as the full ID) |
| `target_type` | string | yes | `memory`, `journey`, or `artifact` |
| `target_id` | string | yes | Target entity ID or unambiguous prefix (stored as the full ID) |
| `relation` | string | yes | One of: `led_to`, `informed_by`, `resulted_in`, `part_of`, `supersedes`, `references` |

---

### `trace`

**Profile:** `full`

Walk the relationship graph outward from an entity to find connected knowledge.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `entity_type` | string | yes | `memory`, `journey`, or `artifact` |
| `entity_id` | string | yes | Starting entity ID or unambiguous prefix |
| `max_depth` | integer | no | Maximum hops to follow (default: 5) |

---

## Intelligence tools

### `insights`

**Profile:** `core`

Get recent unacknowledged insights for a project (e.g. velocity summaries).

| Parameter | Type | Required | Description |
|---|---|---|---|
| `project` | string | no | Filter by project |
| `limit` | integer | no | Number to return (default: 10) |

---

### `insights_ack`

**Profile:** `full`

Acknowledge an insight so it no longer appears in unacknowledged lists.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `insight_id` | string | yes | Insight ID to acknowledge |

---

## Ingestion tools

### `ingest_git`

**Profile:** `full`

Import commits from a local git repository as searchable artifacts.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `project` | string | no | Project name to tag the artifacts |
| `repo_path` | string | no | Path to the git repository (defaults to current directory) |
| `max_count` | integer | no | Maximum number of commits to import (default: 100) |
| `journey_id` | string | no | Journey ID or unambiguous prefix to link ingested artifacts to. An unknown ID is an error and nothing is ingested. |

---

### `ingest_gha`

**Profile:** `full`

Import CI runs from GitHub Actions as artifacts.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `owner` | string | yes | GitHub repository owner |
| `repo` | string | yes | GitHub repository name |
| `project` | string | no | Project name to tag the artifacts |
| `journey_id` | string | no | Journey ID or unambiguous prefix to link ingested artifacts to. An unknown ID is an error and nothing is ingested. |

Requires `GITHUB_TOKEN` to be set.

---

### `ingest_linear`

**Profile:** `full`

Import tickets from Linear as artifacts.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `team_id` | string | yes | Linear team ID |
| `project` | string | no | Project name to tag the artifacts |
| `journey_id` | string | no | Journey ID or unambiguous prefix to link ingested artifacts to. An unknown ID is an error and nothing is ingested. |

Requires `LINEAR_API_KEY` to be set.

---

## Analysis tools

### `analyze`

**Profile:** `full`

Run an installed intelligence analysis plugin against stored data. Use `plugins` to discover entry-point names and constructor options.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `plugin_name` | string | yes | Installed entry-point name; built-ins are `velocity`, `health`, `usage` |
| `project` | string | no | Project to analyse |

- **`velocity`** — summarises engineering output rate from commits and closed tickets
- **`health`** — audits store health: fragmentation, orphans, duplicates, journey hygiene
- **`usage`** — reports what agents recall: lookups per agent and tool, searches that found nothing relevant, how often a returned memory was then opened or updated, the most recalled memories and, after 30 days of history, memories no lookup has returned

Results are stored as Insights and returned in the response.

---

## Content tools

### `draft_blog`

**Profile:** `full`

Generate a structured blog post brief from a completed journey.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `journey_id` | string | no | Journey to base the brief on |
| `project` | string | no | Fallback to recent project memories if no journey specified |

Returns a blog brief with suggested title, hook, sections, and key takeaways.

---

### `draft_adr`

**Profile:** `full`

Generate an Architecture Decision Record from a `decision` category memory.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `memory_id` | string | yes | ID of a decision memory |

Returns a structured ADR with context, decision, consequences, and alternatives considered.

---

### `plugins`

**Profile:** `full`

Discover and run installed Python entry-point plugins. Omit `plugin_name` to list names, descriptions and constructor signatures, grouped by kind. Provide a name and kind to run one; ingestion writes artifacts and intelligence writes insights through the same services as built-ins. Content returns a redacted `brief`; its context is stamped with the resolved org, and an explicit `project` takes precedence over `context.project`.

| Parameter | Type | Required | Description |
|---|---|---|---|
| `kind` | string | for execution | `ingestion`, `intelligence`, or `content`; omit when listing all kinds |
| `plugin_name` | string | no | Installed entry-point name; omit to list |
| `options` | object | no | Constructor keyword arguments; required arguments appear in discovery output |
| `context` | object | no | Input to a content plugin's `generate(context)` |
| `project` | string | no | Project for ingestion/analysis, or explicit project in content context |
| `journey_id` | string | no | Link ingested artifacts to this journey |

Factories can accept `memory_repo`, `artifact_repo`, `journey_repo`, `retrieval_repo`, `aliases`, and `org` as named constructor parameters. Arcane injects these dependencies; `options` cannot override them. Other constructor parameters are configured through `options`.

Examples: `plugins({})`, `plugins({"kind":"ingestion","plugin_name":"git","options":{"max_count":5}})`, `plugins({"kind":"content","plugin_name":"brief","context":{"topic":"release"}})`.

CLI discovery: `arcane ingest --list`, `arcane analyze --list`, `arcane draft --list`. Installed plugins appear as commands in group help; `arcane ingest <name> --help` describes constructor options passed via `--options '{"key":"value"}'`. Content commands also accept `--context '{"key":"value"}'`. Existing built-in commands and tools remain available.

---

## MCP Resources

### `arcane://context/{project}`

A resource template that returns the standard memory context for a project as JSON. MCP hosts can pre-fetch this at session start without invoking the `memory_context` tool explicitly.

```
arcane://context/my-project
```

Returns the same payload as `memory_context` with `detail=standard`.

---

## MCP Prompts

Prompts are pre-built instruction templates that Claude can invoke by name.

### `/recall`

Search Arcane memory for past decisions, bugs, or patterns related to a topic.

| Argument | Required | Description |
|---|---|---|
| `query` | yes | Topic or question to search for |
| `project` | no | Project name to search within |

---

### `/catchup`

Summarise recent engineering activity and decisions for a project.

| Argument | Required | Description |
|---|---|---|
| `project` | yes | Project name |
| `limit` | no | Number of recent memories to include (default: 10) |

---

### `/journey`

Show the full decision narrative for a journey — problem, exploration, and outcome.

| Argument | Required | Description |
|---|---|---|
| `journey_id` | yes | Journey ID or prefix |
