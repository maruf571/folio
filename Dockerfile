# Multi-arch (amd64 + arm64). Python packages are fetched by a stage that runs on the
# BUILD machine's own architecture, picking prebuilt wheels for the TARGET one. That keeps
# pip out of QEMU emulation, which made arm64 builds on an amd64/Apple machine take ages.
FROM --platform=$BUILDPLATFORM python:3.12-slim AS deps
ARG TARGETARCH
COPY requirements.txt /tmp/requirements.txt
RUN case "$TARGETARCH" in \
      amd64) arch=x86_64 ;; \
      arm64) arch=aarch64 ;; \
      *) echo "unsupported arch: $TARGETARCH" >&2; exit 1 ;; \
    esac \
    && pip install --no-cache-dir --target /deps --only-binary=:all: \
       --python-version 3.12 --implementation cp \
       --platform manylinux_2_28_$arch --platform manylinux2014_$arch --platform manylinux_2_17_$arch \
       -r /tmp/requirements.txt

FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# yt-dlp needs a JavaScript runtime to get all YouTube formats.
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

COPY --from=deps /deps /usr/local/lib/python3.12/site-packages

WORKDIR /app
COPY folio ./folio
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

ENV MUSIC_DIR=/music \
    DATA_DIR=/data \
    YTDLP_AUTO_UPDATE=true \
    HOME=/data/home \
    XDG_CACHE_HOME=/data/home/.cache \
    DENO_DIR=/data/home/.deno \
    PYTHONUNBUFFERED=1

EXPOSE 4533
VOLUME ["/music", "/data"]
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "uvicorn", "folio.main:app", "--host", "0.0.0.0", "--port", "4533", "--proxy-headers"]
