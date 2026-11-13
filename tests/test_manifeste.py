# SPDX-License-Identifier: MIT
"""Textprüfungen für Dockerfile und Kubernetes-Manifeste (Abnahme: nur ausgehend, gehärtet)."""

import re
from pathlib import Path

import pytest

WURZEL = Path(__file__).resolve().parent.parent
K8S = WURZEL / "deploy" / "k8s"
MANIFESTE = sorted(K8S.glob("*.yaml"))


def inhalt(pfad: Path) -> str:
    """Datei ohne Kommentarzeilen; auskommentierte Varianten zählen nicht."""
    zeilen = pfad.read_text(encoding="utf-8").splitlines()
    return "\n".join(z for z in zeilen if not z.lstrip().startswith("#"))


def test_manifeste_vollstaendig():
    assert {p.name for p in MANIFESTE} == {
        "kustomization.yaml",
        "deployment.yaml",
        "service.yaml",
        "networkpolicy.yaml",
        "secret.example.yaml",
        "configmap.example.yaml",
    }


def test_configmap_beispiel_enthaelt_keine_geheimnisse():
    text = inhalt(K8S / "configmap.example.yaml")
    daten = text.split("data:")[1]
    for schluessel in ("APP_SECRET", "LOGIN", "PASSWORD", "BRIDGE_ROUTES"):
        assert schluessel not in daten


def test_configmap_beispiel_bestimmt_nicht_das_ziel_der_zugangsdaten():
    # Wer die ConfigMap ändern darf, soll Login und Passwort nicht umleiten können.
    daten = inhalt(K8S / "configmap.example.yaml").split("data:")[1]
    for schluessel in ("RAINBOW_HOST", "PROXY", "SSL_CERT_FILE"):
        assert schluessel not in daten


def test_deployment_secret_ist_letzte_quelle_configmap_optional():
    text = inhalt(K8S / "deployment.yaml")
    assert text.index("configMapRef:") < text.index("secretRef:")
    assert re.search(
        r"configMapRef:\s*\n\s*name: southbyte-alertbridge\s*\n\s*optional: true", text
    )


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


def test_networkpolicy_nur_absender_dns_und_https():
    text = inhalt(K8S / "networkpolicy.yaml")
    assert "- Ingress" in text and "- Egress" in text
    assert text.count('southbyte-alertbridge/absender: "true"') == 2
    assert set(re.findall(r"port:\s*(\d+)", text)) == {"8080", "53", "443"}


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
