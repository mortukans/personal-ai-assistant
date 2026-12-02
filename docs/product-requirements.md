# Product requirements (condensed)

Blueprint-stage; the full v1.1 blueprint is not in this repo, so this is distilled from `README.md` and `BUILD_SPEC.md`. Treat as a target, not a delivered product.

## Vision

A voice-first personal assistant: speak from an Apple Watch SE, manage everything from an iPhone, with durable memory, secure integrations, and remote coding tasks executed on the user's always-on PC.

## Personas

- **Owner-operator (primary):** a developer who wants to dictate a coding task from the wrist, then review and approve results from the phone. Technically capable; runs their own PC worker.
- **Everyday user (secondary):** uses voice for quick queries (`assistant.query`), reminders-style memory, later integrations. Never sees the coding path unless enabled.

## Primary scenarios

1. **Voice query:** record on Watch, transcribe, answer, speak back.
2. **Remote coding task:** dictate "fix the failing test in project X"; backend validates and queues; PC worker claims, works on branch `ai/task-<uuid>`, runs tests, returns diff and results; user sees real status and evidence.
3. **Approve a risky step:** push/commit needs an explicit, fresh approval from the phone or Watch; expiry means deny.
4. **Recover from interruption:** phone or PC goes offline; state survives, tasks resume or fail honestly, no duplicate execution.
5. **Pair and revoke:** pair a new device/worker; revoke a lost one.

## MVP success definition

The MVP succeeds when, on a real pilot setup:

- A task submitted from the phone and from the Watch completes end to end with worker-verified evidence (diff, test exit codes), with the mock adapter provable without credentials and the real adapter verified separately.
- No false success is observed: no task shows completed without persisted evidence.
- A retry or flaky network never creates a duplicate run.
- Approvals gate push/commit and expire to deny.
- The security invariants checklist in [`threat-model.md`](threat-model.md) is green.
- Watch SE (2nd gen) works with a short recorded clip and shows task status in the foreground.

## Platform constraints that shape scope

- Watch SE 2nd gen tops out at watchOS 26; target watchOS 10 / iOS 17. No watchOS 27 APIs.
- watchOS is foreground-first: no continuous listening or polling; push is a refetch hint only.
- Claude has no native audio; STT/TTS are separate provider adapters.

## Non-goals (MVP)

- Multi-tenant SaaS or team accounts.
- Fully autonomous action without approval; unattended push/deploy.
- Always-listening wake word or continuous background polling on the Watch.
- Realtime voice (planned as a later upgrade; phone fallback kept).
- Finished OAuth connectors for all providers (stubs with seams only).
- Inbound access to the PC; any exposed admin port.
- Android or web clients.
