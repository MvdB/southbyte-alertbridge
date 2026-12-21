# SPDX-License-Identifier: MIT
"""Textprüfungen für Dockerfile und Kubernetes-Manifeste (Abnahme: nur ausgehend, gehärtet)."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WURZEL = Path(__file__).resolve().parent.parent
K8S = WURZEL / "deploy" / "k8s"
OVERLAY = K8S / "beispiel-overlay"
MANIFESTE = sorted(K8S.glob("*.yaml")) + sorted(OVERLAY.glob("*.yaml"))
BASIS_URL = (
    "https://github.com/MvdB/southbyte-alertbridge//deploy/k8s?ref=<Commit aus den Release-Notizen>"
)


def inhalt(pfad: Path) -> str:
    """Datei ohne Kommentarzeilen; auskommentierte Varianten zählen nicht."""
    zeilen = pfad.read_text(encoding="utf-8").splitlines()
    return "\n".join(z for z in zeilen if not z.lstrip().startswith("#"))


def test_manifeste_vollstaendig():
    assert {p.relative_to(K8S).as_posix() for p in MANIFESTE} == {
        "kustomization.yaml",
        "deployment.yaml",
        "service.yaml",
        "networkpolicy.yaml",
        "secret.example.yaml",
        "configmap.example.yaml",
        "beispiel-overlay/kustomization.yaml",
        "beispiel-overlay/certificate.yaml",
        "beispiel-overlay/egress-proxy.yaml",
        "beispiel-overlay/tls.yaml",
    }


def umgebung_im_deployment() -> dict[str, tuple[str, bool]]:
    """Variable -> (Quelle, optional); Quelle ist secret, configmap oder wert."""
    text = inhalt(K8S / "deployment.yaml")
    assert "envFrom" not in text, "nur einzeln benannte Variablen"
    block = text.split("\n          env:\n", 1)[1].split("\n          securityContext:", 1)[0]
    ergebnis = {}
    for eintrag in re.split(r"\n\s*- name: ", "\n" + block)[1:]:
        name, _, rest = eintrag.partition("\n")
        if "secretKeyRef" in rest:
            quelle = "secret"
        elif "configMapKeyRef" in rest:
            quelle = "configmap"
        else:
            quelle = "wert"
        if quelle != "wert":
            schluessel = re.search(r"key: ([A-Z_]+)", rest)[1]
            assert schluessel == name, f"{name} liest Schlüssel {schluessel}"
        ergebnis[name] = (quelle, "optional: true" in rest)
    return ergebnis


def test_deployment_reicht_genau_die_benoetigten_variablen_durch():
    """Gegen config.py: alles, was die Bridge liest, außer dem, was das Deployment fest
    vorgibt oder bewusst weglässt; dazu die Proxy-Variablen, die urllib liest."""
    quelltext = (WURZEL / "src" / "alertbridge" / "config.py").read_text(encoding="utf-8")
    gelesen = set(re.findall(r'(?:lesen|zahl)\("([A-Z_]+)"', quelltext))
    # BRIDGE_TLS_* setzt erst der Patch beispiel-overlay/tls.yaml.
    weggelassen = {"BRIDGE_PORT", "GIT_COMMIT", "BRIDGE_TLS_CERT", "BRIDGE_TLS_KEY"}
    proxy = {"HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE"}  # liest urllib bzw. ssl
    assert set(umgebung_im_deployment()) == (gelesen - weggelassen) | proxy


def test_ziel_der_zugangsdaten_nur_aus_dem_secret():
    umgebung = umgebung_im_deployment()
    aus_configmap = {n for n, (quelle, _) in umgebung.items() if quelle == "configmap"}
    assert aus_configmap == {"BRIDGE_LANG", "BRIDGE_MAX_CHARS", "LOG_LEVEL"}
    assert all(umgebung[n][1] for n in aus_configmap)
    pflicht = (
        "RAINBOW_HOST",
        "RAINBOW_APP_ID",
        "RAINBOW_APP_SECRET",
        "RAINBOW_LOGIN",
        "RAINBOW_PASSWORD",
        "BRIDGE_ROUTES",
    )
    for name in pflicht:
        assert umgebung[name] == ("secret", False), name
    weg = ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE")
    for name in (*weg, "RAINBOW_OHNE_ZERTIFIKATSPRUEFUNG"):
        assert umgebung[name] == ("secret", True), name
    assert umgebung["BRIDGE_OHNE_TLS"] == ("wert", False)


def test_configmap_beispiel_passt_zum_deployment():
    daten = inhalt(K8S / "configmap.example.yaml").split("\ndata:")[1]
    schluessel = set(re.findall(r"^\s+([A-Z_]+):", daten, re.M))
    aus_configmap = {n for n, (q, _) in umgebung_im_deployment().items() if q == "configmap"}
    assert schluessel == aus_configmap


def test_configmap_beispiel_enthaelt_keine_geheimnisse():
    text = inhalt(K8S / "configmap.example.yaml")
    daten = text.split("\ndata:")[1]
    for schluessel in ("APP_SECRET", "LOGIN", "PASSWORD", "BRIDGE_ROUTES"):
        assert schluessel not in daten


def test_configmap_beispiel_bestimmt_nicht_das_ziel_der_zugangsdaten():
    # Wer die ConfigMap ändern darf, soll Login und Passwort nicht umleiten können.
    daten = inhalt(K8S / "configmap.example.yaml").split("\ndata:")[1]
    for schluessel in ("RAINBOW_HOST", "PROXY", "SSL_CERT_FILE", "ZERTIFIKATSPRUEFUNG"):
        assert schluessel not in daten


def test_deployment_image_nur_als_platzhalter_ohne_tag():
    """Ohne Overlay ungültig (kein Pull), mit Overlay der Digest des Releases."""
    images = re.findall(r"image:\s*(\S+)", inhalt(K8S / "deployment.yaml"))
    assert images == ["southbyte-alertbridge@sha256:digest-im-overlay-setzen"]
    basis = inhalt(K8S / "kustomization.yaml")
    assert "images:" not in basis and "newTag" not in basis


def test_basis_ohne_zertifikat_fuer_das_service_mesh():
    text = inhalt(K8S / "deployment.yaml")
    assert re.search(r"- name: BRIDGE_OHNE_TLS\n\s+value: mesh\n", text)
    assert "tls" not in text.replace("BRIDGE_OHNE_TLS", "") and "volume" not in text.lower()
    assert text.count("scheme: HTTP\n") == 2 and "scheme: HTTPS" not in text
    # Istio liest das Protokoll aus dem Namen des Service-Ports.
    assert re.search(r"- name: http\n\s+port: 8080\n", inhalt(K8S / "service.yaml"))
    overlay = inhalt(OVERLAY / "kustomization.yaml")
    assert "certificate.yaml" not in overlay and "tls.yaml" not in overlay


def test_tls_patch_aus_secret_als_verzeichnis():
    text = inhalt(OVERLAY / "tls.yaml")
    assert re.search(r"- name: BRIDGE_OHNE_TLS\n\s+\$patch: delete\n", text)
    assert "secretName: southbyte-alertbridge-tls" in text
    assert re.search(r"mountPath: /tls\n\s+readOnly: true", text)
    assert "subPath" not in text  # sonst käme ein erneuertes Zertifikat nie an
    assert text.count("scheme: HTTPS") == 2
    assert "fsGroup: 10001" in text and "defaultMode: 0440" in text
    assert "secretName: southbyte-alertbridge-tls" in inhalt(OVERLAY / "certificate.yaml")


def test_tls_patch_steht_wortgleich_in_der_doku():
    doku = (WURZEL / "docs" / "betrieb.md").read_text(encoding="utf-8")
    assert inhalt(OVERLAY / "tls.yaml").strip() in doku


@pytest.mark.parametrize("pfad", MANIFESTE, ids=lambda p: p.name)
def test_kein_zugang_von_aussen(pfad):
    text = inhalt(pfad)
    assert not re.search(r"kind:\s*Ingress\b", text)
    for verboten in ("NodePort", "LoadBalancer", "hostPort", "hostNetwork", "externalIPs"):
        assert verboten not in text


def test_service_nur_clusterintern():
    assert re.search(r"^\s*type:\s*ClusterIP\s*$", inhalt(K8S / "service.yaml"), re.M)


@pytest.mark.parametrize(
    "zeile",
    [
        "replicas: 1",
        "type: Recreate",
        "automountServiceAccountToken: false",
        "runAsNonRoot: true",
        "runAsUser: 10001",
        "runAsGroup: 10001",
        "type: RuntimeDefault",
        "allowPrivilegeEscalation: false",
        "readOnlyRootFilesystem: true",
        'drop: ["ALL"]',
        "terminationGracePeriodSeconds: 15",
        "containerPort: 8080",
        "path: /healthz",
        "memory: 128Mi",
    ],
)
def test_deployment_sicherheitsfelder(zeile):
    assert zeile in inhalt(K8S / "deployment.yaml")


def test_networkpolicy_eingang_nur_absender_ausgang_nur_dns():
    text = inhalt(K8S / "networkpolicy.yaml")
    assert "- Ingress" in text and "- Egress" in text
    assert text.count('southbyte-alertbridge/absender: "true"') == 2
    assert set(re.findall(r"port:\s*(\d+)", text)) == {"8080", "53"}
    assert "ipBlock" not in text


def overlay_rendern(ziel: Path, ersetzungen: dict[str, str]) -> str:
    kubectl = shutil.which("kubectl")
    if kubectl is None:
        pytest.skip("braucht kubectl (kustomize)")
    basis = os.path.relpath(K8S, ziel).replace(os.sep, "/")
    for datei in OVERLAY.glob("*.yaml"):
        text = datei.read_text(encoding="utf-8").replace(BASIS_URL, basis)
        for alt, neu in ersetzungen.items():
            text = text.replace(alt, neu)
        (ziel / datei.name).write_text(text, encoding="utf-8")
    ergebnis = subprocess.run(
        [kubectl, "kustomize", str(ziel)], capture_output=True, encoding="utf-8", timeout=60
    )
    assert ergebnis.returncode == 0, ergebnis.stderr
    return ergebnis.stdout


def test_overlay_setzt_digest_namespace_und_proxy(tmp_path):
    digest = "sha256:" + "0123456789abcdef" * 4  # nur Testwert, kein Release
    text = overlay_rendern(
        tmp_path,
        {
            "<namespace>": "alarme",
            "sha256:<Digest aus den Release-Notizen>": digest,
            "<Proxy-IP>": "192.0.2.10",
            "<Proxy-Port>": "3128",
        },
    )
    assert re.findall(r"image: (\S+)", text) == [f"ghcr.io/mvdb/southbyte-alertbridge@{digest}"]
    assert "cidr: 192.0.2.10/32" in text and "port: 3128" in text
    assert "port: 443" not in text
    assert "kind: Certificate" not in text and "value: mesh" in text
    assert set(re.findall(r"^  namespace: (\S+)$", text, re.M)) == {"alarme"}
    # Proxy-Freigabe als eigene Policy neben der Basis-Policy (fällt sie weg, bleibt die Basis).
    policies = [d for d in text.split("\n---\n") if "kind: NetworkPolicy" in d]
    assert len(policies) == 2
    basis = next(p for p in policies if "name: southbyte-alertbridge\n" in p)
    assert "ipBlock" not in basis and "- Ingress" in basis and "- Egress" in basis
    proxy = next(p for p in policies if "southbyte-alertbridge-egress-proxy" in p)
    assert "cidr: 192.0.2.10/32" in proxy and "- Ingress" not in proxy


def test_overlay_mit_zertifikat_schaltet_tls_ein(tmp_path):
    """Die auskommentierte Variante: Certificate und Patch tls.yaml statt Service-Mesh."""
    text = overlay_rendern(
        tmp_path,
        {
            "<namespace>": "alarme",
            "<Issuer der internen CA>": "interne-ca",
            "  # - certificate.yaml": "  - certificate.yaml",
            "# patches:\n#   - path: tls.yaml": "patches:\n  - path: tls.yaml",
        },
    )
    assert "kind: Certificate" in text and "southbyte-alertbridge.alarme.svc" in text
    deployment = next(d for d in text.split("\n---\n") if "kind: Deployment" in d)
    assert "BRIDGE_OHNE_TLS" not in deployment
    assert "value: /tls/tls.crt" in deployment and "value: /tls/tls.key" in deployment
    assert deployment.count("scheme: HTTPS") == 2 and "scheme: HTTP\n" not in deployment
    assert deployment.count("path: /healthz") == 2 and deployment.count("port: webhook") == 2
    assert "secretName: southbyte-alertbridge-tls" in deployment and "fsGroup: 10001" in deployment
    assert re.search(r"mountPath: /tls\n\s+name: tls\n\s+readOnly: true", deployment)
    service = next(d for d in text.split("\n---\n") if "kind: Service" in d)
    assert "name: https\n" in service and "targetPort: webhook" in service
    assert "name: http\n" not in service


def test_overlay_basis_nur_per_commit_hash_nie_per_tag_oder_branch():
    """Ein Tag oder Branch lässt sich verschieben und änderte die Manifeste, obwohl das Image
    per Digest fest ist. Die Vorlage verlangt den vollen Commit aus den Release-Notizen; die
    Zusammengehörigkeit prüft werkzeuge/overlay_pruefen.sh (tests/test_release.py)."""
    text = inhalt(OVERLAY / "kustomization.yaml")
    remote = re.findall(r"^\s*- (https?://.+)$", text, re.M)
    assert remote == [BASIS_URL]
    assert "v-version" not in text and "ref=v" not in text
    # Release-Notizen und Image-Label tragen genau diesen Commit.
    release = (WURZEL / ".github" / "skripte" / "release-anlegen.sh").read_text(encoding="utf-8")
    assert "//deploy/k8s?ref=$GITHUB_SHA" in release
    dockerfile = (WURZEL / "Dockerfile").read_text(encoding="utf-8")
    assert 'org.opencontainers.image.revision="${REVISION}"' in dockerfile


def test_overlay_mit_platzhaltern_ergibt_keinen_gueltigen_stand(tmp_path):
    """Vergessene Platzhalter: ungültiger Image-Name, CIDR, Port und Namespace. Kubernetes
    nimmt das nicht an, statt mit ungeprüftem Image oder offenem Egress zu laufen."""
    text = overlay_rendern(tmp_path, {})
    image = "image: ghcr.io/mvdb/southbyte-alertbridge@sha256:<Digest aus den Release-Notizen>"
    assert image in text
    assert "cidr: <Proxy-IP>/32" in text and "port: <Proxy-Port>" in text


def test_secret_beispiel_enthaelt_nur_platzhalter():
    daten = inhalt(K8S / "secret.example.yaml").split("stringData:")[1]
    werte = re.findall(r'^\s+([A-Z_]+):\s*"?(.*?)"?\s*$', daten, re.M)
    assert len(werte) == 6
    for name, wert in werte:
        if name != "RAINBOW_HOST":
            assert wert.startswith("<") and wert.endswith(">"), name


def test_dockerfile():
    text = inhalt(WURZEL / "Dockerfile")
    assert re.search(r"^FROM python:\$\{PYTHON_VERSION\}-slim@sha256:[0-9a-f]{64}$", text, re.M)
    assert "USER 10001:10001" in text
    assert re.findall(r"^COPY .*$", text, re.M) == ["COPY src/ /app/src/"]
    assert not re.search(r"\b(pip|apt-get|apk) ", text)
    assert 'ENTRYPOINT ["python", "-m", "alertbridge"]' in text


def test_dockerignore_ist_positivliste():
    text = inhalt(WURZEL / ".dockerignore")
    assert [z for z in text.splitlines() if z][:2] == ["*", "!src/"]
