# Project documents

This directory holds project-level documents that used to live at the repository root. `RELEASE.md` and `QUALITY_PLAYBOOK.md` stay at the root because `sdetkit readiness` reads them there; `WORKFLOW.md` stays for old links.

## Documents

| Document | Purpose |
| --- | --- |
| [Architecture](architecture.md) | Contributor architecture map and command-surface boundaries. |
| [Quality playbook](quality-playbook.md) | Quality gate policy, coverage, lint, and mutation-testing guidance. |
| [Release process](release-process.md) | Release checklist, tag workflow, and post-release verification. |
| [Release candidate qualification](release-candidate-qualification.md) | Pre-tag exact-wheel qualification with no publishing authority. |
| [Enterprise offerings](enterprise-offerings.md) | Open-source core and optional enterprise support boundaries. |
| [Adaptive investigation roadmap](../roadmap/adaptive-investigation-roadmap.md) | Investigation/autopilot chain roadmap and safety posture. |

## Root compatibility pointers

Three short pointers remain at the repository root:

- `RELEASE.md` points to the [release process](release-process.md); `sdetkit readiness` reads its release checklist at the root.
- `QUALITY_PLAYBOOK.md` points to the [quality playbook](quality-playbook.md); `sdetkit readiness` reads its quality gate policy at the root.
- `WORKFLOW.md` points to the operator workflow and is kept for old links.
