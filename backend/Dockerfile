FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY pyproject.toml ./
RUN python -m venv /opt/venv && /opt/venv/bin/pip install --upgrade pip
# INSTALL_VOICE=true adds the Kokila Voice media stack (Pipecat + Sarvam) for the `voice` service only.
ARG INSTALL_VOICE=false
RUN INSTALL_VOICE=$INSTALL_VOICE /opt/venv/bin/python - <<'PY'
import os, subprocess, tomllib
project = tomllib.load(open("pyproject.toml", "rb"))["project"]
deps = list(project["dependencies"])
if os.environ.get("INSTALL_VOICE") == "true":
    deps += project["optional-dependencies"]["voice"]
subprocess.check_call(["/opt/venv/bin/pip", "install", *deps])
PY

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/opt/venv/bin:$PATH"
RUN apt-get update && apt-get install -y --no-install-recommends tzdata curl && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 kokila
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY --chown=kokila:kokila app ./app
COPY --chown=kokila:kokila alembic ./alembic
COPY --chown=kokila:kokila alembic.ini pyproject.toml ./
USER kokila
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD curl -fsS http://localhost:8000/health || exit 1
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*", "--workers", "2"]
