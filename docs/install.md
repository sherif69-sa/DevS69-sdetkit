# Install SDETKit

SDETKit needs Python 3.11 or later; CI tests it on 3.11 and 3.12. The latest release on PyPI is 2.0.0, of November 16, 2026.

## Install the release

Install it in a virtual environment, so it stays out of the system Python:

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
python -m pip install -U pip
python -m pip install sdetkit==2.0.0
python -m sdetkit --help
```

Or install it as an application of its own, with [pipx](https://pipx.pypa.io) or [uv](https://docs.astral.sh/uv/):

```bash
pipx install sdetkit==2.0.0
uv tool install sdetkit==2.0.0
```

Do not install it with the system `pip` on Ubuntu or WSL: it may stop with an externally-managed-environment error. Use a virtual environment, pipx or uv instead.

## Test the 2.1.0 wheel

The 2.1.0 candidate adds `sdetkit attack` and `sdetkit flake-hunter`. The public PyPI pin
above stays at 2.0.0 until the new files and a clean install have been verified.

Use a fresh checkout of the reviewed commit. In a clean virtual environment, build the
candidate into an empty `dist/` directory and install from that directory only.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes -r locks/runtime.txt
python -m pip wheel --no-index --no-deps --no-build-isolation --wheel-dir dist .
python -m pip install --no-index --no-deps --find-links dist "sdetkit==2.1.0"
python -m pip check
python -I -m sdetkit attack --help
```

To test the exact [qualification artifact](project/release-candidate-qualification.md),
check the source commit and wheel digest against its manifest, then put that wheel alone
in `dist/` and skip the build command. Run the [field corpus](field-corpus.md#run-it)
using the same interpreter.

## Install from `main` for what is new in 2.1.0

For a development install that follows the branch, use a separate environment.

```bash
python -m pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit.git@main"
python -m sdetkit attack --help
```

The 2.1.0 section of [`CHANGELOG.md`](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CHANGELOG.md) lists the candidate changes.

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

With an install from `main`, one command runs every check that applies:

```bash
python -m sdetkit attack
```

Then continue with [Start here in 5 minutes](start-here-5-minutes.md), and with [first-failure triage](first-failure-triage.md) when the verdict is not `SHIP`.

## Working on SDETKit itself

To change SDETKit, set up the repository as [Contributing](contributing.md) describes.
