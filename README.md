# Personal AI Assistant — Monorepo

A voice-first personal AI assistant: speak from an **Apple Watch SE**, manage everything from an **iPhone**, with durable memory, secure integrations, and **remote coding tasks executed on your always-on PC**. Built from the v1.1 Engineering Blueprint.

> **Build status:** this repository is the maximal-breadth scaffold described in the blueprint. The **backend** and **PC worker** are Python and run on Windows/macOS/Linux today (with tests). The **iOS + watchOS apps** are complete SwiftUI source that you open and build in **Xcode on a Mac** — they do not compile on Windows. Far-edge pieces (all OAuth connectors, realtime voice, multi-tenant) are real adapters/scaffolds with clear seams, not finished product.

## Layout

```
personal-ai-assistant/
  BUILD_SPEC.md            # ← the authoritative cross-component contract. Read this first.
  contracts/               # OpenAPI, event + task JSON schemas, fixtures (source of truth)
  docs/                    # architecture, threat model, API notes, runbooks, release checklist, ADRs
  services/
    backend/               # FastAPI orchestration server (identity, tasks, policy, voice, providers) — RUNS HERE
    pc-worker/             # Always-on PC worker: Claude Agent SDK (Tier 2) + mock, git/worktree, sandbox — RUNS HERE
  apps/
    apple/                 # One Xcode project: iOS app + watchOS app + shared Swift package — BUILD ON A MAC
  infra/                   # docker-compose, deployment notes, backup
  scripts/                 # dev helpers
  .github/workflows/       # CI
```

## Quick start (backend + worker, on this machine)

```powershell
# Backend
cd services/backend
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env   # then edit
uvicorn app.main:app --reload --port 8077
```

```powershell
# Worker (separate terminal)
cd services/pc-worker
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env   # set BACKEND_URL, WORKER_TOKEN; CLAUDE adapter defaults to mock
python -m worker.main
```

Then open `http://localhost:8077/docs` for the live API, and `http://localhost:8077/health`.

## Apple apps

Open `apps/apple/` on a Mac with Xcode. See `apps/apple/README.md` for signing, deployment targets, and TestFlight. You cannot compile these on Windows.

## Honest scope

This is a **blueprint realized as code**, following the v1.1 review's trust boundaries and security posture. Nothing here is a claim that a TestFlight build has been shipped or that the worker has run real production tasks. Treat the far-edge adapters as reviewed stubs to grow into, per `docs/STATUS.md`.
