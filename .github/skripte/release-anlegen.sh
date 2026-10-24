#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Legt das GitHub-Release zum Tag an. Inhalt: Änderungen (Nachricht des annotierten Tags),
# Beleg (Tests, Digest, Nachweis je Plattform, Scan), Pull-Befehl mit Digest.
# Assets: alle SBOM-Dateien aus dem Verzeichnis (Argument 1), je Plattform CycloneDX und SPDX.
# Erwartet die übrigen Werte als Umgebungsvariablen.
set -euo pipefail
verzeichnis=${1:?Verzeichnis mit SBOM-Dateien und Nachweisen fehlt}
: "${TAG:?}" "${DIGEST:?}" "${IMAGE:?}" "${GITHUB_REPOSITORY:?}" "${GRYPE_SCHWELLE:?}"

ref=$(gh api "repos/$GITHUB_REPOSITORY/git/ref/tags/$TAG" --jq '.object.type + " " + .object.sha')
if [ "${ref%% *}" != "tag" ]; then
  echo "::error::$TAG ist kein annotierter Tag; die Änderungen stehen in der Tag-Nachricht"
  exit 1
fi
aenderungen=$(gh api "repos/$GITHUB_REPOSITORY/git/tags/${ref#* }" --jq .message)

shopt -s nullglob
sboms=("$verzeichnis"/sbom*.json)
nachweise=("$verzeichnis"/nachweis-*.md)
if [ ${#sboms[@]} -eq 0 ] || [ ${#nachweise[@]} -eq 0 ]; then
  echo "::error::SBOM-Dateien oder Nachweise fehlen in $verzeichnis"
  exit 1
fi

notizen=$(mktemp)
cat > "$notizen" << EOF
## Änderungen

$aenderungen

## Beleg

- Tests: ${TESTS:-?}
- Image (Multi-Arch-Index): \`$IMAGE@$DIGEST\`
- Gepushtes Image je Plattform geprüft (Kette bis \`/healthz\`, Laufzeit-Nutzer, nur Port 8080, SIGTERM):
$(cat "${nachweise[@]}" | sed 's/^/  /')
- Grype: je Plattform keine Funde ab \`$GRYPE_SCHWELLE\` mit verfügbarem Fix; vollständige
  Berichte in den Artefakten \`release-*\` dieses Laufs
- SBOM- und Provenienz-Attestierung hängen am Image in der Registry

## Pull

\`\`\`
docker pull $IMAGE@$DIGEST
\`\`\`

## Stücklisten

Erzeugt mit Syft vom gepushten Image je Plattform: \`sbom.cdx.json\` und \`sbom.spdx.json\`
(linux/amd64), \`sbom-arm64.cdx.json\` und \`sbom-arm64.spdx.json\` (linux/arm64).
EOF

argumente=(--repo "$GITHUB_REPOSITORY" --verify-tag --title "$TAG" --notes-file "$notizen")
if [ "${VORAB:-false}" = "true" ]; then
  argumente+=(--prerelease)
fi
gh release create "$TAG" "${sboms[@]}" "${argumente[@]}"
