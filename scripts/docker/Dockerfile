# SPDX-License-Identifier: GPL-3.0-only
# I Need A Budget in a container (scripts/docker/server.py, docs/adr/0011). From the repository's root:
#   docker build -f scripts/docker/Dockerfile -t i-need-a-budget .
# Of the app's packages the engine needs only rapidfuzz: the others draw the window, build the apps or test them.

FROM --platform=$BUILDPLATFORM python:3.13-slim AS files
COPY . /app
ARG TARGETARCH
# The image's own kind of package, whatever builds it: nothing needs emulating.
RUN machine=$([ "$TARGETARCH" = arm64 ] && echo aarch64 || echo x86_64) \
    && grep '^rapidfuzz==' "/app/Application Files/requirements.txt" > /tmp/packages.txt \
    && pip install --no-cache-dir --root-user-action ignore --target /packages --only-binary :all: \
        --platform "manylinux_2_28_$machine" --platform "manylinux_2_27_$machine" --platform "manylinux2014_$machine" \
        -r /tmp/packages.txt \
    && mkdir /data

FROM python:3.13-slim
LABEL org.opencontainers.image.source="https://github.com/DigitalN/I-Need-A-Budget" \
      org.opencontainers.image.description="An envelope budget: download your transactions from any bank, and it sorts them" \
      org.opencontainers.image.licenses="GPL-3.0-only"
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/packages
COPY --from=files /app /app
COPY --from=files /packages /packages
COPY --from=files --chown=1000:1000 /data /data
USER 1000:1000
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s CMD ["python", "-c", \
    "import os, urllib.request as r; r.urlopen(f\"http://127.0.0.1:{os.environ.get('INAB_PORT') or 8765}/health\", timeout=4)"]
CMD ["python", "/app/scripts/docker/server.py"]
