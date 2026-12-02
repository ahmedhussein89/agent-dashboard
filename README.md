# agent-dashboard

## Spike findings (T1, Claude Code 2.1.334, headless `-p`)

- **Plugin http hooks load**: yes, via `--plugin-dir`, no error noise with the server up. No need for H' (server-down behaviour is T2).
- **SubagentStart link to the Agent call**: none. Keys: `agent_id, agent_type, cwd, hook_event_name, prompt_id, session_id, transcript_path`. No `tool_use_id`/description. Join is heuristic: PreToolUse(Agent) (has `tool_use_id`, no `agent_id`) -> next SubagentStart in the same session/`prompt_id` -> PostToolUse(Agent) `tool_response.agentId` confirms the id.
- **Events inside subagents carry `agent_id`** (+ `agent_type`): yes, for PreToolUse/PostToolUse/PermissionRequest/SubagentStart/SubagentStop. Lead events have no `agent_id`, only `agent_type: team-lead`. PermissionRequest inside a subagent had `agent_id` (captured even headless).
- **Agent `tool_response` keys** (sync run): `status, prompt, agentId, agentType, toolsUsed, harnessNoteCount, harnessTailCount, harnessSectionHash, content, resolvedModel, totalDurationMs, totalTokens, totalToolUseCount, usage, toolStats, canContinueAgent`. PreToolUse `tool_input`: `description, prompt, model, run_in_background`.
- **SendMessage to a finished subagent resumes it**: a second SubagentStart with the SAME `agent_id` fires, then another SubagentStop. Reducer must allow restart of an agent_id. Input: `to, summary, message`; response has `resumedAgentId`.
- **Task tools exist** (deferred; loaded via ToolSearch, shown as PreToolUse ToolSearch first): TaskCreate(`subject, description`; opt `activeForm, metadata`), TaskGet(`taskId`), TaskList(none), TaskUpdate(`taskId`; opt `status` pending|in_progress|completed|deleted, `subject, description, activeForm, owner, metadata, addBlocks[], addBlockedBy[]`). So `owner` and `addBlockedBy` exist as inputs, visible in PreToolUse(TaskUpdate).
- **TaskCreated/TaskCompleted** fire: payload `task_id, task_subject, task_description` (as documented). No event for in_progress (only PreToolUse/PostToolUse TaskUpdate).
- **Task storage**: `~/.claude/tasks/<session_id>/<id>.json` with `id, subject, description, status, blocks[], blockedBy[]` (plus `.lock`). Note: dir name = session id of the task-tool session.
- **team-lead agent has no Task* tools** (its tools list has `TodoWrite`), so the `--agent team-lead` run produced no TaskCreated/TaskCompleted. Those were captured from a second plain `claude -p` run (different session_id in fixtures). If the dashboard expects Task events from team-lead, add Task tools to its `tools:` (T7).
- **Not captured**: `Notification`, `PostToolUseFailure`, `StopFailure`, `SessionStart` (not triggered headless; SessionStart not seen in `-p`), background `async_launched` response, SubagentHandback. Deferred to T2. `--permission-mode bypassPermissions` was blocked by the sandbox classifier, so runs used `--allowedTools`; subagent Bash wc was not allowed, which incidentally produced the PermissionRequest.

Fixtures: `fixtures/spike.jsonl` holds one line per distinct (event, tool_name, in-subagent) with strings trimmed to 500 chars.
