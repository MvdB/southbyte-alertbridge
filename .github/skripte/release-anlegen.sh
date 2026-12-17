#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Legt das GitHub-Release zum Tag an. Inhalt: Änderungen (Nachricht des annotierten Tags),
# Beleg (Tests, Digest, Commit, Nachweis je Plattform, Scan), Pull-Befehl mit Digest und die
# Kustomize-Basis, festgelegt auf den Commit, aus dem das Image gebaut wurde.
# Assets: alle SBOM-Dateien aus dem Verzeichnis (Argument 1), je Plattform CycloneDX und SPDX.
# Vorher prüft es je Plattform, dass SBOM und Scan-Bericht vorhanden sind und etwas aussagen
# (.github/skripte/scan-pruefen.py); fehlt etwas, entsteht kein Release.
# Erwartet die übrigen Werte als Umgebungsvariablen.
set -euo pipefail
verzeichnis=${1:?Verzeichnis mit SBOM-Dateien und Nachweisen fehlt}
: "${TAG:?}" "${DIGEST:?}" "${IMAGE:?}" "${GITHUB_REPOSITORY:?}" "${GRYPE_SCHWELLE:?}" "${GITHUB_SHA:?}"
[[ $GITHUB_SHA =~ ^[0-9a-f]{40}$ ]] || { echo "::error::GITHUB_SHA ist kein voller Commit-Hash"; exit 1; }

ref=$(gh api "repos/$GITHUB_REPOSITORY/git/ref/tags/$TAG" --jq '.object.type + " " + .object.sha')
if [ "${ref%% *}" != "tag" ]; then
  echo "::error::$TAG ist kein annotierter Tag; die Änderungen stehen in der Tag-Nachricht"
  exit 1
fi
aenderungen=$(gh api "repos/$GITHUB_REPOSITORY/git/tags/${ref#* }" --jq .message)
ziel=$(gh api "repos/$GITHUB_REPOSITORY/git/tags/${ref#* }" --jq .object.sha)
if [ "$ziel" != "$GITHUB_SHA" ]; then
  echo "::error::$TAG zeigt nicht auf den gebauten Commit (Tag während des Laufs verschoben?)"
  exit 1
fi

# Je Plattform genau diese Dateien; amd64 unter den Namen aus dem Auftrag, arm64 mit Zusatz.
pruefung=$(dirname "$0")/scan-pruefen.py
ausnahmen=$(mktemp)
for plattform in amd64 arm64; do
  sbom=$verzeichnis/$([ "$plattform" = amd64 ] && echo sbom || echo "sbom-$plattform")
  for datei in "$sbom.cdx.json" "$sbom.spdx.json" "$verzeichnis/grype-schwelle-$plattform.json" \
    "$verzeichnis/nachweis-$plattform.md"; do
    [ -s "$datei" ] || { echo "::error::$datei fehlt oder ist leer"; exit 1; }
  done
  # Der Nachweis muss von dieser Plattform stammen und die Prüfung bis /healthz nennen.
  nachweis=$verzeichnis/nachweis-$plattform.md
  if ! grep -q "^- linux/$plattform (\`sha256:[0-9a-f]\{64\}\`): \`/healthz\` \`v" "$nachweis"; then
    echo "::error::$nachweis ist kein Nachweis für linux/$plattform"
    exit 1
  fi
  python3 "$pruefung" "$sbom.cdx.json" "$verzeichnis/grype-schwelle-$plattform.json" \
    --arch "$plattform" --spdx "$sbom.spdx.json" --ausnahmen-nach "$ausnahmen"
done
# Angewandte Ausnahmen ab high (Gründe und Prüfdaten: .grype.yaml): verschiedene CVEs über
# beide Plattformen und Paketfunde je Plattform (CVE, Paket@Version, Typ, Plattform).
cves=$(cut -f1 "$ausnahmen" | sort -u | grep -c . || true)
paketfunde=$(sort -u "$ausnahmen" | grep -c . || true)

notizen=$(mktemp)
cat > "$notizen" << EOF
## Änderungen

$aenderungen

## Beleg

- Tests: ${TESTS:-?}
- Image (Multi-Arch-Index): \`$IMAGE@$DIGEST\`
- Gebaut aus Commit \`$GITHUB_SHA\` (Label \`org.opencontainers.image.revision\` am Image)
- Gepushtes Image je Plattform geprüft (Kette bis \`/healthz\`, Laufzeit-Nutzer, nur Port 8080, SIGTERM):
$(cat "$verzeichnis"/nachweis-amd64.md "$verzeichnis"/nachweis-arm64.md | sed 's/^/  /')
- Grype: je Plattform keine Funde ab \`$GRYPE_SCHWELLE\` (mit oder ohne Fix) außer begründeten
  Ausnahmen mit Prüfdatum aus \`.grype.yaml\` ($cves CVEs in $paketfunde Paketfunden, je
  Plattform gezählt); Berichte und angewandte Ausnahmen in den Artefakten \`release-*\`
  dieses Laufs
- SBOM- und Provenienz-Attestierung hängen am Image in der Registry
- Image keyless mit cosign signiert (Sigstore, Eintrag im Transparenzlog Rekor), im Lauf
  gegen diesen Workflow und Tag geprüft

## Pull

\`\`\`
docker pull $IMAGE@$DIGEST
\`\`\`

## Signatur prüfen

Mit cosign v3; die Signatur gilt nur, wenn sie aus dem Workflow \`ci.yml\` dieses Repositorys
beim Tag \`$TAG\` stammt:

\`\`\`
cosign verify $IMAGE@$DIGEST \\
  --certificate-identity "https://github.com/$GITHUB_REPOSITORY/.github/workflows/ci.yml@refs/tags/$TAG" \\
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
\`\`\`

## Kubernetes

Basis und Image gehören zusammen; beide sind unveränderlich festgelegt (Commit und Digest).
Für das Overlay (\`deploy/k8s/beispiel-overlay/kustomization.yaml\`):

\`\`\`yaml
resources:
  - https://github.com/$GITHUB_REPOSITORY//deploy/k8s?ref=$GITHUB_SHA
images:
  - name: southbyte-alertbridge
    newName: $IMAGE
    digest: $DIGEST
\`\`\`

## Stücklisten

Erzeugt mit Syft vom gepushten Image je Plattform: \`sbom.cdx.json\` und \`sbom.spdx.json\`
(linux/amd64), \`sbom-arm64.cdx.json\` und \`sbom-arm64.spdx.json\` (linux/arm64).
EOF

argumente=(--repo "$GITHUB_REPOSITORY" --verify-tag --title "$TAG" --notes-file "$notizen")
if [ "${VORAB:-false}" = "true" ]; then
  argumente+=(--prerelease)
fi
gh release create "$TAG" "$verzeichnis"/sbom*.json "${argumente[@]}"
