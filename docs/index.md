# DevS69 SDETKit

**SDETKit checks your project before you ship. One verdict shows the evidence, what to fix, and what went untested.**

## Get started

Use Python 3.11 or newer in an isolated environment. Try [`attack`](attack.md) from source or [test the 2.1.0 wheel](install.md#test-the-210-wheel). The published 2.0.0 package provides the gate commands.

### Run `attack` from source

Install from `main` and run this in a project you trust.

```bash
python -m pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit.git@main"
python -m sdetkit attack
```

The report groups findings by severity, shows how to verify each fix and explains which checks could not run. Use `--lane repo_health` to check just the repository's health. See [all the lanes](lanes.md).

`attack` prints the report to standard output and keeps lane evidence, including pytest replay files, in your user cache. Choose a report file with `--out` or an evidence directory outside the project with `--evidence-dir`. Project tools can write files and the install lane can contact package registries even without `--online`.

### Use the published release

The 2.0.0 release-confidence CLI provides deterministic ship/no-ship decisions with machine-readable evidence. Install the [verified PyPI release](release-verification.md) in a separate environment with your project's test dependencies.

**Primary outcome:** know if a change is ready to ship.

Canonical first path: `python -m sdetkit gate fast` -> `python -m sdetkit gate release` -> `python -m sdetkit doctor`.

```bash
python -m pip install sdetkit==2.0.0
python -m sdetkit gate fast --format json --stable-json --out build/gate-fast.json
python -m sdetkit gate release --format json --out build/release-preflight.json
python -m sdetkit doctor --format json --out build/doctor.json
```

[Start in 5 minutes](start-here-5-minutes.md) walks through these reports. [Installation](install.md) covers pipx and project setup.

## One verdict per run

`attack --format json` records the result in `decision`. The gate commands use `verdict.decision`. In 2.0.0, `doctor` writes a health report without a verdict. The source version adds `verdict.decision` to that report.

| Verdict | Meaning | What to do |
| --- | --- | --- |
| `SHIP` | Every applicable check in scope ran and passed. | Check whether the scope covers your release. |
| `REVIEW` | A finding needs human judgment. | Read the evidence before you proceed. |
| `NOT_RUN` | A required check could not run, or no checks applied. | Check the reason and any setup instructions, then rerun. |
| `NO_SHIP` | A check failed. | Fix the blocker and run the verification command. |

## AI Coding Agents (MCP)

On `main`, SDETKit offers a [Model Context Protocol (MCP)](mcp.md) server over standard input and output. An agent can start with these tools.

- `attack`: runs every check that applies to the project and returns one verdict (SHIP, REVIEW, NOT_RUN or NO_SHIP), the problems it found and what it could not test.
- `gate_fast`: runs the repository's own lint, format, types and tests.
- `verify_change`: verifies uncommitted work in a temporary clone and checks that no test was weakened.

[The tool list](mcp.md#tools) is written from the server's own list: it names every tool and marks the experimental ones.

Add it to Claude Code with one command:

```bash
claude mcp add sdetkit -- python -m sdetkit mcp
```

## From a failing gate to a reviewed fix

After a failing `gate fast`, `diagnose run --prove` tests a candidate fix in a throwaway copy. It writes a decision card for a person to review. Approval records the decision. You choose when to apply the patch.

```bash
python -m sdetkit diagnose run --prove
python -m sdetkit diagnose decide --card build/sdetkit/remediation-loop/decision-card.json --approve --reviewer <you>
```

See the [remediation loop](remediation-loop.md) and [first-failure triage](first-failure-triage.md).

## Check a change before it merges

Whoever wrote the change, a person or an AI coding agent, `verify change` builds it in a temporary clone, runs the tests before and after it, and checks that no test was removed, emptied, skipped or configured away to make it pass. It also names the tests that fail without the change: the proof that it does what its tests check.

```bash
python -m sdetkit verify change --base origin/main --head my-branch
```

It answers `VERIFIED`, `REVIEW`, `FAILED` or `NOT_RUN`, and writes a signable attestation. Run it:

- on every pull request, with the [verify-change GitHub Action](verify-change.md#in-github-actions) (`uses: sherif69-sa/DevS69-sdetkit/verify-change@main`), which posts the result as one comment;
- from a coding agent before it commits, with [`sdetkit mcp`](mcp.md): `claude mcp add sdetkit -- python -m sdetkit mcp` gives the agent a `verify_change` tool that checks its uncommitted work.

See [verify a change](verify-change.md).

## Safe automated remediation

The experimental `auto-fix` command previews mechanical changes by default. Review the diff before you ask it to edit your working tree.

```bash
python -m sdetkit auto-fix --dry-run --diff
```

To apply a fix, run `python -m sdetkit auto-fix --apply`. Other commands that can edit files include `security fix --apply`, `gate fast --fix` and `doctor --treat`.

## Assertion mutation testing

The experimental `verify mutation` command changes code in small ways and checks whether tests catch each change. Review surviving changes for missing assertions.

```bash
python -m sdetkit verify mutation --max-mutants 20
```

## Proven on real projects

The [field corpus](field-corpus.md) compares results on pinned commits with a human review and explains differences. The [planted-defect report](planted-defect-proof.md) lists what each language's checks catch and what they miss.

## Where to go next

<div class="grid cards" markdown>

-   **Get started**

    [Start in 5 minutes](start-here-5-minutes.md) · [Choose your path](choose-your-path.md) · [Is it a fit?](decision-guide.md)

-   **Operate**

    [First-failure triage](first-failure-triage.md) · [Verify a change](verify-change.md) · [Coding agents (MCP)](mcp.md) · [Investigation guide](investigation-operator-guide.md) · [Artifact reference](artifact-reference.md) · [Recommended CI flow](recommended-ci-flow.md)

-   **Adopt in a team**

    [Adopt in your repository](adoption.md) · [Team adoption checklist](team-adoption-checklist.md) · [Real repository adoption](real-repo-adoption.md)

-   **Reference**

    [CLI reference](cli.md) · [Doctor](doctor.md) · [Security gate](security-gate.md) · [Versioning and support](versioning-and-support.md) · [Stability levels](stability-levels.md)

-   **Contribute**

    [Contributing](contributing.md) · [Repository tour](repo-tour.md) · [Docs map](docs-map.md) · [Release process](project/release-process.md)

-   **Safety boundaries**

    [Security hardening](security.md) · [PR automation boundary](pr-automation.md) · [Remediation cookbook](remediation-cookbook.md)

</div>

This page is the product homepage/router: everything a first-time user needs is linked above. Historical and transition-era references remain intentionally secondary to first-time adoption; use the [archive index](archive/index.md) only after the canonical first path is operating.

SDETKit needs Python 3.11 or newer. Use an isolated environment (a virtualenv or `pipx`).
