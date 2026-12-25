# Two images from one lock file. `app` holds the two programs, the desk and the engine. `lab` adds
# the fakes, the simulated bank and the demo, and belongs on no server.
ARG PYTHON=python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0
ARG UV=astral/uv:0.11.32@sha256:df4cae8f3a96d175e2e5f992e597550000edbe78fdc2594d5cd8de1a217f504c

FROM ${UV} AS uv

FROM ${PYTHON} AS base
WORKDIR /app
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1

FROM base AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never
COPY .python-version pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --locked --no-dev --no-install-project
COPY src src
RUN uv sync --locked --no-dev --no-editable

FROM build AS build-lab
RUN uv sync --locked --no-dev --no-editable --group lab

FROM base AS app
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
COPY --from=build /app/.venv .venv
USER 10001:10001
CMD ["rule-desk", "run"]

FROM app AS lab
USER root
RUN mkdir /state && chown app:app /state
COPY --from=build-lab /app/.venv .venv
COPY lab lab
ENV PYTHONPATH=/app
USER 10001:10001
CMD ["python", "-m", "lab.fakes"]
