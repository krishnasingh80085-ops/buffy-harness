---
name: proactive-harness
description: "Operate the workspace Proactive Harness: sense/plan cycles, approvals, kill switch, memory."
version: 1.0.0
author: Proactive Harness
license: MIT
metadata:
  hermes:
    tags: [Harness, Proactive, Approvals, Governance, Memory]
    related_skills: [integration-health]
---

# Proactive Harness

This workspace runs a proactive harness on top of Hermes. Its tools are reachable through the
`harness` MCP server (stdio -> `harness.mcp_servers.stdio` -> gateway on `127.0.0.1:9221`).

## Surfaces

| Surface | URL |
| --- | --- |
| Hermes dashboard (native) | http://127.0.0.1:9219 |
| Harness unified UI | http://127.0.0.1:9220 |
| Webhook / A2A / MCP gateway | http://127.0.0.1:9221 |

## Tools

- `harness_proactive_tick` - run one sense -> plan cycle and return detected work.
- `harness_approvals` - list pending proposals, or approve/reject one by id.
- `harness_governance_snapshot` - budget, kill switch, trust tiers, audit chain.
- `harness_kill_switch` - pause or resume all autonomous acting.
- `harness_memory_recall` / `harness_memory_remember` - unified memory search and durable writes.
- `harness_integration_status` / `harness_integration_self_test` - 63-repo health matrix.

## Rules

1. Actions that write outside the workspace always go through the approval queue. Never
   self-approve: surface the proposal and let the operator decide in the UI or TUI.
2. Call `harness_governance_snapshot` before spending budget or pausing/resuming the switch, and
   report the kill-switch state with any autonomous work you start.
3. Report integration state exactly as returned (`active`, `ready-needs-config`,
   `sidecar-stopped`, `degraded`, `disabled`). Never describe an integration as working when its
   self-test failed or needs configuration.
