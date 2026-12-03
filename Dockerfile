# Pinned by digest; Dependabot (docker) moves it when python:3.12-slim changes.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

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
