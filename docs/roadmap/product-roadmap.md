# Product roadmap

The roadmap is [`PRODUCT_PLAN.md`](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/PRODUCT_PLAN.md) in the repository. Its "Now" section holds the current status and the one ranked work queue; the sections after it hold the design, the shared contracts and the phases in order. This page points to it and repeats only the plan's targets, so the two do not drift apart.

The plan's targets:

- [Release 2.1.0](../release-verification.md) introduced [`sdetkit attack`](../attack.md). It runs the applicable lanes and returns `SHIP`, `REVIEW`, `NOT_RUN` or `NO_SHIP`.
- The 2.2.0 target is for `attack` to match the reviewed verdicts on 15 repositories across at least six languages.
- The 3.0.0 target is at least 30 repositories across seven languages, with at least one known-bad commit per language.
- Checking the running app and the database comes later, when a customer asks.

[Install the verified release](../install.md) to run `sdetkit attack` from PyPI.

The changes on `main` since the latest release are in the `Unreleased` section of [`CHANGELOG.md`](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CHANGELOG.md). What is implemented and tested is in the machine-readable [platform capability matrix](../contracts/platform-capability-matrix.v1.json).
