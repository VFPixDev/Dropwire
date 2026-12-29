FROM python:3.15-alpine@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b AS system

ARG ALPINE_MIRROR=https://dl-cdn.alpinelinux.org/alpine

ENV XDG_CACHE_HOME=/tmp/.cache \
    DENO_DIR=/tmp/deno \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

RUN sed -i "s#https://dl-cdn.alpinelinux.org/alpine#${ALPINE_MIRROR}#" /etc/apk/repositories && \
    apk upgrade --no-cache && \
    apk add --no-cache deno ffmpeg

FROM system AS runtime

RUN adduser --disabled-password --uid 1000 botuser && \
    mkdir -p /tmp /app/data /app/downloads && \
    chown -R botuser:botuser /tmp /app/data /app/downloads

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN python -m pip install -r requirements.txt && \
    python -m pip uninstall --yes pip

COPY --chown=botuser:botuser src ./src

USER botuser

VOLUME ["/tmp", "/app/data", "/app/downloads"]

CMD ["python", "-m", "src.bot"]
