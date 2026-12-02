"""Builders for invented Claude Code transcript records.

The records copy the key names and nesting of real Claude Code 2.x session
files; every value is made up. Typical use:

    t = Transcript("11111111-0000-4000-8000-000000000001", cwd="/home/dev/app")
    t.prompt("add a total line")
    t.assistant([text_block("Adding it.")], usage=usage(10, 5))
    tid = t.tool("Edit", {"file_path": "/home/dev/app/app.py", "old_string": "a", "new_string": "b"},
                 "The file has been updated.", tool_use_result=edit_result("/home/dev/app/app.py"))
    t.bash_commit("git commit -m 'add total'", "3f2a9c1", "add total")
    t.write(transcripts_dir)

Each record advances the clock by one second, so record order is time order.
write() lays the files out the way Claude Code does:

    <transcripts>/<folder>/<session_id>.jsonl
    <transcripts>/<folder>/<session_id>/subagents/agent-<id>.jsonl (+ .meta.json)
    <transcripts>/<folder>/<session_id>/subagents/workflows/<wf>/agent-<id>.jsonl (+ .meta.json)

where <folder> defaults to the cwd with every "/" turned into "-".
"""
import json
import uuid as uuidlib
from datetime import datetime, timedelta
from pathlib import Path

NAMESPACE = uuidlib.UUID("6f1c3a52-0000-4000-8000-000000000000")
VERSION = "2.1.40"
MODEL = "claude-opus-5-5"


def usage(input_tokens=0, output_tokens=0, cache_read=0, cache_write_5m=0, cache_write_1h=0) -> dict:
    """A message usage object shaped like the API's, with the 5m/1h cache-write split."""
    return {
        "input_tokens": input_tokens,
        "cache_creation_input_tokens": cache_write_5m + cache_write_1h,
        "cache_read_input_tokens": cache_read,
        "output_tokens": output_tokens,
        "server_tool_use": {"web_search_requests": 0, "web_fetch_requests": 0},
        "service_tier": "standard",
        "cache_creation": {"ephemeral_1h_input_tokens": cache_write_1h, "ephemeral_5m_input_tokens": cache_write_5m},
    }


_usage = usage  # methods below take a parameter named usage


def text_block(text: str) -> dict:
    return {"type": "text", "text": text}


def thinking_block(text: str) -> dict:
    return {"type": "thinking", "thinking": text, "signature": "sig"}


def tool_use_block(tool_id: str, name: str, input: dict) -> dict:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": input, "caller": {"type": "direct"}}


def bash_result(stdout: str, stderr: str = "") -> dict:
    """toolUseResult of a Bash call."""
    return {"stdout": stdout, "stderr": stderr, "interrupted": False, "isImage": False, "noOutputExpected": False}


def edit_result(path: str, old: str = "a", new: str = "b") -> dict:
    """toolUseResult of an Edit call."""
    return {"filePath": path, "oldString": old, "newString": new, "originalFile": old, "replaceAll": False,
            "structuredPatch": [], "userModified": False}


def write_result(path: str, content: str = "x\n", kind: str = "create") -> dict:
    """toolUseResult of a Write call; kind is "create" or "update"."""
    return {"type": kind, "filePath": path, "content": content, "structuredPatch": [], "originalFile": None,
            "userModified": False}


def read_result(path: str, lines: int = 3) -> dict:
    """toolUseResult of a Read call."""
    return {"type": "text", "file": {"filePath": path, "content": "x\n" * lines, "numLines": lines,
                                     "startLine": 1, "totalLines": lines}}


def agent_result(agent_id: str) -> dict:
    """toolUseResult of a finished Agent call; agentId names the subagent file."""
    return {"status": "completed", "prompt": "do the sub-task", "agentId": agent_id, "agentType": "general-purpose",
            "resolvedModel": MODEL, "content": [text_block("done")], "totalDurationMs": 1000, "totalTokens": 10,
            "totalToolUseCount": 1, "usage": usage(5, 5), "toolStats": {}}


def workflow_result(transcript_dir: str, run_id: str) -> dict:
    """toolUseResult of a Workflow call; transcriptDir is the absolute folder of its agents' files."""
    return {"status": "completed", "runId": run_id, "taskId": "task1", "taskType": "workflow",
            "workflowName": "wf", "scriptPath": "/home/dev/.claude/workflows/wf.js", "summary": "done",
            "transcriptDir": transcript_dir}


class Transcript:
    """One session file, built record by record.

    Methods that add a user or assistant record return its uuid (or the ids
    the test needs); the parentUuid chain is kept like Claude Code keeps it.
    """

    def __init__(self, session_id: str, cwd: str, start: datetime = datetime(2026, 12, 6, 14, 0, 0),
                 branch: str = "main", entrypoint: str = "cli"):
        self.session_id = session_id
        self.cwd = cwd
        self.clock = start
        self.branch = branch
        self.entrypoint = entrypoint
        self.records: list[dict] = []
        self.agents: list["AgentTranscript"] = []
        self.last_uuid: str | None = None
        self._n = 0

    # ---- ids and the common record envelope ----------------------------------
    def next_id(self, prefix: str = "") -> str:
        self._n += 1
        u = str(uuidlib.uuid5(NAMESPACE, f"{self.session_id}:{self.key()}:{self._n}"))
        return prefix + u.replace("-", "")[:24] if prefix else u

    def key(self) -> str:
        return "main"

    def tick(self) -> str:
        self.clock += timedelta(seconds=1)
        return self.clock.strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def envelope(self, type_: str, **extra) -> dict:
        u = self.next_id()
        r = {"parentUuid": self.last_uuid, "isSidechain": False, "type": type_, "uuid": u, "timestamp": self.tick(),
             "userType": "external", "entrypoint": self.entrypoint, "cwd": self.cwd, "sessionId": self.session_id,
             "version": VERSION, "gitBranch": self.branch}
        r.update(extra)
        self.last_uuid = u
        return r

    def add(self, record: dict) -> dict:
        self.records.append(record)
        return record

    # ---- user records ----------------------------------------------------------
    def prompt(self, text, source: str | None = "typed") -> str:
        """A prompt typed or sent by a person. source is promptSource ("typed", "queued",
        "suggestion_accepted", "sdk", or "system" for machine prompts); None leaves the field out, as
        older versions did. text may be a string or a list of content blocks."""
        extra = {"promptId": self.next_id(), "message": {"role": "user", "content": text}}
        if source is not None:
            extra.update(permissionMode="default", origin={"kind": "human" if source != "system" else "system"},
                         promptSource=source)
        return self.add(self.envelope("user", **extra))["uuid"]

    def slash(self, name: str, args: str = "") -> str:
        """A slash command as Claude Code records it: no promptSource, tagged text."""
        text = (f"<command-name>/{name}</command-name>\n<command-message>{name}</command-message>\n"
                f"<command-args>{args}</command-args>")
        return self.add(self.envelope("user", promptId=self.next_id(),
                                      message={"role": "user", "content": text}))["uuid"]

    def meta(self, text: str) -> str:
        """A meta record (isMeta: skill bodies, caveats): never a prompt."""
        return self.add(self.envelope("user", promptId=self.next_id(), isMeta=True,
                                      message={"role": "user", "content": text}))["uuid"]

    def compact_summary(self, text: str = "This session is being continued from a previous conversation.") -> str:
        """The summary record written after /compact: never a prompt."""
        return self.add(self.envelope("user", promptId=self.next_id(), isVisibleInTranscriptOnly=True,
                                      isCompactSummary=True, slug="compact",
                                      message={"role": "user", "content": text}))["uuid"]

    def tool_result(self, tool_use_id: str, content, *, is_error: bool = False,
                    tool_use_result: dict | None = None, assistant_uuid: str | None = None) -> str:
        """A user record carrying one tool_result block and Claude Code's structured toolUseResult."""
        extra = {"promptId": self.next_id(),
                 "message": {"role": "user", "content": [{"tool_use_id": tool_use_id, "type": "tool_result",
                                                          "content": content, "is_error": is_error}]},
                 "sourceToolAssistantUUID": assistant_uuid or self.last_uuid}
        if tool_use_result is not None:
            extra["toolUseResult"] = tool_use_result
        return self.add(self.envelope("user", **extra))["uuid"]

    # ---- assistant records -----------------------------------------------------
    def assistant(self, blocks: list[dict], *, usage: dict | None = None, model: str = MODEL,
                  message_id: str | None = None, stop_reason: str | None = None,
                  partial_output: bool = True) -> str:
        """One model message, split over one record per content block as Claude Code writes it.

        The usage object repeats on every record. With partial_output, every record but the
        last carries output_tokens=1, the way streamed records undercount. Returns the message id.
        """
        mid = message_id or self.next_id("msg_")
        full = usage or _usage(10, 10)
        stop = stop_reason or ("tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn")
        for i, b in enumerate(blocks):
            last = i == len(blocks) - 1
            u = dict(full) if last or not partial_output else {**full, "output_tokens": 1}
            self.add(self.envelope("assistant", requestId=self.next_id("req_"), message={
                "model": model, "id": mid, "type": "message", "role": "assistant", "content": [b],
                "stop_reason": stop if last else None, "stop_sequence": None, "stop_details": None,
                "usage": u, "diagnostics": None}))
        return mid

    def tool(self, name: str, input: dict, result: str = "ok", *, tool_use_result: dict | None = None,
             is_error: bool = False, usage: dict | None = None, model: str = MODEL) -> str:
        """An assistant tool_use followed by its tool_result. Returns the tool call id."""
        tool_id = self.next_id("toolu_")
        self.assistant([tool_use_block(tool_id, name, input)], usage=usage, model=model)
        self.tool_result(tool_id, result, is_error=is_error, tool_use_result=tool_use_result)
        return tool_id

    def bash_commit(self, command: str, short: str, subject: str = "change", branch: str = "main",
                    root_commit: bool = False) -> str:
        """A Bash call running git commit, with git's summary line in the result text and stdout."""
        head = f"[{branch} (root-commit) {short}]" if root_commit else f"[{branch} {short}]"
        out = f"{head} {subject}\n 1 file changed, 1 insertion(+)"
        return self.tool("Bash", {"command": command, "description": "Commit"}, out,
                         tool_use_result=bash_result(out))

    # ---- other record types ----------------------------------------------------
    def bridge(self, bridge_id: str) -> None:
        """A bridge-session record (Remote Control): no uuid, no timestamp."""
        self.add({"type": "bridge-session", "bridgeSessionId": bridge_id, "lastSequenceNum": 1,
                  "sessionId": self.session_id})

    def title(self, text: str = "a title") -> None:
        self.add({"type": "ai-title", "aiTitle": text, "sessionId": self.session_id})

    def mode(self) -> None:
        """A mode record, as at the top of most files: no cwd."""
        self.add({"type": "mode", "mode": "default", "sessionId": self.session_id})

    def attachment(self) -> str:
        return self.add(self.envelope("attachment", attachment={"type": "todo_reminder"}))["uuid"]

    def copy_from(self, other: "Transcript", n: int) -> None:
        """Repeat other's first n records verbatim, as a resumed session file can."""
        self.records.extend(json.loads(json.dumps(r)) for r in other.records[:n])

    # ---- agents ------------------------------------------------------------------
    def spawn_agent(self, agent_id: str, *, agent_type: str = "general-purpose",
                    with_tool_use_id: bool = True) -> "AgentTranscript":
        """An Agent tool call from this session and the subagent file it starts.

        The .meta.json carries toolUseId when with_tool_use_id, which is how the loader
        attaches the subagent; without it, the Agent result's agentId still ties it."""
        tool_id = self.next_id("toolu_")
        self.assistant([tool_use_block(tool_id, "Agent", {"description": "sub-task", "subagent_type": agent_type,
                                                          "prompt": "do the sub-task"})])
        agent = AgentTranscript(self, agent_id, meta={"agentType": agent_type, "description": "sub-task",
                                                      "spawnDepth": 1,
                                                      **({"toolUseId": tool_id} if with_tool_use_id else {})})
        self.agents.append(agent)
        self.tool_result(tool_id, [text_block("done")], tool_use_result=agent_result(agent_id))
        return agent

    def run_workflow(self, workflow_dir: str, agent_ids: list[str]) -> list["AgentTranscript"]:
        """A Workflow tool call whose agents' files sit in subagents/workflows/<workflow_dir>/.

        Their .meta.json has no toolUseId; they attach through transcriptDir in the result."""
        tool_id = self.next_id("toolu_")
        self.assistant([tool_use_block(tool_id, "Workflow", {"script": "run()", "description": "a workflow"})])
        agents = [AgentTranscript(self, a, meta={"agentType": "workflow-agent"}, workflow=workflow_dir)
                  for a in agent_ids]
        self.agents.extend(agents)
        folder = self.cwd.replace("/", "-")
        transcript_dir = f"/home/dev/.claude/projects/{folder}/{self.session_id}/subagents/workflows/{workflow_dir}"
        self.tool_result(tool_id, "Workflow finished.", tool_use_result=workflow_result(transcript_dir, workflow_dir))
        return agents

    # ---- files -------------------------------------------------------------------
    def folder(self) -> str:
        return self.cwd.replace("/", "-")

    def write(self, transcripts: Path, folder: str | None = None) -> Path:
        """Write the session file and its agent files under transcripts/<folder>/. Returns the session file."""
        base = Path(transcripts) / (folder or self.folder())
        base.mkdir(parents=True, exist_ok=True)
        path = base / f"{self.session_id}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in self.records))
        for a in self.agents:
            a.write_into(base / self.session_id / "subagents")
        return path


class AgentTranscript(Transcript):
    """A subagent's or workflow agent's file: sidechain records carrying agentId, same sessionId."""

    def __init__(self, parent: Transcript, agent_id: str, meta: dict, workflow: str | None = None):
        super().__init__(parent.session_id, parent.cwd, start=parent.clock, branch=parent.branch,
                         entrypoint=parent.entrypoint)
        self.agent_id = agent_id
        self.meta_json = meta
        self.workflow = workflow
        self.task(meta.get("description") or "do the sub-task")

    def key(self) -> str:
        return self.agent_id

    def envelope(self, type_: str, **extra) -> dict:
        r = super().envelope(type_, **extra)
        r["isSidechain"] = True
        r["agentId"] = self.agent_id
        if type_ == "assistant":
            r["attributionAgent"] = self.meta_json.get("agentType")
        return r

    def task(self, text: str) -> str:
        """The agent's opening user record: the task it was given, never a human prompt."""
        return self.add(self.envelope("user", promptId=self.next_id(), message={"role": "user", "content": text}))["uuid"]

    def write_into(self, subagents: Path) -> Path:
        folder = subagents / "workflows" / self.workflow if self.workflow else subagents
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"agent-{self.agent_id}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in self.records))
        (folder / f"agent-{self.agent_id}.meta.json").write_text(json.dumps(self.meta_json))
        return path
