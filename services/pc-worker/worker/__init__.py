"""Always-on PC worker for the Personal AI Assistant.

Outbound-only polling worker that claims coding tasks from the backend, runs them
in an isolated git worktree under a strict command/path allowlist, captures
machine-verified evidence (git diff + test exit codes), and submits results.

The model (Tier-2 adapter) can *request* actions; the worker owns git, the
worktree, test execution and verification. Model self-report is never the result.
"""

__version__ = "0.1.0"
