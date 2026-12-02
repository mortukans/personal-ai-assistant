"""Worker-owned execution: process runner, git operations, isolated worktree.

These modules own git, the worktree, test execution and evidence capture. The
Tier-2 model never drives them directly; it edits files and *requests* runs.
"""

from worker.execution.git_ops import GitError, GitOps
from worker.execution.runner import CommandRunner, RunResult
from worker.execution.workspace import Workspace, WorkspaceError, WorkspaceManager

__all__ = [
    "GitError",
    "GitOps",
    "CommandRunner",
    "RunResult",
    "Workspace",
    "WorkspaceError",
    "WorkspaceManager",
]
