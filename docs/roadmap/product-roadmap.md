# Product roadmap

The roadmap is [`PRODUCT_PLAN.md`](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/PRODUCT_PLAN.md) in the repository. Its "Now" section holds the current status and the one ranked work queue; the sections after it hold the design, the shared contracts and the phases in order. This page points to it and repeats only the plan's targets, so the two do not drift apart.

The plan's targets:

- Release 2.1.0 ships `sdetkit attack`, the command that runs every check that applies to a repository and ends in one verdict (`SHIP`, `REVIEW`, `NOT_RUN` or `NO_SHIP`), with no known path to `SHIP` when nothing ran.
- Release 3.0.0 ships every repository-level check, deep in Python, JavaScript/TypeScript, Go, Rust and Java.
- Checking the running app and the database comes later, when a customer asks.

`sdetkit attack` is on `main` now, before 2.1.0 is on PyPI: `python -m pip install "git+https://github.com/sherif69-sa/DevS69-sdetkit"` installs it.

The changes on `main` since the latest release are in the `Unreleased` section of [`CHANGELOG.md`](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CHANGELOG.md). What is implemented and tested is in the machine-readable [platform capability matrix](../contracts/platform-capability-matrix.v1.json).
