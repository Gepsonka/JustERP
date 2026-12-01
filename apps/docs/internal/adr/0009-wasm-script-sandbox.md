# ADR-0009: WebAssembly runtime for tenant server scripts

- Date: 2026-12-01
- Status: accepted
- Deciders: maintainer
- Supersedes: none
- Superseded by: none

## Context

[§10.8](/root/ARCHITECTURE#108-server-scripts-later-phase) plans tenant-authored
server logic (like ERPNext Server Scripts) without a deployment. It names
two runtime candidates for the sandbox, "a JavaScript isolate service or a
restricted WebAssembly runtime", and [§27](/root/ARCHITECTURE#27-decisions)
listed the choice as open (issue #74). The constraints are fixed by §10.8 and
§9.15: tenant code never runs inside the engine process, runs with CPU, memory
and time limits, has no network or file access, and reaches the platform only
through a narrow API (`get`, `insert`, `update`, `throw`). On the hosted
service the code comes from customers, so the sandbox is part of the trust
boundary, not a convenience.

## Decision

Tenant server scripts run in a **restricted WebAssembly runtime**, in a
separate runtime process from the API and worker engines.

- A script is a Wasm module. It starts with no capabilities: no network and
  no file system. The only functions it can import are the narrow host API of
  §10.8; every call goes through the host, which applies the caller's tenant
  and permissions.
- The host enforces limits on CPU (an instruction or fuel budget), memory and
  wall-clock time per run, and aborts a run that exceeds any of them.
- The phasing in §10.8 is unchanged: no-code automation rules come first and
  scripts follow them.
- A JavaScript isolate service is not part of the platform.

## Alternatives considered

- **JavaScript isolate service (V8 isolates, Deno):** rejected. Rationale
  recorded with the decision: isolation
  rests on a large engine whose escape bugs are a recurring class of
  vulnerability, a second language runtime and service would have to be
  operated and patched on every deployment (against the easy self-hosting goal
  of §9.15), and the sandbox's guarantees (no ambient capabilities) are
  opt-out there, not the default.
- **Python in the engine process (`exec`, RestrictedPython):** rejected, as in
  §10.8: Python cannot be sandboxed safely in-process.
- **PL/pgSQL in the database:** rejected: it runs with database privileges
  next to every tenant's rows, and limits on CPU and memory are weak.

## Consequences

- Capability-free by default and small to embed: a Wasm engine is a library, so
  self-hosting needs no extra service beyond the separate runtime process.
- Scripts are portable bytecode. Authors need a toolchain that compiles to
  Wasm, so tenants cannot paste source into a form unless we ship a compiler
  or a supported source language. That is the main cost of this choice.
- The host API is the whole attack surface and the whole contract: each
  function checks tenant, permissions and limits, and is covered by tests that
  try to cross a tenant boundary.
- Automation rules do not depend on the script runtime and keep working
  without it.

## Open questions

- Which Wasm engine to embed, and the exact limit values.
- The authoring experience: which source language(s) tenants write, and where
  they are compiled (in the browser, in a job, or by a module author).
- How scripts are versioned, reviewed and audited. This is not decided here.
