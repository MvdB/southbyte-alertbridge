# SPDX-License-Identifier: Apache-2.0
# Einstufig, es wird nichts installiert: Die Bridge braucht zur Laufzeit nur die Standardbibliothek.
#
# Bauen (Werte für die Build-Argumente siehe docs/betrieb.md):
#   docker build --build-arg PYTHON_VERSION=<.python-version> --build-arg VERSION=<__version__> \
#                --build-arg GIT_COMMIT=<7 Zeichen> -t southbyte-alertbridge .
#
# Die Python-Version steht nur in .python-version. Der Digest gehört zu python:3.14.9-slim
# (Multi-Arch-Index laut Docker Hub, Stand 2026-10-22). Die Prüfung unten bricht den Bau ab,
# wenn Digest, PYTHON_VERSION und VERSION nicht zusammenpassen.
ARG PYTHON_VERSION
FROM python:${PYTHON_VERSION}-slim@sha256:b347e2dcbc7f0b6f9fb7182e9da6a187fb10ae715e0692518c1aed0eec94a700

ARG PYTHON_VERSION
ARG VERSION
ARG GIT_COMMIT=""

LABEL org.opencontainers.image.title="southbyte-alertbridge" \
      org.opencontainers.image.description="Slack-kompatible Incoming Webhooks in eine Bubble von Alcatel-Lucent Rainbow, nur ausgehend" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${GIT_COMMIT}" \
      org.opencontainers.image.source="https://github.com/MvdB/southbyte-alertbridge" \
      org.opencontainers.image.licenses="Apache-2.0"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    GIT_COMMIT=${GIT_COMMIT}

WORKDIR /app
COPY src/ /app/src/

RUN python -c "import platform, sys, alertbridge; \
p, v = platform.python_version(), alertbridge.__version__; \
sys.exit(0 if (p, v) == ('${PYTHON_VERSION}', '${VERSION}') else \
f'Image hat Python {p} und Version {v}, erwartet ${PYTHON_VERSION} und ${VERSION}')"

USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "-m", "alertbridge"]
