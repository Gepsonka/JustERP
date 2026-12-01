# ADR-0010: all modules are open source

- Date: 2026-12-01
- Status: accepted
- Deciders: maintainer
- Supersedes: none
- Superseded by: none

## Context

[§27](/root/ARCHITECTURE#27-decisions) listed "Proprietary vs open core"
for modules as an open decision (issue #75), to be settled before the remote
module SDK is published. The platform is released under the MIT License, the
dependency policy (`license-policy.toml`) already rejects anything proprietary
or copyleft-restricted, and the delivery model of
[§9.15](/root/ARCHITECTURE#915-delivery-models-self-hosted-and-the-hosted-service)
runs the same code self-hosted and as a hosted service. A paid proprietary
tier of first-party modules would split the code into two products, and would
make the self-hosted edition a second-class one.

## Decision

JustERP is open core where **everything is open**.

- The kernel and every first-party module are open source, under the
  repository's MIT License. There is no proprietary tier, no closed
  "enterprise" module and no feature that exists only in the hosted service's
  private code. The hosted service is the same code plus operations
  configuration (§9.15).
- The hosted-only concerns of §9.15 (sign-up, plans, billing, operator
  console) are optional modules of their own and follow the same rule.
- The framework does not impose a license on modules written by others, and
  does not require them to be open. A module's `license` field in the manifest
  is informational (an SPDX identifier shown in the catalog). A remote module
  runs out of process and talks to the platform over HTTP, so using the SDK
  does not make it a derivative work of the platform.
- The `license: Proprietary` value in the §9.2 manifest example is replaced by
  `MIT`.
- Distribution is unchanged and independent of licensing: git, package
  indexes and a JSON module index first, a marketplace later (§9.15, §27).

## Alternatives considered

- **Open kernel, proprietary first-party modules (classic open core):**
  rejected. It needs two code lines, a license check at install time, and
  creates the conflict of what the self-hosted edition lacks. It also works
  against the "neither delivery model is weakened" rule of §9.15.
- **Copyleft for modules (GPL, AGPL):** rejected. It would restrict module
  authors and the dependency policy (README) already excludes AGPL and SSPL
  for the platform's own dependencies.
- **Leave module licensing entirely undefined:** rejected. The SDK needs a
  clear statement before it is published.

## Consequences

- Revenue cannot come from closed code: the offer around the code, such as the
  hosted service, has to carry it.
- Every contribution, first-party module and example is MIT and must keep
  passing `license-policy.toml`.
- Module review for a future marketplace concerns safety and quality, not
  licensing. The review process stays open in §27 and is needed only at public
  launch.

## Open questions

- Whether the marketplace requires a license from an allow-list of module
  authors. This is not decided here.
- Whether a trademark or naming policy is needed for the hosted service.
