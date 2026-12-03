# Pinned by digest; Dependabot (docker) moves it when python:3.12-slim changes.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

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
