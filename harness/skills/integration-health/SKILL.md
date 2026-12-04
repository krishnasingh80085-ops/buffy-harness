---
name: harness-integration-health
description: "Diagnose the 63-repo integration matrix and fix ready-needs-config / degraded rows."
version: 1.0.0
author: Proactive Harness
license: MIT
metadata:
  hermes:
    tags: [Harness, Integrations, Diagnostics, Health]
    related_skills: [proactive-harness]
---

# Harness integration health

`harness_integration_status` returns one row per registered repo: `id`, `tier`, `state`,
`detail`, `latency_ms` and the adapter's capability. The registry is the single source of truth
(`harness/registry.yaml`); 63 rows must all be `implemented: true`.

## States

- `active` - probe or self-test really succeeded against a live dependency.
- `ready-needs-config` - code loads, but a missing package, binary or credential blocks use.
- `sidecar-stopped` - a Tier 2 worker/sidecar or Tier 3 service is not running.
- `degraded` - the dependency exists but failed at call time; read `detail`.
- `disabled` - deliberately switched off in the registry.

## Procedure

1. `harness_integration_status` to get the matrix.
2. For a suspicious row, `harness_integration_self_test` with that `id`; a self-test failure is
   real, not transient unless the detail says so.
3. `ready-needs-config`: read the row's `detail` for the missing package, env var or command.
   Optional heavy deps belong in `.venvs/ml-perception`, `.venvs/orchestration` or
   `.venvs/evals`; external services belong in `docker-compose.services.yml` plus `.env`.
4. `sidecar-stopped`: start the sidecar/service, or leave it stopped and say so.
5. Never edit `hermes-agent/` upstream, and never fabricate a success state. If something still
   fails after the fix, report the exact `detail` string.
