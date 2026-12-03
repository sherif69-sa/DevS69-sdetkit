# Pinned by digest; Dependabot (docker) moves it when python:3.12-slim changes.
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /opt/sdetkit

RUN groupadd -r sdetkit && useradd -r -g sdetkit -u 10001 sdetkit

COPY pyproject.toml README.md LICENSE /opt/sdetkit/
COPY locks/test.txt /opt/sdetkit/locks/
COPY src /opt/sdetkit/src

# Hash-checked dependencies and build backend (locks/test.txt, from uv.lock), then the
# project itself, built without network.
RUN python -m pip install --no-cache-dir --require-hashes -r locks/test.txt \
 && python -m pip install --no-cache-dir --no-deps --no-build-isolation -e .

USER sdetkit
WORKDIR /workspace

CMD ["pytest", "-q"]
