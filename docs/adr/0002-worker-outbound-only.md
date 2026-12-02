# ADR 0002: PC worker is outbound-only

- Status: Accepted
- Date: 2026-12-02

## Context

Coding tasks run on the user's own always-on PC, which holds source code, credentials and a logged-in environment. Exposing any inbound service on that machine (RDP, SSH, an HTTP listener) to the internet would make it a direct target, and home networks typically lack the controls to defend it. The backend must still get work to the PC.

## Decision

The worker makes **only outbound HTTPS calls** to the backend and listens on no port. It long-polls `GET /v1/workers/next-task`, which returns a lease-bound task; it posts events and results back, and heartbeats to extend the lease. It authenticates with a distinct-scope worker token (`worker:*`). Documented deployment never forwards a raw PC admin port. The backend remains the policy authority; the worker enforces local invariants (path map, worktree `ai/task-<uuid>`, executable allowlist) and treats model output as untrusted.

## Consequences

- Positive: no inbound attack surface on the PC; works behind NAT without port forwarding; the PC can be severed by stopping the process or the network.
- Positive: leases and heartbeats give a clear recovery model when the PC drops.
- Negative: latency is bounded by polling/long-poll; the backend cannot push or instantly cancel, so cancellation is observed at the next poll/heartbeat.
- Negative: if the PC is off, tasks wait; the backend must show honest state and expire tasks.
- Negative: the worker token is a high-value credential; it needs secure storage, rotation, and revocation ([runbooks](../runbooks.md)).
- The worker is therefore not a service in the dev compose file; it runs on the user's PC.
