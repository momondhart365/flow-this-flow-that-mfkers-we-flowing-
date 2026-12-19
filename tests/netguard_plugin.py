"""pytest plugin that blocks ALL outbound (non-loopback) sockets for the whole run.

Usage:  PYTHONPATH=tests pytest -p netguard_plugin -o addopts="" -q

Loopback (127.0.0.1 / ::1 / localhost) stays allowed so the OAuth loopback-listener test can
run; every other `socket.connect` / `socket.create_connection` raises AssertionError.
"""

from __future__ import annotations

import socket

_LOOPBACK = {"127.0.0.1", "::1", "localhost", ""}
_orig_connect = socket.socket.connect
_orig_connect_ex = socket.socket.connect_ex
_orig_create_connection = socket.create_connection


def _host_of(address):
    if isinstance(address, tuple) and address:
        return str(address[0])
    return None


def _guard(address):
    host = _host_of(address)
    if host is not None and host not in _LOOPBACK:
        raise AssertionError(f"netguard: outbound network access attempted to {address!r}")


def _connect(self, address):
    _guard(address)
    return _orig_connect(self, address)


def _connect_ex(self, address):
    _guard(address)
    return _orig_connect_ex(self, address)


def _create_connection(address, *args, **kwargs):
    _guard(address)
    return _orig_create_connection(address, *args, **kwargs)


def pytest_configure(config):
    socket.socket.connect = _connect
    socket.socket.connect_ex = _connect_ex
    socket.create_connection = _create_connection
    config._netguard_installed = True


def pytest_unconfigure(config):
    if getattr(config, "_netguard_installed", False):
        socket.socket.connect = _orig_connect
        socket.socket.connect_ex = _orig_connect_ex
        socket.create_connection = _orig_create_connection
