# Verdict, lane and finding records

sdetkit writes its decisions as JSON records of three kinds:

| Record | `schema_version` | Defined in | Written by |
| --- | --- | --- | --- |
| Verdict | `sdetkit.verdict.v1` | `src/sdetkit/verdict.py` | `sdetkit attack` (the whole JSON report), and `gate fast`, `gate release`, `doctor` and `verify change` (under the report's `verdict` key; doctor writes it when it runs the project's tools, its default, and not with `--checkup`) |
| Lane | `sdetkit.lane.v1` | `src/sdetkit/lanes.py` | each lane of `sdetkit attack`, in the verdict's `lanes` |
| Finding | `sdetkit.finding.v1` | `src/sdetkit/lanes.py` | each lane, in its record's `findings` |

!!! note "New in 2.1.0"
    The verdict record is in 2.0.0, written by `gate` and `verify change`. The lane and finding
    records, the fields `sdetkit attack` adds, and doctor's `verdict` are on `main` and not in a
    release yet. To try them, install from the repository:
    `pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit"`.

Read `decision`, not an exit code alone: a command can exit 0 with a `NOT_RUN` verdict.
`gate fast` does when it finds nothing to check (see [Exit codes](exit-codes.md)).

## Verdict: `sdetkit.verdict.v1`

| Field | Type | What it holds |
| --- | --- | --- |
| `schema_version` | string | `sdetkit.verdict.v1` |
| `source` | string | What made the verdict: `attack`, `gate fast`, `gate release`, `doctor`, `verify change`. Experimental commands that write a verdict, such as `mission-control` and `release-room`, name themselves. Inside `attack`, each lane's own verdict has the source `lane:<lane id>` (see [Lane](#lane-sdetkitlanev1)). |
| `decision` | string | One of `SHIP`, `REVIEW`, `NOT_RUN`, `NO_SHIP`. |
| `source_decision` | string | The word the command decided with, before it was mapped to `decision`. For example, `gate fast` writes `CONTINUE` for `SHIP` and `NO-SHIP` for `NO_SHIP`. `attack` writes the decision it starts from (`SHIP` when it has any lane record, `NOT_RUN` when it has none) and does not change it after the lanes are merged, so it can read `SHIP` next to a `REVIEW` decision. |
| `reasons` | list of strings | Why. Empty when there is nothing to say (a `SHIP` from `attack`). |
| `next_action` | string | The next step: a command, or a sentence. Empty when there is none. |
| `evidence` | object | Names of evidence files and their paths. No stable command fills it on `main`: it is `{}` in the verdicts of `attack`, `gate fast`, `gate release`, `doctor` and `verify change`. |
| `automation_allowed` | boolean | Always `false`. |
| `patch_application_allowed` | boolean | Always `false`. |
| `merge_authorized` | boolean | Always `false`. |
| `semantic_equivalence_proven` | boolean | Always `false`. |

The four `false` fields hold in every verdict: a verdict never allows automation to act on its
own, never applies a patch, never authorizes a merge, and never claims two versions of the code
behave the same.

### How `decision` is derived

Each command decides in its own words, and `normalize_decision` maps them onto the four
decisions. The words are read without regard to case, and a space reads as `_`:

| `decision` | Words that map to it |
| --- | --- |
| `SHIP` | `ship`, `continue`, `pass`, `green`, `ok`, `ready_for_merge_review` |
| `REVIEW` | `review`, `watch`, `ship_with_findings`, `review_required`, `review_first`, `verified_candidate`, `no_change` |
| `NO_SHIP` | `no_ship`, `no-ship`, `fail`, `failed`, `blocked`, `do-not-merge`, `blocked_review_first` |
| `NOT_RUN` | `not_run`, `proof_not_run`, `pending`, `unknown`, and any word not in this table |

When verdicts are combined (`attack` merging its lanes, `gate release` its steps), the most
severe decision wins, in this order: `NO_SHIP`, `NOT_RUN`, `REVIEW`, `SHIP`. The combined
`reasons` name each input as `<source>: <decision>` (`attack` leaves out its own), and
`next_action` is the first most severe input's.

### The fields `attack` adds

`sdetkit attack` writes a `sdetkit.verdict.v1` verdict with seven more fields:

| Field | Type | What it holds |
| --- | --- | --- |
| `lanes` | list of lane records | The record of each lane that applied, in lane order. Then a `not_run` record for each lane `--lane` asked for that is not built, and, with `--profile release`, for each lane it needs that `--skip-lane` left out. |
| `not_tested` | list of objects | One per lane whose status is `not_run`: `lane`, `reason` (its `not_run_reason`) and `setup_command`. |
| `surviving_mutants` | list of objects | From the `test_strength` lane: `file`, `line` and `description` of each changed line every test still passes with altered. |
| `not_applicable` | list of lane ids | The lanes that do not apply to this project. |
| `skipped` | list of lane ids | The lanes `--skip-lane` left out. |
| `profile` | string | `default` or `release`. |
| `root` | string | The project's resolved path. |

How `attack` decides is on [sdetkit attack](attack.md#how-the-verdict-is-made).

## Lane: `sdetkit.lane.v1`

| Field | Type | What it holds |
| --- | --- | --- |
| `schema_version` | string | `sdetkit.lane.v1` |
| `lane` | string | The lane id: one of `project_checks`, `test_strength`, `test_integrity`, `flakiness`, `code_security`, `dependencies`, `install`, `ci_failure`, `repo_health`, `running_app`, `database`. |
| `status` | string | `passed`, `review`, `failed` or `not_run`. |
| `not_run_reason` | string or null | Why the lane did not run. Set when `status` is `not_run`, else `null`. |
| `setup_command` | string or null | What to set up so it can run: a command or a sentence. Set when `status` is `not_run`, else `null`. |
| `tool_runs` | list of objects | Each command the lane ran: `command` (the argument list), `cwd`, `rc` (the exit code; `null` when it timed out), `duration` (seconds), `stdout` and `stderr` (the paths of files that hold its output), and `interpreter` (the program it ran under: a Python for an sdetkit command and for each step of a Python install, the Node.js program for an npm install, `null` for cargo). |
| `findings` | list of finding records | What the lane found. |
| `evidence_dir` | string | The folder that holds the lane's evidence, outside the project. |
| `engine` | object | `name` (what the lane runs), `version` (sdetkit's installed version, or `null`), `installed` (boolean) and `install_command`. |

`validate_lane` in `src/sdetkit/lanes.py` lists every way a record breaks this contract, and
`attack` replaces a record that breaks it with a `not_run` record that names the problems:

- `schema_version`, `lane` and `status` hold one of the values above;
- a `not_run` lane has a `not_run_reason` and a `setup_command`;
- a `passed` lane ran at least one tool;
- each tool run has all seven fields;
- each finding conforms (below);
- `evidence_dir` is set and outside the project;
- `engine` has its four fields, and `installed` is a boolean.

A lane's status stands for a decision: `passed` is `SHIP`, `review` is `REVIEW`, `failed` is
`NO_SHIP` and `not_run` is `NOT_RUN`. Before it combines them, `attack` turns each lane record
into a verdict of its own (`lane_verdict` in `src/sdetkit/lanes.py`): the source
`lane:<lane id>`, the reasons `<lane id>: <message>` for each finding or
`<lane id> did not run: <reason>`, and as next action the first fix among its findings, or its
setup command. These verdicts are not written to the report; its `reasons` name each one as
`lane:<lane id>: <decision>`.

## Finding: `sdetkit.finding.v1`

| Field | Type | What it holds |
| --- | --- | --- |
| `schema_version` | string | `sdetkit.finding.v1` |
| `severity` | string | `blocker`, `major` or `minor`. |
| `location` | object | Where: `{file, line}`, `{package, version}` or `{command}`. |
| `message` | string | What is wrong. |
| `evidence` | any | What shows it: the tool's output, the line before and after, the runs it failed in. The lanes write a string. |
| `fix` | string or null | What to change. Only a `minor` finding may leave it `null`. |
| `verify` | string or null | The command that checks the fix. Set whenever `fix` is. |
| `rule_id` | string | A stable id, `<prefix>.<rule>`, such as `security.SEC_SECRET_PATTERN` or `test_strength.surviving_mutant`. [Lanes](lanes.md) lists the ids each lane emits. |

`validate_finding` checks that `schema_version` and `severity` hold one of the values above,
that `location` has one of the three shapes with no empty value, that `message`, `evidence` and
`rule_id` are not empty, that `fix` is set unless the finding is minor, and that `verify` is
set when `fix` is.

## Example

From a real run of
`python -m sdetkit attack --lane test_strength --lane dependencies --lane code_security --format json`
on a small project whose uncommitted change turns `age >= 18` into `age >= 21` with no test at
the boundary (the Markdown report of the same command on the same change is on
[sdetkit attack](attack.md#the-report)). Two things are changed from what it printed: the `dependencies` lane's record is left out of
`lanes`, and paths are shortened. `<project>` is the project's folder, `<python>` the Python that
ran sdetkit, and `<sdetkit-cache>` the project's folder in the user's cache. The engine
`version` is `null` because that sdetkit ran from a source checkout; an installed sdetkit writes
its version.

```json
{
  "automation_allowed": false,
  "decision": "REVIEW",
  "evidence": {},
  "lanes": [
    {
      "engine": {
        "install_command": "python -m pip install sdetkit",
        "installed": true,
        "name": "sdetkit verify change --mutate",
        "version": null
      },
      "evidence_dir": "<sdetkit-cache>/lanes/test_strength",
      "findings": [
        {
          "evidence": "calc.py:6: `return age >= 21` -> `return age > 21`; calc.py:6: `return age >= 21` -> `return age >= 22`",
          "fix": "Add a test that fails on that change: test the boundary: inputs where the two sides are equal; test at the constant itself, where it and the next number differ.",
          "location": {
            "file": "calc.py",
            "line": 6
          },
          "message": "Every test still passes with this line changed to `return age > 21` or `return age >= 22`",
          "rule_id": "test_strength.surviving_mutant",
          "schema_version": "sdetkit.finding.v1",
          "severity": "major",
          "verify": "python -m sdetkit verify change --working-tree --mutate"
        }
      ],
      "lane": "test_strength",
      "not_run_reason": null,
      "schema_version": "sdetkit.lane.v1",
      "setup_command": null,
      "status": "review",
      "tool_runs": [
        {
          "command": [
            "<python>",
            "-m",
            "sdetkit",
            "verify",
            "change",
            "--working-tree",
            "--mutate",
            "--max-mutation-seconds",
            "900",
            "--format",
            "json",
            "--out-dir",
            "<sdetkit-cache>/lanes/test_strength/verify-change"
          ],
          "cwd": "<project>",
          "duration": 16.799,
          "interpreter": "<python>",
          "rc": 0,
          "stderr": "<sdetkit-cache>/lanes/test_strength/verify-change-mutate.stderr.txt",
          "stdout": "<sdetkit-cache>/lanes/test_strength/verify-change-mutate.stdout.txt"
        }
      ]
    },
    {
      "engine": {
        "install_command": "python -m pip install sdetkit",
        "installed": true,
        "name": "sdetkit security scan",
        "version": null
      },
      "evidence_dir": "<sdetkit-cache>/lanes/code_security",
      "findings": [],
      "lane": "code_security",
      "not_run_reason": null,
      "schema_version": "sdetkit.lane.v1",
      "setup_command": null,
      "status": "passed",
      "tool_runs": [
        {
          "command": [
            "<python>",
            "-m",
            "sdetkit",
            "security",
            "scan",
            "--history",
            "--fail-on",
            "none",
            "--format",
            "json",
            "--out",
            "<sdetkit-cache>/lanes/code_security/security-scan.json"
          ],
          "cwd": "<project>",
          "duration": 0.457,
          "interpreter": "<python>",
          "rc": 0,
          "stderr": "<sdetkit-cache>/lanes/code_security/security-scan.stderr.txt",
          "stdout": "<sdetkit-cache>/lanes/code_security/security-scan.stdout.txt"
        }
      ]
    }
  ],
  "merge_authorized": false,
  "next_action": "Add a test that fails on that change: test the boundary: inputs where the two sides are equal; test at the constant itself, where it and the next number differ.",
  "not_applicable": [],
  "not_tested": [],
  "patch_application_allowed": false,
  "profile": "default",
  "reasons": [
    "lane:test_strength: REVIEW",
    "lane:code_security: SHIP",
    "lane:dependencies: REVIEW"
  ],
  "root": "<project>",
  "schema_version": "sdetkit.verdict.v1",
  "semantic_equivalence_proven": false,
  "skipped": [],
  "source": "attack",
  "source_decision": "SHIP",
  "surviving_mutants": [
    {
      "description": "Every test still passes with this line changed to `return age > 21` or `return age >= 22`",
      "file": "calc.py",
      "line": 6
    }
  ]
}
```

## Compatibility

`PRODUCT_PLAN.md` (section 3.4) states the rule for the verdict: adding fields keeps
`sdetkit.verdict.v1`, and only a field that changes meaning moves it to `v2`. That is how
`attack` adds its fields. The same section defines the lane and finding records, both at `v1`.
No JSON Schema file is published for these records yet: the checks are the code's,
`validate_lane` and `validate_finding`, and `tests/test_lanes_contract.py` runs every built lane
against them. Releases follow [Versioning and support](versioning-and-support.md).
