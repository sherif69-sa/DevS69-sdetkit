# Contributing

The complete workflow is the repository guide, [`CONTRIBUTING.md`](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CONTRIBUTING.md). This page is a short handoff to it.

If this is your first pull request here, start with the [first contribution quickstart](first-contribution-quickstart.md).

## A first contribution

Follow [good first contributions](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CONTRIBUTING.md#good-first-contributions) in `CONTRIBUTING.md`:

1. Pick one change that does not alter behavior: a documentation fix, focused tests, or a lint or type fix.
2. Keep it to one concern and one clear outcome.
3. Validate it locally before you open the pull request.
4. Open an issue first for a change to the command surface, the feature registry, or anything that cuts across the code.

For reviewing dependency updates, see the [dependency review playbook](dependency-review-playbook.md).

## Set up the repository

SDETKit needs Python 3.11 or later.

```bash
git clone https://github.com/<your-username>/DevS69-sdetkit.git
cd DevS69-sdetkit
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -U pip
python -m pip install -e .[dev,test,docs]
pre-commit install
```

Or run `bash scripts/bootstrap.sh`, which creates `.venv` and installs the pinned, hash-checked tool set from `locks/` and then the project. `make install` does the same and `make help` lists the other targets.

## Validate a change

```bash
make proof-after-format
bash quality.sh cov
NO_MKDOCS_2_WARNING=1 python -m mkdocs build -q
```

`make proof-after-format` first formats the tree (`ruff format` and an import sort), then runs every pre-commit hook. `bash quality.sh cov` runs the tests with the coverage gate. [Validating your change](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/CONTRIBUTING.md#validating-your-change) in `CONTRIBUTING.md` gives the coverage levels and the packaging checks.

SDETKit should pass its own checks on your branch:

```bash
python -m sdetkit gate fast
python -m sdetkit gate release
python -m sdetkit doctor
```

Every pull request runs the required `sdetkit attack` check. It leaves `test_strength` and `flakiness` to a separate, optional job. That job runs if the pull request changes a path in `SLOW_LANE_PATHS` in [the workflow](https://github.com/sherif69-sa/DevS69-sdetkit/blob/main/.github/workflows/front-door.yml) or if the workflow cannot read the change. Add the `slow-lanes` label to run the job on any pull request. It also runs nightly on `main` and when you start the workflow manually.

The editable install of your checkout includes `sdetkit attack`, new in 2.1.0. Run `python -m sdetkit attack` on your branch to include every applicable lane.

## Feature registry (command-surface changes)

If your pull request adds or renames a top-level command, changes its tier or stability, or changes command examples, update the registry in the same pull request. See the [feature registry](feature-registry.md).

```bash
python scripts/sync_feature_registry_docs.py
python scripts/sync_feature_registry_docs.py --check
python -m pytest -q tests/test_feature_registry.py -o addopts=
```
