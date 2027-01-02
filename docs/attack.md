# sdetkit attack

!!! note "New in 2.1.0"
    [Install SDETKit](install.md) from PyPI with `python -m pip install sdetkit==2.1.0`.

`sdetkit attack` runs every check that applies to a project and writes one verdict: `SHIP`,
`REVIEW`, `NOT_RUN` or `NO_SHIP`. It adds no checks of its own. Each check is a
[lane](lanes.md): it wraps one engine, most often another sdetkit command such as `gate fast` or
`security scan`, and reads its report.

```bash
# Every lane that applies to the project in this folder; the report goes to stdout.
python -m sdetkit attack

# Another folder, the JSON record written to a file.
python -m sdetkit attack --root path/to/project --format json --out attack.json

# Only some lanes, or all but some.
python -m sdetkit attack --lane code_security --lane dependencies
python -m sdetkit attack --skip-lane test_strength --skip-lane flakiness
```

By default, `attack` keeps [lane evidence](#evidence) in your user cache. Project tools
can still write files in the checkout, such as pytest's `.pytest_cache`. Use `--out` to
choose where to save the report.

## The lanes, in order

Eight lanes are built. `attack` runs each one that applies, in this order;
[Lanes](lanes.md) has what each reads, its statuses, severities and rule ids.

| Order | Lane | What it runs | Applies when |
| --- | --- | --- | --- |
| 1 | [project_checks](lanes.md#project_checks) | `sdetkit gate fast` | the project has any file |
| 2 | [test_strength](lanes.md#test_strength) | `sdetkit verify change --mutate` | the git checkout has a change |
| 3 | [test_integrity](lanes.md#test_integrity) | `sdetkit verify change --working-tree` | the git checkout has an uncommitted change |
| 4 | [flakiness](lanes.md#flakiness) | `sdetkit flake-hunter`, or the test runner's own shuffle | the project has a test suite |
| 5 | [code_security](lanes.md#code_security) | `sdetkit security scan --history` | the project has any file |
| 6 | [dependencies](lanes.md#dependencies) | `sdetkit experimental provenance` | the project has a dependency file the audit reads |
| 7 | [install](lanes.md#install) | a fresh install of the package | the project is a Python, npm or Rust package |
| 8 | [repo_health](lanes.md#repo_health) | `sdetkit doctor --checkup` | the project has any file |

`--lane` also accepts `ci_failure`, `running_app` and `database`, which are
[not built yet](lanes.md#not-built-yet).

## Options

| Option | Default | What it does |
| --- | --- | --- |
| `--root PATH` | `.` | The project to check. A path that is not a folder exits 2. |
| `--lane <lane id>` | every built lane | Run only this lane. Repeat it for more. A lane id that is not one of the eleven exits 2. A lane that is not built yet reads not tested. |
| `--skip-lane <lane id>` | none | Leave this lane out. Repeat it for more. The report lists it under "skipped with --skip-lane". |
| `--profile {default,release}` | `default` | `release`: no `SHIP` unless every lane a release needs ran (see [How the verdict is made](#how-the-verdict-is-made)). |
| `--online-advisories` | off | Ask OSV about pinned dependency names and versions without requesting license lookups. Choose this or `--online`. |
| `--online` | off | Let two lanes look things up on the network: `code_security` asks OSV about every pinned dependency's known vulnerabilities, and `dependencies` looks up on deps.dev the licenses the lockfiles leave unknown. Without an online option both stay offline. The `install` lane uses the network either way: pip, npm and cargo fetch from their package registries, and without access it reads not tested. |
| `--format {text,md,json}` | `text` | `text` and `md` print the same Markdown report; `json` prints the verdict record. |
| `--out PATH` | stdout | Write the report to this file instead. Missing parent folders are created. |
| `--evidence-dir PATH` | the project's folder in the user's cache | Keep the lanes' evidence here, one folder per lane. It must be outside the project, and absolute when `--root` names another folder (see [Evidence](#evidence)). |

## How the verdict is made

Each lane's status stands for a decision: `passed` is `SHIP`, `review` is `REVIEW`, `failed` is
`NO_SHIP` and `not_run` is `NOT_RUN`. The verdict is the most severe decision of the lanes that
ran, in this order: `NO_SHIP`, `NOT_RUN`, `REVIEW`, `SHIP`. So one lane that could not run turns
`SHIP` into `NOT_RUN`, and a `NOT_RUN` never hides a `NO_SHIP`.

A lane's status comes from its findings. In most lanes a blocker fails the lane and a major
finding makes it `review`; minor findings leave it `passed`. [Lanes](lanes.md) lists where a lane
differs.

- **A lane that does not apply** does not count. The report lists it under "did not apply
  here".
- **No lane applies** (an empty folder, or `--lane` naming lanes that do not apply here): the
  verdict is `NOT_RUN`, "no lane ran: ... did not apply to this project". After `--lane`, the
  next action is `python -m sdetkit attack`, to run them all.
- **A lane that is not built**, asked for with `--lane`, reads not tested: "--lane asked for
  this lane, and it is not built yet".
- **A lane that breaks** (it crashes, cannot tell whether it applies, or returns a record that
  breaks the contract) reads not tested, with the reason.
- **`--profile release`** needs eight lanes: `project_checks`, `test_strength`,
  `test_integrity`, `flakiness`, `code_security`, `dependencies`, `install` and `repo_health`
  (all eight are built). One that does not apply here is not missing. One left out with
  `--skip-lane` reads not tested, "the release profile needs this lane, and --skip-lane left it
  out", with the setup command `sdetkit attack --lane <lane id>`. With `--lane`, the release
  profile looks only at the lanes asked for.

Unless no lane applies, a verdict that is not `SHIP` lists each lane record in `reasons` as
`lane:<lane id>: <decision>`, and its `next_action` is the next step of the first lane with the
worst decision: the first fix among its findings, or the setup command of a lane that did not
run. A `SHIP` verdict has no reasons and no next action.

### Release checks for dependencies

The default profile checks local rules. Those rules can identify specific bad
versions. They cannot establish that a pin has no other known advisories.
A release that includes the dependencies lane needs a completed lookup for
the same ecosystem, package and version as each pin. If the lookup is missing,
incomplete or stale, the report identifies the unchecked pins and returns
`NOT_RUN` (exit 2). Confirmed blockers still produce `NO_SHIP`.

If sharing package names and versions with OSV is acceptable, run both lanes
together or include the full release profile.

```bash
sdetkit attack --profile release --online-advisories
sdetkit attack --profile release --lane dependencies --lane code_security --online-advisories
```

A dependencies-only run cannot use a security report from a previous run.
If the inventory is unreadable, repair the manifest or supply a supported
lockfile first. A lookup can only report advisories known to the provider.
Coverage is limited to exact versions the supported root manifests and
lockfiles supply. The scanner does not resolve Maven parent POMs or BOMs,
execute package managers to compute a dependency graph, or establish whether
an advisory is reachable in your application. Check the resolved build
dependencies separately when a parent or another module supplies versions.
When a POM mixes exact and inherited versions, the release report identifies
the inherited versions for review. With only unresolved versions the inventory
is incomplete. Run `mvn help:effective-pom` in a trusted checkout to inspect them.

## The report

`--format text` and `--format md` print the same Markdown report, in four parts:

1. `# SDETKit attack: <decision>`, then the first five reasons and the next action.
2. **Problems**, grouped blocker, major and minor. Each finding names its lane, message and
   location, then its evidence (cut at 300 characters), its fix and the command that verifies
   it. With none: "No problem found by the lanes that ran."
3. **Not tested**: each lane that could not run, why, and its setup command. Then the lanes that
   did not apply, and those left out with `--skip-lane`.
4. **Bugs your tests would not catch**: the mutants of the change that every test still
   passes with, from the `test_strength` lane.

This is the report of `python -m sdetkit attack --lane test_strength --lane dependencies --lane code_security`
on a small project whose uncommitted change turns `age >= 18` into `age >= 21`, with no test at
the boundary:

```markdown
# SDETKit attack: REVIEW

- lane:test_strength: REVIEW
- lane:code_security: SHIP
- lane:dependencies: REVIEW
- next: Add a test that fails on that change: test the boundary: inputs where the two sides are equal; test at the constant itself, where it and the next number differ.

## Problems

### Major (2)

- **test_strength**: Every test still passes with this line changed to `return age > 21` or `return age >= 22` (calc.py:6)
  - evidence: calc.py:6: `return age >= 21` -> `return age > 21`; calc.py:6: `return age >= 21` -> `return age >= 22`
  - fix: Add a test that fails on that change: test the boundary: inputs where the two sides are equal; test at the constant itself, where it and the next number differ.
  - verify: `python -m sdetkit verify change --working-tree --mutate`
- **dependencies**: Dependency 'requests' is not strictly pinned (requests>=2.31). (requirements.txt:1)
  - evidence: requirements.txt:1: requests (UNPINNED)
  - fix: Pin it to an exact version (`==` in a requirements file, a fixed `<version>` in pom.xml, a `rev` or `tag` on a Cargo git dependency, an exact version or a lockfile for npm) so every build gets the same code.
  - verify: `python -m sdetkit experimental provenance`

## Not tested

Every lane that applies ran.

## Bugs your tests would not catch

- calc.py:6: Every test still passes with this line changed to `return age > 21` or `return age >= 22`
```

`--format json` prints the verdict record, an `sdetkit.verdict.v1` verdict with each lane's
record, the lanes not tested, the surviving mutants, the lanes that did not apply or were
skipped, the profile and the project's path. [Verdict, lane and finding records](verdict-contract.md)
lists every field.

## Exit codes

| Code | When |
| --- | --- |
| 0 | `SHIP` |
| 1 | `REVIEW` |
| 2 | `NO_SHIP` or `NOT_RUN` |
| 2 | a usage error: an unknown lane id (`attack: unknown lane(s) ...; choose from ...`), a `--root` that is not a folder (`attack: no such folder: ...`), or an option argparse rejects |

[Exit codes](exit-codes.md) has every stable command's.

## Evidence

Each lane keeps its tools' output in a folder of its own: the JSON report an sdetkit command
wrote (`gate-fast.json`, `security-scan.json`, ...), and `<name>.stdout.txt` and
`<name>.stderr.txt` for each command the lane ran. Each lane record
gives the folder (`evidence_dir`) and the files (`tool_runs[].stdout`, `tool_runs[].stderr`).

By default the folders are in your user cache, outside the project:
`<cache>/projects/<folder name>-<12 hex digits>/lanes/<lane id>/`. The digits come from the
project's resolved path, so two checkouts with the same name keep apart. `<cache>` is:

- `$SDETKIT_CACHE_DIR`, when it is set (CI can point it at a folder it keeps);
- otherwise `%LOCALAPPDATA%\sdetkit\Cache` on Windows, `~/Library/Caches/sdetkit` on macOS, and
  `$XDG_CACHE_HOME/sdetkit` (by default `~/.cache/sdetkit`) elsewhere.

For a failing pytest run, look in `lanes/flakiness/capsules/` under the project's cache
folder. The lane's `flake-hunter.json` records the [replay capsule](flake-hunter.md#replay-capsules)
path in `replay_capsule` when it saves a file.

With `--evidence-dir PATH`, each lane keeps its evidence under `PATH`. For example, pytest
replay files go in `PATH/flakiness/capsules/`. Choose a directory outside the project.
An evidence folder inside the project leaves the lane marked as untested. Any files the lane
already wrote stay in place.

Give `PATH` as an absolute path when `--root` names another folder. `attack` reads a relative
`PATH` from the folder it runs in, but the sdetkit commands the lanes run start in the project's
folder and read it from there. Their reports then land inside the project, and a lane that reads
its command's report file, such as `code_security`, reads not tested: "sdetkit security scan
wrote no report (exit code 0); see its output."

## In CI: this repository's required check

sdetkit runs `attack` on itself, on every pull request and every push to `main`. The
`sdetkit attack` job of
[`.github/workflows/front-door.yml`](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/.github/workflows/front-door.yml)
is a required check on `main`, so a pull request merges only past it. The job checks out the
whole history (`fetch-depth: 0`, so `code_security` can read it), sets up Python 3.12, installs
sdetkit from the checkout, and runs this, as its step's `run:` block has it on `main`:

```bash
set +e
mkdir -p build/attack
# Test strength runs the whole suite per mutant and flakiness runs it five times: the
# job below runs them, so this required check stays quick.
python -m sdetkit attack --skip-lane test_strength --skip-lane flakiness \
  --format json --out build/attack/attack.json
echo "rc=$?" >> "$GITHUB_OUTPUT"
```

`set +e` keeps the step going when `attack` exits non-zero, and the exit code goes to the
step's output. The next steps write the report to the run summary (with `render_markdown` from
`sdetkit.front_door.attack`) and upload `attack.json` as the `front-door-attack` artifact. The
last step runs `test "${ATTACK_RC}" -le 1` on that exit code: 1 (`REVIEW`) passes, with its
findings in the summary, and 2 (`NO_SHIP` or `NOT_RUN`) fails the check.

The required job leaves out `test_strength` and `flakiness`. The optional
`sdetkit attack: slow lanes` job runs those two lanes on a pull request when it changes a
path in `SLOW_LANE_PATHS` or carries the `slow-lanes` label. If the workflow cannot read
the change, it runs the job as a precaution. On `main` the job runs nightly and skips
ordinary pushes. You can also start the workflow manually.

The slow job runs this command.

```bash
mkdir -p build/attack
python -m sdetkit attack --lane test_strength --lane flakiness --format json \
  --out build/attack/slow-lanes.json || true
```

For another project, see the [recommended CI flow](recommended-ci-flow.md).
It uses the released package and checks the report alongside the exit code.
