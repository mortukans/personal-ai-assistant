"""Intent step (BUILD_SPEC §13): "answer this" vs "propose a task".

The chat provider decides from a structured prompt that lists the owner's
projects and asks for one JSON object. This module builds that prompt, parses
the reply defensively (code fences, prose around the JSON, wrong types) and
applies the policy that keeps the LLM from authorizing anything:

* a task is proposed ONLY for a project the owner actually has (name match,
  case-insensitive, or exact id) — never for a project the model invented;
* anything unparseable becomes ``answer_text`` with the provider's raw text;
* nothing here creates a task; the client does, after the human confirms.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from ..providers import ChatMessage, ChatModel, ChatReply
from ..providers.chat import INTENT_PROMPT_MARKER as _INTENT_MARKER

# The mock provider recognizes this marker and the projects line and answers
# deterministically (see ``providers.chat.mock_intent``).
INTENT_PROMPT_MARKER = _INTENT_MARKER
PROJECTS_LINE_PREFIX = "Projects (JSON): "

KNOWN_CAPABILITIES = (
    "read_repo", "edit_branch", "run_tests", "run_build",
    "format_code", "git_commit", "git_push", "network_access",
)
# Capabilities the model may ask for on a proposed task. ``git_commit`` /
# ``git_push`` are deliberately absent: the human adds those explicitly.
PROPOSABLE_CAPABILITIES = frozenset(
    {"read_repo", "edit_branch", "run_tests", "run_build", "format_code"}
)
DEFAULT_TASK_CAPABILITIES = ["read_repo", "edit_branch", "run_tests"]
PROPOSED_MAX_RUNTIME_SECONDS = 1800


@dataclass
class ProjectRef:
    id: str
    name: str


@dataclass
class IntentTask:
    project_id: str
    project_name: str
    instruction: str
    capabilities: list[str] = field(default_factory=lambda: list(DEFAULT_TASK_CAPABILITIES))
    reason: str = ""


@dataclass
class IntentDecision:
    """Exactly one of ``answer`` / ``task`` is set."""

    answer: str | None
    task: IntentTask | None
    provider: str
    model: str


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------

def build_messages(text: str, projects: list[ProjectRef]) -> list[ChatMessage]:
    listing = json.dumps([{"name": p.name, "id": p.id} for p in projects])
    system = "\n".join([
        INTENT_PROMPT_MARKER,
        "You are the intent classifier of a personal coding assistant.",
        "Decide whether the user's message is a question to answer directly, or a "
        "request to do work on one of the user's projects (a coding task).",
        PROJECTS_LINE_PREFIX + listing,
        "Reply with ONE JSON object and nothing else:",
        '{"kind": "answer"|"task", "answer": string, '
        '"task": {"project": string, "instruction": string, "capabilities": [string]}}',
        "Rules:",
        "- kind=task ONLY when the message names one of the projects above (by name) "
        "AND asks for work on it (run tests, fix, implement, add, change, refactor, "
        "update, build). Otherwise kind=answer with a helpful, concise answer.",
        "- task.project must be a project name from the list, verbatim.",
        "- task.capabilities is a subset of: " + ", ".join(sorted(PROPOSABLE_CAPABILITIES)) + ".",
        "- Never propose a task for a project that is not listed.",
    ])
    return [ChatMessage(role="system", content=system), ChatMessage(role="user", content=text)]


# ---------------------------------------------------------------------------
# Parsing (defensive)
# ---------------------------------------------------------------------------

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def parse_intent_json(raw: str) -> dict | None:
    """Extract the intent object from provider text; None when nothing parses.

    Tries, in order: the whole text; the first fenced block; the outermost
    ``{...}`` span. Only a JSON *object* counts.
    """
    candidates: list[str] = [raw.strip()]
    m = _FENCE_RE.search(raw)
    if m:
        candidates.append(m.group(1).strip())
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        candidates.append(raw[start:end + 1])
    for text in candidates:
        if not text:
            continue
        try:
            obj = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(obj, dict):
            return obj
    return None


def match_project(name: str | None, projects: list[ProjectRef]) -> ProjectRef | None:
    """Case-insensitive display-name match (or exact id) against the owner's projects."""
    if not name or not isinstance(name, str):
        return None
    wanted = name.strip().casefold()
    for p in projects:
        if p.name.strip().casefold() == wanted or p.id == name.strip():
            return p
    return None


def _clean_capabilities(raw) -> list[str]:
    if not isinstance(raw, list):
        return list(DEFAULT_TASK_CAPABILITIES)
    caps = [c for c in raw if isinstance(c, str) and c in PROPOSABLE_CAPABILITIES]
    if "read_repo" not in caps:
        caps.insert(0, "read_repo")
    return caps


def decide_from_reply(
    reply: ChatReply, text: str, projects: list[ProjectRef]
) -> IntentDecision:
    """Turn the provider's reply into a decision, applying the §13 policy."""
    obj = parse_intent_json(reply.text or "")
    if obj is None:
        # Unparseable → the raw text is the answer, never a task.
        return IntentDecision(answer=reply.text or "", task=None,
                              provider=reply.provider, model=reply.model)

    kind = obj.get("kind")
    if kind == "task":
        task = obj.get("task") if isinstance(obj.get("task"), dict) else {}
        project = match_project(task.get("project"), projects)
        if project is not None:
            instruction = task.get("instruction")
            if not isinstance(instruction, str) or not instruction.strip():
                instruction = text
            reason = obj.get("reason") if isinstance(obj.get("reason"), str) else ""
            return IntentDecision(
                answer=None,
                task=IntentTask(
                    project_id=project.id,
                    project_name=project.name,
                    instruction=instruction.strip(),
                    capabilities=_clean_capabilities(task.get("capabilities")),
                    reason=reason or f"names project {project.name!r} and asks for work on it",
                ),
                provider=reply.provider, model=reply.model,
            )
        # A task for a project the owner does not have is refused: fall back to
        # an answer that says so rather than inventing a project.
        wanted = task.get("project") if isinstance(task.get("project"), str) else None
        answer = obj.get("answer") if isinstance(obj.get("answer"), str) else ""
        if not answer.strip():
            known = ", ".join(p.name for p in projects) or "none"
            answer = (
                f"I can't start a task for {wanted!r}: it is not one of your projects "
                f"({known})."
            )
        return IntentDecision(answer=answer, task=None,
                              provider=reply.provider, model=reply.model)

    answer = obj.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        answer = reply.text or ""
    return IntentDecision(answer=answer, task=None, provider=reply.provider, model=reply.model)


async def classify(
    chat: ChatModel, text: str, projects: list[ProjectRef], *, model: str
) -> IntentDecision:
    reply = await chat.complete(build_messages(text, projects), model=model)
    return decide_from_reply(reply, text, projects)
