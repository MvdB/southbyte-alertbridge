#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Legt das GitHub-Release zum Tag an. Inhalt: Änderungen (Nachricht des annotierten Tags),
# Beleg (Tests, Digest, /healthz, Nutzer, Größe, Scan), Pull-Befehl mit Digest.
# Assets: sbom.cdx.json und sbom.spdx.json. Erwartet die Werte als Umgebungsvariablen.
set -euo pipefail
: "${TAG:?}" "${DIGEST:?}" "${IMAGE:?}" "${GITHUB_REPOSITORY:?}" "${GRYPE_SCHWELLE:?}"

ref=$(gh api "repos/$GITHUB_REPOSITORY/git/ref/tags/$TAG" --jq '.object.type + " " + .object.sha')
if [ "${ref%% *}" != "tag" ]; then
  echo "::error::$TAG ist kein annotierter Tag; die Änderungen stehen in der Tag-Nachricht"
  exit 1
fi
aenderungen=$(gh api "repos/$GITHUB_REPOSITORY/git/tags/${ref#* }" --jq .message)

notizen=$(mktemp)
cat > "$notizen" << EOF
## Änderungen

$aenderungen

## Beleg

- Tests: ${TESTS:-?}
- Image: \`$IMAGE@$DIGEST\`
- \`/healthz\` des gepushten Images: \`${HEALTHZ:-?}\`
- Laufzeit-Nutzer \`${NUTZER:-?}\`, Größe laut \`docker image inspect\`: ${GROESSE:-?}
- Grype: keine Funde ab \`$GRYPE_SCHWELLE\` mit verfügbarem Fix; vollständiger Bericht im
  Artefakt \`release-pruefung\` dieses Laufs
- SBOM- und Provenienz-Attestierung hängen am Image in der Registry

## Pull

\`\`\`
docker pull $IMAGE@$DIGEST
\`\`\`

## Stücklisten

\`sbom.cdx.json\` (CycloneDX) und \`sbom.spdx.json\` (SPDX), erzeugt mit Syft vom gepushten Digest.
EOF

argumente=(--repo "$GITHUB_REPOSITORY" --verify-tag --title "$TAG" --notes-file "$notizen")
if [ "${VORAB:-false}" = "true" ]; then
  argumente+=(--prerelease)
fi
gh release create "$TAG" sbom.cdx.json sbom.spdx.json "${argumente[@]}"
