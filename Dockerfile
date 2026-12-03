# Pinned by digest; Dependabot (docker) moves it when python:3.12-slim changes.
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /opt/sdetkit

RUN groupadd -r sdetkit && useradd -r -g sdetkit -u 10001 sdetkit

COPY pyproject.toml README.md LICENSE constraints-ci.txt /opt/sdetkit/
COPY src /opt/sdetkit/src

# The base image's pip, and the dependency versions CI tests (constraints-ci.txt).
RUN python -m pip install --no-cache-dir -e .[test] -c constraints-ci.txt

USER sdetkit
WORKDIR /workspace

CMD ["pytest", "-q"]
