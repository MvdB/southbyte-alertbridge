# SPDX-License-Identifier: MIT
# Einstufig, es wird nichts installiert: Die Bridge braucht zur Laufzeit nur die Standardbibliothek.
#
# Bauen (Werte für die Build-Argumente siehe docs/betrieb.md):
#   docker build --build-arg PYTHON_VERSION=<.python-version> --build-arg VERSION=<__version__> \
#                --build-arg GIT_COMMIT=<7 Zeichen> --build-arg REVISION=<voller Commit-Hash> \
#                -t southbyte-alertbridge .
#
# Die Python-Version steht nur in .python-version. Der Digest gehört zu python:3.14.10-slim
# (Multi-Arch-Index laut Docker Hub, Tag zuletzt gepusht 2026-11-27, geprüft 2026-12-04).
# Die Prüfung unten bricht den Bau ab, wenn Digest, PYTHON_VERSION und VERSION nicht
# zusammenpassen. Ob es einen neueren Digest oder eine neuere Patch-Version gibt, prüft
# .github/workflows/basis-image.yml jede Woche.
ARG PYTHON_VERSION
FROM python:${PYTHON_VERSION}-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

ARG PYTHON_VERSION
ARG VERSION
ARG GIT_COMMIT=""
# Voller Commit-Hash fürs Label: Damit lässt sich prüfen, dass Image und Kustomize-Basis
# (ref=<Commit>) aus demselben Stand stammen. GIT_COMMIT (7 Zeichen) zeigt /healthz.
ARG REVISION=""

LABEL org.opencontainers.image.title="southbyte-alertbridge" \
      org.opencontainers.image.description="Slack-kompatible Incoming Webhooks in eine Bubble von Alcatel-Lucent Rainbow, nur ausgehend" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.source="https://github.com/MvdB/southbyte-alertbridge" \
      org.opencontainers.image.licenses="MIT"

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
