# SPDX-License-Identifier: MIT
"""Netzsperre für alle Tests: Kein Test erreicht etwas außer Loopback."""

import ipaddress
import socket
from pathlib import Path

import pytest
from testdaten import ENV, NetzZugriff, zertifikate

from alertbridge import config


@pytest.fixture(scope="session")
def tls_dateien(tmp_path_factory) -> Path:
    return zertifikate(tmp_path_factory.mktemp("tls"))


def _loopback(host: object) -> bool:
    if host in ("localhost", "", None):
        return True
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def netzsperre(monkeypatch):
    echt_connect = socket.socket.connect
    echt_connect_ex = socket.socket.connect_ex
    echt_getaddrinfo = socket.getaddrinfo

    def pruefen(sock: socket.socket, adresse: object) -> None:
        if sock.family in (socket.AF_INET, socket.AF_INET6) and not _loopback(adresse[0]):
            raise NetzZugriff(f"Verbindung nach außen: {adresse[0]}")

    def connect(sock, adresse):
        pruefen(sock, adresse)
        return echt_connect(sock, adresse)

    def connect_ex(sock, adresse):
        pruefen(sock, adresse)
        return echt_connect_ex(sock, adresse)

    def getaddrinfo(host, *args, **kwargs):
        if not _loopback(host):
            raise NetzZugriff(f"Namensauflösung nach außen: {host}")
        return echt_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture
def konfig() -> config.Konfig:
    return config.laden(ENV)
