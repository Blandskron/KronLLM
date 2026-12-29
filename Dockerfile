# Bases fijadas por digest del índice, válido para amd64 y arm64.
FROM ghcr.io/astral-sh/uv:0.12.8@sha256:d1cbaeadc234fe19c0d93daabcf5e98738cd93c6d1dd4918ef6aa30735feb23a AS uv

FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/kronllm \
    UV_PYTHON=/usr/local/bin/python \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups --no-install-project
COPY . .
RUN uv sync --locked --no-default-groups --no-editable
# Sin ella, con un «docker build» corriente, no hay nada que comprobar.
ARG VERSION=unknown
RUN test "$VERSION" = unknown || test "kronllm $VERSION" = "$(/opt/kronllm/bin/kronllm --version)"

FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0
# En producción no se instala nada: sin pip hay menos que vigilar.
# /data es la carpeta de datos. Un volumen nuevo hereda su dueño y sus permisos: solo kronllm.
RUN python -m pip uninstall --yes --quiet --root-user-action=ignore pip \
    && groupadd --gid 10001 kronllm \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin kronllm \
    && install --directory --owner=10001 --group=10001 --mode=0700 /data
COPY --from=build /opt/kronllm /opt/kronllm
ENV PATH=/opt/kronllm/bin:/usr/local/bin:/usr/bin:/bin \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KRONLLM_DATA_DIR=/data
ARG VERSION=unknown
ARG REVISION=unknown
ARG CREATED=1970-01-01T00:00:00Z
LABEL org.opencontainers.image.title="KronLLM" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.description="Gateway de modelos de lenguaje autohospedable" \
      org.opencontainers.image.vendor="BLANDSKRON" \
      org.opencontainers.image.source="https://github.com/Blandskron/KronLLM" \
      org.opencontainers.image.version="$VERSION" \
      org.opencontainers.image.revision="$REVISION" \
      org.opencontainers.image.created="$CREATED"
USER 10001:10001
# «serve --host 0.0.0.0» atiende en el 8070. El volumen y la sonda, en compose.yaml.
EXPOSE 8070
ENTRYPOINT ["kronllm"]
