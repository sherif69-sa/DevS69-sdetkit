# Install SDETKit

SDETKit needs Python 3.11 or later. The [verified 2.1.0 release](release-verification.md) was published on January 1, 2027. Clean Linux installations were tested on Python 3.11, 3.12 and 3.13.

## Install the release

Install it in a virtual environment, so it stays out of the system Python:

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
python -m pip install -U pip
python -m pip install sdetkit==2.1.0
python -m sdetkit --help
```

Or install it as an application of its own, with [pipx](https://pipx.pypa.io) or [uv](https://docs.astral.sh/uv/):

```bash
pipx install sdetkit==2.1.0
uv tool install sdetkit==2.1.0
```

Do not install it with the system `pip` on Ubuntu or WSL: it may stop with an externally-managed-environment error. Use a virtual environment, pipx or uv instead.

## Upgrade from 2.0.0

In the environment where you installed SDETKit, run:

```bash
python -m pip install --upgrade sdetkit==2.1.0
python -m pip check
python -m sdetkit --version
```

Review [what changed](current-product-delta.md) before updating CI. Doctor now reports `verdict.decision`. Run `python -m sdetkit attack --lane repo_health` in a trusted project to try the new command.

## Test the 2.1.0 wheel

To test the published file, download the [release wheel](https://github.com/sherif69-sa/DevS69-sdetkit/releases/download/v2.1.0/sdetkit-2.1.0-py3-none-any.whl)
into an empty `dist/` and compare its SHA-256 with the [verification record](release-verification.md).
Use a fresh checkout of `v2.1.0` for the runtime lock.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r locks/runtime.txt
python -m pip install --no-index --no-deps --find-links dist "sdetkit==2.1.0"
python -m pip check
python -I -m sdetkit attack --help
```

For a new build, follow [release candidate qualification](project/release-candidate-qualification.md).
Check that candidate's own manifest and use the same interpreter for the [field corpus](field-corpus.md#run-it).

## Install from `main`

For a development install that follows the branch, use a separate environment.

```bash
python -m pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit.git@main"
python -m sdetkit attack --help
```

The 2.1.0 section of [`CHANGELOG.md`](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CHANGELOG.md) lists the released changes.

## What your project needs installed

SDETKit runs your project's own tools, in your project's own environment, so those tools must be installed where it runs:

| Your project | Needs |
| --- | --- |
| Python | The project installed in its environment (`.venv`, `venv`, Poetry's, Pipenv's or an activated virtualenv), with pytest, and ruff or mypy where the project configures them |
| JavaScript or TypeScript | Node.js and the package manager the project uses (npm, pnpm, yarn or bun), with its dependencies installed in `node_modules` |
| Go | `go` |
| Rust | `cargo`, and clippy (`rustup component add clippy`) where the project's checks run `cargo clippy` |
| Java | Maven (`mvn`, or the project's `./mvnw`) or Gradle (`gradle`, or the project's `./gradlew`), and a JDK |
| .NET | `dotnet` |
| C++ | The tools its CMake presets, CI files or build scripts run: CMake (`cmake` and `ctest`), or Meson and Ninja (`meson` and `ninja`) |

A tool that is not installed never passes: its check reads `NOT_RUN`, and the report says which tool is missing. The run exits `2`; in 2.0.0, a non-Python suite whose tool is missing exits `0` with `NOT_RUN`, so read the verdict, not only the exit code. For a Python project, [which Python runs the checks](configuration.md#which-python-runs-the-checks) lists the order in which SDETKit looks for the project's environment.

`verify change`, and the `sdetkit attack` lanes that look at a change, also need `git`. So does the code security lane's scan of past commits: without `git` it reads no history and reports nothing from it.

The install lane of `sdetkit attack` (new in 2.1.0) installs your package the way a user would: `pip install` into a new virtual environment for a Python package, `npm pack` (npm 7.18 or later) for an npm package, and `cargo package` for a Rust crate. They download what the package needs from the package registries; when a registry cannot be reached, the lane reads `NOT_RUN`, never a pass.

## First run

From the root of the repository you want to check:

```bash
python -m sdetkit gate fast
python -m sdetkit doctor
```

In a project you trust, run all applicable lanes with:

```bash
python -m sdetkit attack
```

Then continue with [Start here in 5 minutes](start-here-5-minutes.md), and with [first-failure triage](first-failure-triage.md) when the verdict is not `SHIP`.

## Working on SDETKit itself

To change SDETKit, set up the repository as [Contributing](contributing.md) describes.
