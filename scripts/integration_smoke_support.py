#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""Support helpers for the real-integration smoke tests.

This module contains the reusable, Docker-independent logic: Collector config
generation, temporary certificate creation, OTLP JSON parsing, payload
assertions, and the Docker Collector lifecycle. The ``integration_smoke.py``
entry point adds the SDK scenarios and the real A2A transport smoke test.
"""

from __future__ import annotations

import atexit
import hmac
import http.client
import http.server
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_IMAGE = "otel/opentelemetry-collector:0.139.0"
DEFAULT_WAIT = 30.0
DEFAULT_FLUSH_TIMEOUT = 20.0
SCOPE_NAME = "a2at.observability"
A2A_SCOPE_NAME = "a2a-python-sdk.otel"
TRACEPARENT_PATTERN = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")

# Mode -> (SDK protocol, Collector security profile)
MODES: dict[str, tuple[str, str]] = {
    "plain-http": ("http/protobuf", "plain"),
    "plain-grpc": ("grpc", "plain"),
    "tls-http": ("http/protobuf", "tls"),
    "tls-grpc": ("grpc", "tls"),
    "mtls-http": ("http/protobuf", "mtls"),
    "mtls-grpc": ("grpc", "mtls"),
}
AUTH_MODE = "auth-http"
ALL_MODES: tuple[str, ...] = (*MODES, AUTH_MODE)
SECURITY_PROFILES = ("plain", "tls", "mtls")
ACTIVE_CONTAINERS: set[str] = set()


class SmokeError(RuntimeError):
    """Raised when the environment or a smoke assertion fails."""


@dataclass(frozen=True)
class Certificates:
    directory: Path
    ca_cert: Path
    server_cert: Path
    server_key: Path
    client_cert: Path
    client_key: Path


@dataclass(frozen=True)
class SpanRecord:
    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    kind: int
    scope: str
    resource: dict[str, Any]
    attributes: dict[str, Any]


@dataclass(frozen=True)
class LogRecordView:
    body: str
    event_name: str | None
    severity_text: str | None
    trace_id: str | None
    span_id: str | None
    scope: str
    resource: dict[str, Any]
    attributes: dict[str, Any]


@dataclass(frozen=True)
class MetricRecord:
    name: str
    scope: str
    kind: str
    points: tuple[dict[str, Any], ...]
    resource: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Certificates and Collector configuration
# ---------------------------------------------------------------------------


def find_openssl(explicit: str | None = None) -> str:
    """Locate an OpenSSL executable, preferring an explicit path."""

    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    else:
        on_path = shutil.which("openssl")
        if on_path:
            candidates.append(on_path)
        git = shutil.which("git")
        if git:
            git_root = Path(git).resolve().parent.parent
            candidates.extend(
                [str(git_root / "usr" / "bin" / "openssl.exe"), str(git_root / "usr" / "bin" / "openssl")]
            )
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        candidates.extend(
            [
                str(Path(program_files) / "Git" / "usr" / "bin" / "openssl.exe"),
                r"C:\Program Files\Git\usr\bin\openssl.exe",
                "/usr/bin/openssl",
                "/usr/local/bin/openssl",
            ]
        )
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return str(path)
    raise SmokeError(
        "OpenSSL was not found. Install OpenSSL or pass --openssl <path>. "
        "On Windows, Git for Windows bundles it at C:\\Program Files\\Git\\usr\\bin\\openssl.exe."
    )


def _run_openssl(openssl: str, *arguments: str) -> None:
    result = subprocess.run([openssl, *arguments], capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise SmokeError(f"OpenSSL command failed ({' '.join(arguments[:2])}): {detail}")


def generate_certificates(
    openssl: str, directory: Path, *, server_san: str = "DNS:localhost,IP:127.0.0.1"
) -> Certificates:
    """Create a throwaway CA, server certificate, and client certificate.

    ``server_san`` allows negative TLS checks to issue a certificate that is
    valid for another name only. The default covers ``localhost`` and
    ``127.0.0.1``.
    """

    directory.mkdir(parents=True, exist_ok=True)
    ca_key = directory / "ca-key.pem"
    ca_cert = directory / "ca-cert.pem"
    server_key = directory / "server-key.pem"
    server_csr = directory / "server.csr"
    server_cert = directory / "server-cert.pem"
    client_key = directory / "client-key.pem"
    client_csr = directory / "client.csr"
    client_cert = directory / "client-cert.pem"

    _run_openssl(
        openssl,
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        str(ca_key),
        "-out",
        str(ca_cert),
        "-days",
        "2",
        "-sha256",
        "-subj",
        "/CN=OpenAN Integration Smoke CA",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
    )
    server_ext = directory / "server.ext"
    server_ext.write_text(
        f"subjectAltName={server_san}\nextendedKeyUsage=serverAuth\nkeyUsage=digitalSignature,keyEncipherment\n",
        encoding="ascii",
    )
    _run_openssl(
        openssl,
        "req",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        str(server_key),
        "-out",
        str(server_csr),
        "-subj",
        "/CN=localhost",
    )
    _run_openssl(
        openssl,
        "x509",
        "-req",
        "-in",
        str(server_csr),
        "-CA",
        str(ca_cert),
        "-CAkey",
        str(ca_key),
        "-CAcreateserial",
        "-out",
        str(server_cert),
        "-days",
        "2",
        "-sha256",
        "-extfile",
        str(server_ext),
    )
    client_ext = directory / "client.ext"
    client_ext.write_text(
        "extendedKeyUsage=clientAuth\nkeyUsage=digitalSignature,keyEncipherment\n",
        encoding="ascii",
    )
    _run_openssl(
        openssl,
        "req",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        str(client_key),
        "-out",
        str(client_csr),
        "-subj",
        "/CN=openan-smoke-client",
    )
    _run_openssl(
        openssl,
        "x509",
        "-req",
        "-in",
        str(client_csr),
        "-CA",
        str(ca_cert),
        "-CAkey",
        str(ca_key),
        "-CAcreateserial",
        "-out",
        str(client_cert),
        "-days",
        "2",
        "-sha256",
        "-extfile",
        str(client_ext),
    )
    return Certificates(
        directory=directory,
        ca_cert=ca_cert,
        server_cert=server_cert,
        server_key=server_key,
        client_cert=client_cert,
        client_key=client_key,
    )


def build_collector_config(security: str = "plain") -> str:
    """Build a Collector configuration for one security profile."""

    if security not in SECURITY_PROFILES:
        raise ValueError(f"unknown security profile: {security}")
    grpc: dict[str, Any] = {"endpoint": "0.0.0.0:4317"}
    http: dict[str, Any] = {"endpoint": "0.0.0.0:4318"}
    if security in {"tls", "mtls"}:
        tls: dict[str, Any] = {
            "cert_file": "/certs/server-cert.pem",
            "key_file": "/certs/server-key.pem",
        }
        if security == "mtls":
            tls["client_ca_file"] = "/certs/ca-cert.pem"
        grpc["tls"] = tls
        http["tls"] = dict(tls)
    config: dict[str, Any] = {
        "receivers": {"otlp": {"protocols": {"grpc": grpc, "http": http}}},
        "exporters": {
            "file/traces": {"path": "/out/traces.json", "flush_interval": "100ms"},
            "file/metrics": {"path": "/out/metrics.json", "flush_interval": "100ms"},
            "file/logs": {"path": "/out/logs.json", "flush_interval": "100ms"},
        },
        "service": {
            "pipelines": {
                "traces": {"receivers": ["otlp"], "exporters": ["file/traces"]},
                "metrics": {"receivers": ["otlp"], "exporters": ["file/metrics"]},
                "logs": {"receivers": ["otlp"], "exporters": ["file/logs"]},
            }
        },
    }
    return yaml.safe_dump(config, sort_keys=False)


# ---------------------------------------------------------------------------
# Docker Collector lifecycle
# ---------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _cleanup_containers() -> None:
    for name in list(ACTIVE_CONTAINERS):
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True, timeout=60)
        ACTIVE_CONTAINERS.discard(name)


atexit.register(_cleanup_containers)


def _container_running(name: str) -> bool:
    result = subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Running}}", name],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result.returncode == 0 and result.stdout.strip() == "true"


def _wait_for_port(name: str, port: int, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _container_running(name):
            raise SmokeError(f"Collector container {name} exited before opening port {port}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise SmokeError(f"Collector port 127.0.0.1:{port} was not ready within {timeout:.1f}s")


class CollectorInstance:
    """One Docker Collector container bound to random host ports."""

    def __init__(
        self,
        *,
        mode: str,
        security: str,
        image: str,
        case_dir: Path,
        certs: Certificates | None,
        wait_timeout: float,
        http_port: int | None = None,
        grpc_port: int | None = None,
    ) -> None:
        self.mode = mode
        self.security = security
        self.image = image
        self.case_dir = case_dir
        self.out_dir = case_dir / "out"
        self.certs = certs
        self.wait_timeout = wait_timeout
        self.http_port = http_port if http_port is not None else free_port()
        self.grpc_port = grpc_port if grpc_port is not None else free_port()
        self.name = f"openan-smoke-{mode}-{os.getpid()}-{secrets.token_hex(3)}"

    def start(self) -> None:
        self.case_dir.mkdir(parents=True, exist_ok=True)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        config_path = self.case_dir / "collector.yaml"
        config_path.write_text(build_collector_config(self.security), encoding="utf-8")
        command = [
            "docker",
            "run",
            "-d",
            "--name",
            self.name,
            "-v",
            f"{self.case_dir}:/cfg:ro",
            "-v",
            f"{self.out_dir}:/out",
        ]
        if self.certs is not None:
            command.extend(["-v", f"{self.certs.directory}:/certs:ro"])
        command.extend(
            [
                "-p",
                f"127.0.0.1:{self.http_port}:4318",
                "-p",
                f"127.0.0.1:{self.grpc_port}:4317",
                self.image,
                "--config=/cfg/collector.yaml",
            ]
        )
        result = subprocess.run(command, capture_output=True, text=True, timeout=180)
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise SmokeError(f"failed to start Collector ({self.mode}): {detail}")
        ACTIVE_CONTAINERS.add(self.name)
        try:
            _wait_for_port(self.name, self.http_port, self.wait_timeout)
            _wait_for_port(self.name, self.grpc_port, self.wait_timeout)
        except SmokeError as error:
            logs = self.logs()
            self.stop()
            raise SmokeError(f"{error}\n--- Collector logs ({self.mode}) ---\n{logs[-4000:]}") from error

    def logs(self) -> str:
        result = subprocess.run(["docker", "logs", self.name], capture_output=True, text=True, timeout=30)
        return ((result.stdout or "") + (result.stderr or "")).strip()

    def stop(self) -> None:
        if self.name in ACTIVE_CONTAINERS:
            subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, text=True, timeout=60)
            ACTIVE_CONTAINERS.discard(self.name)


# ---------------------------------------------------------------------------
# Local authentication gateway and negative-check helpers
# ---------------------------------------------------------------------------


def bearer_token_matches(header_value: str | None, token: str) -> bool:
    """Return ``True`` only for an exact ``Bearer <token>`` header value."""

    if not header_value or not token:
        return False
    scheme, separator, value = header_value.partition(" ")
    return scheme.lower() == "bearer" and bool(separator) and bool(value) and hmac.compare_digest(value, token)


class _GatewayServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        # TLS handshake failures are expected in negative checks; keep them quiet.
        return


class BearerAuthGateway:
    """TLS-terminating HTTP proxy that authenticates OTLP/HTTP requests.

    The cached core Collector image does not include the contrib
    ``bearertokenauth`` extension. This gateway lets the smoke test exercise a
    real authenticated OTLP/HTTP path against the core Collector: only requests
    carrying both the expected ``Authorization: Bearer <token>`` header and the
    expected custom header (``x-openan-api-key`` by default) are forwarded to
    the Collector's plaintext OTLP/HTTP receiver. Requests with a missing or
    wrong credential are rejected locally and never reach the Collector.

    Production deployments should use the Collector's own authenticator
    extension; see ``examples/collector-auth-tls-config.yaml``.
    """

    def __init__(
        self,
        *,
        token: str,
        api_key: str,
        upstream_port: int,
        certs: Certificates,
        api_key_header: str = "x-openan-api-key",
    ) -> None:
        self.token = token
        self.api_key = api_key
        self.api_key_header = api_key_header
        self.upstream_port = upstream_port
        self.certs = certs
        self._lock = threading.Lock()
        self._requests: list[dict[str, Any]] = []
        self._server: _GatewayServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    @property
    def requests(self) -> list[dict[str, Any]]:
        """Return a copy of the recorded ``{"path", "status"}`` gateway requests."""

        with self._lock:
            return [dict(entry) for entry in self._requests]

    def start(self) -> int:
        """Start serving on a random localhost port and return it."""

        if self._server is not None:
            raise SmokeError("authentication gateway is already running")
        gateway = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _reply(self, status: int, payload: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(length) if length else b""
                status = 0
                if not bearer_token_matches(self.headers.get("Authorization"), gateway.token):
                    status = 401
                elif not hmac.compare_digest(self.headers.get(gateway.api_key_header) or "", gateway.api_key):
                    status = 403
                if status:
                    gateway._record(self.path, status)
                    self._reply(status, b'{"error":"unauthorized"}')
                    return
                try:
                    connection = http.client.HTTPConnection("127.0.0.1", gateway.upstream_port, timeout=15)
                    try:
                        headers = {
                            key: value
                            for key, value in self.headers.items()
                            if key.lower() not in {"host", "authorization", gateway.api_key_header, "connection"}
                        }
                        connection.request("POST", self.path, body=body, headers=headers)
                        response = connection.getresponse()
                        payload = response.read()
                        upstream_status = response.status
                        response_headers = [
                            (key, value)
                            for key, value in response.getheaders()
                            if key.lower() not in {"connection", "transfer-encoding", "content-length"}
                        ]
                    finally:
                        connection.close()
                except (OSError, http.client.HTTPException):
                    gateway._record(self.path, 502)
                    self._reply(502, b'{"error":"upstream unavailable"}')
                    return
                gateway._record(self.path, upstream_status)
                self.send_response(upstream_status)
                for key, value in response_headers:
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = _GatewayServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(self.certs.server_cert), str(self.certs.server_key))
        server.socket = context.wrap_socket(server.socket, server_side=True)
        self._server = server
        self.port = int(server.server_address[1])
        self._thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="openan-smoke-auth-gateway",
            daemon=True,
        )
        self._thread.start()
        return self.port

    def _record(self, path: str, status: int) -> None:
        with self._lock:
            self._requests.append({"path": path, "status": status})

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self) -> BearerAuthGateway:
        self.start()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.stop()


class HangingTcpServer:
    """Accept TCP connections and never answer, to test a flush deadline."""

    def __init__(self) -> None:
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(8)
        self._socket.settimeout(0.2)
        self.port = int(self._socket.getsockname()[1])
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._connections: list[socket.socket] = []
        self._accepted = 0
        self._thread = threading.Thread(target=self._accept_loop, name="openan-smoke-hanging-server", daemon=True)

    def start(self) -> int:
        self._thread.start()
        return self.port

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _ = self._socket.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                self._connections.append(connection)
                self._accepted += 1

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    @property
    def accepted(self) -> int:
        with self._lock:
            return self._accepted

    def close(self) -> None:
        self._stop.set()
        try:
            self._socket.close()
        except OSError:
            pass
        with self._lock:
            connections = list(self._connections)
            self._connections.clear()
        for connection in connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                connection.close()
            except OSError:
                pass
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=5)


def assert_no_collector_output(out_dir: Path, service_name: str) -> None:
    """Assert no Collector output contains records for ``service_name``."""

    extractors = (
        ("traces.json", spans_from_otlp),
        ("logs.json", logs_from_otlp),
        ("metrics.json", metrics_from_otlp),
    )
    for filename, extractor in extractors:
        path = out_dir / filename
        if not path.exists():
            continue
        records = extractor(read_otlp_json(path))
        unexpected = [record for record in records if record.resource.get("service.name") == service_name]
        assert not unexpected, (
            f"Collector unexpectedly received {len(unexpected)} {filename} record(s) for {service_name}"
        )


# ---------------------------------------------------------------------------
# OTLP JSON parsing and assertions
# ---------------------------------------------------------------------------


def attr_map(attributes: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Convert OTLP JSON attribute entries into a plain dictionary."""

    result: dict[str, Any] = {}
    for entry in attributes or []:
        value = entry.get("value", {})
        if not isinstance(value, dict):
            result[entry.get("key", "")] = value
            continue
        if "stringValue" in value:
            result[entry.get("key", "")] = value["stringValue"]
        elif "boolValue" in value:
            result[entry.get("key", "")] = bool(value["boolValue"])
        elif "intValue" in value:
            result[entry.get("key", "")] = int(value["intValue"])
        elif "doubleValue" in value:
            result[entry.get("key", "")] = float(value["doubleValue"])
        else:
            result[entry.get("key", "")] = value
    return result


def read_otlp_json(path: Path) -> list[dict[str, Any]]:
    """Read concatenated or newline-delimited JSON objects from a file exporter output."""

    text = path.read_text(encoding="utf-8")
    decoder = json.JSONDecoder()
    objects: list[dict[str, Any]] = []
    index = 0
    while True:
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            break
        obj, end = decoder.raw_decode(text, index)
        objects.append(obj)
        index = end
    return objects


def spans_from_otlp(objects: list[dict[str, Any]]) -> list[SpanRecord]:
    spans: list[SpanRecord] = []
    for obj in objects:
        for resource_span in obj.get("resourceSpans", []):
            resource = attr_map(resource_span.get("resource", {}).get("attributes"))
            for scope_span in resource_span.get("scopeSpans", []):
                scope = scope_span.get("scope", {}).get("name", "")
                for span in scope_span.get("spans", []):
                    spans.append(
                        SpanRecord(
                            trace_id=span.get("traceId", ""),
                            span_id=span.get("spanId", ""),
                            parent_span_id=span.get("parentSpanId") or None,
                            name=span.get("name", ""),
                            kind=int(span.get("kind", 0)),
                            scope=scope,
                            resource=resource,
                            attributes=attr_map(span.get("attributes")),
                        )
                    )
    return spans


def logs_from_otlp(objects: list[dict[str, Any]]) -> list[LogRecordView]:
    records: list[LogRecordView] = []
    for obj in objects:
        for resource_log in obj.get("resourceLogs", []):
            resource = attr_map(resource_log.get("resource", {}).get("attributes"))
            for scope_log in resource_log.get("scopeLogs", []):
                scope = scope_log.get("scope", {}).get("name", "")
                for record in scope_log.get("logRecords", []):
                    body = record.get("body", {})
                    records.append(
                        LogRecordView(
                            body=body.get("stringValue", "") if isinstance(body, dict) else str(body),
                            event_name=record.get("eventName"),
                            severity_text=record.get("severityText"),
                            trace_id=record.get("traceId"),
                            span_id=record.get("spanId"),
                            scope=scope,
                            resource=resource,
                            attributes=attr_map(record.get("attributes")),
                        )
                    )
    return records


def metrics_from_otlp(objects: list[dict[str, Any]]) -> list[MetricRecord]:
    records: list[MetricRecord] = []
    for obj in objects:
        for resource_metric in obj.get("resourceMetrics", []):
            resource = attr_map(resource_metric.get("resource", {}).get("attributes"))
            for scope_metric in resource_metric.get("scopeMetrics", []):
                scope = scope_metric.get("scope", {}).get("name", "")
                for metric in scope_metric.get("metrics", []):
                    kind = next(
                        (key for key in ("sum", "histogram", "gauge", "exponentialHistogram") if key in metric),
                        "unknown",
                    )
                    data = metric.get(kind, {}) if kind != "unknown" else {}
                    points: list[dict[str, Any]] = []
                    for point in data.get("dataPoints", []):
                        entry: dict[str, Any] = {
                            "attributes": attr_map(point.get("attributes")),
                            "exemplars": [
                                {"trace_id": exemplar.get("traceId"), "span_id": exemplar.get("spanId")}
                                for exemplar in point.get("exemplars", [])
                            ],
                            "count": None,
                            "sum": None,
                            "value": None,
                        }
                        if kind in {"histogram", "exponentialHistogram"}:
                            entry["count"] = int(point.get("count", 0))
                            entry["sum"] = float(point["sum"]) if "sum" in point else None
                        elif kind == "sum":
                            if "asInt" in point:
                                entry["value"] = int(point["asInt"])
                            elif "asDouble" in point:
                                entry["value"] = float(point["asDouble"])
                        points.append(entry)
                    records.append(
                        MetricRecord(
                            name=metric.get("name", ""),
                            scope=scope,
                            kind=kind,
                            points=tuple(points),
                            resource=resource,
                        )
                    )
    return records


def spans_from_readable(readable_spans: list[Any]) -> list[SpanRecord]:
    """Convert OpenTelemetry SDK ReadableSpan objects into SpanRecord values."""

    kind_map = {0: 1, 1: 2, 2: 3, 3: 4, 4: 5}
    records: list[SpanRecord] = []
    for span in readable_spans:
        scope = span.instrumentation_scope.name if span.instrumentation_scope is not None else ""
        parent = span.parent.span_id if span.parent is not None else None
        records.append(
            SpanRecord(
                trace_id=f"{span.context.trace_id:032x}",
                span_id=f"{span.context.span_id:016x}",
                parent_span_id=f"{parent:016x}" if parent else None,
                name=span.name,
                kind=kind_map.get(span.kind.value, 0),
                scope=scope,
                resource={},
                attributes=dict(span.attributes or {}),
            )
        )
    return records


def metrics_from_inmemory(data: Any) -> list[MetricRecord]:
    """Convert OpenTelemetry SDK MetricsData into MetricRecord values."""

    records: list[MetricRecord] = []
    if data is None:
        return records
    for resource_metric in data.resource_metrics:
        for scope_metric in resource_metric.scope_metrics:
            for metric in scope_metric.metrics:
                kind = type(metric.data).__name__.lower()
                if kind == "exponentialhistogram":
                    kind = "exponentialHistogram"
                points: list[dict[str, Any]] = []
                for point in metric.data.data_points:
                    points.append(
                        {
                            "attributes": dict(point.attributes or {}),
                            "exemplars": [
                                {
                                    "trace_id": f"{exemplar.trace_id:032x}",
                                    "span_id": f"{exemplar.span_id:016x}",
                                }
                                for exemplar in (getattr(point, "exemplars", None) or [])
                            ],
                            "count": getattr(point, "count", None),
                            "sum": getattr(point, "sum", None),
                            "value": getattr(point, "value", None),
                        }
                    )
                records.append(
                    MetricRecord(
                        name=metric.name,
                        scope=scope_metric.scope.name,
                        kind=kind,
                        points=tuple(points),
                        resource={},
                    )
                )
    return records


def validate_collector_outputs(out_dir: Path, mode: str, service_name: str) -> str:
    """Assert the Collector received the expected trace, log, and metric payloads."""

    spans = spans_from_otlp(read_otlp_json(out_dir / "traces.json"))
    logs = logs_from_otlp(read_otlp_json(out_dir / "logs.json"))
    metrics = metrics_from_otlp(read_otlp_json(out_dir / "metrics.json"))
    workflow_id = f"wf-{mode}"

    workflow_spans = [
        span
        for span in spans
        if span.name == "workflow" and span.scope == SCOPE_NAME and span.resource.get("service.name") == service_name
    ]
    assert len(workflow_spans) == 1, f"expected one workflow span for {mode}, got {len(workflow_spans)}"
    span = workflow_spans[0]
    expected_span_attributes = {
        "gen_ai.agent.a2at.workflow.id": workflow_id,
        "gen_ai.agent.a2at.workflow.type": "smoke",
        "gen_ai.agent.a2at.workflow.status": "completed",
        "gen_ai.agent.a2at.workflow.automated": True,
    }
    for key, expected in expected_span_attributes.items():
        assert span.attributes.get(key) == expected, (
            f"span attribute {key}: {span.attributes.get(key)!r} != {expected!r}"
        )
    assert span.kind == 1, f"expected INTERNAL span kind, got {span.kind}"
    assert len(span.trace_id) == 32 and len(span.span_id) == 16, "invalid trace or span id"

    log_records = [
        record
        for record in logs
        if record.scope == SCOPE_NAME
        and record.resource.get("service.name") == service_name
        and record.body == f"smoke log {mode}"
    ]
    assert len(log_records) == 1, f"expected one smoke log for {mode}, got {len(log_records)}"
    log = log_records[0]
    assert log.event_name == "workflow", f"unexpected log eventName: {log.event_name!r}"
    assert log.severity_text == "INFO", f"unexpected severityText: {log.severity_text!r}"
    assert log.trace_id == span.trace_id and log.span_id == span.span_id, (
        f"log trace context {log.trace_id}/{log.span_id} does not match span {span.trace_id}/{span.span_id}"
    )
    for key, expected in (
        ("gen_ai.agent.a2at.workflow.id", workflow_id),
        ("gen_ai.agent.a2at.workflow.status", "completed"),
    ):
        assert log.attributes.get(key) == expected, f"log attribute {key}: {log.attributes.get(key)!r} != {expected!r}"

    def metric(name: str) -> MetricRecord:
        found = [
            record
            for record in metrics
            if record.name == name
            and record.scope == SCOPE_NAME
            and record.resource.get("service.name") == service_name
        ]
        assert found, f"missing metric {name} for {mode}"
        points = tuple(point for record in found for point in record.points)
        assert points, f"metric {name} for {mode} has no data points"
        return MetricRecord(
            name=name,
            scope=SCOPE_NAME,
            kind=found[0].kind,
            points=points,
            resource=found[0].resource,
        )

    counter = metric("gen_ai.agent.a2at.workflow.count")
    assert counter.kind == "sum" and counter.points, f"unexpected counter data: {counter}"
    counter_point = counter.points[0]
    for key, expected in (
        ("gen_ai.agent.a2at.workflow.type", "smoke"),
        ("gen_ai.agent.a2at.workflow.status", "completed"),
        ("gen_ai.agent.a2at.workflow.automated", True),
    ):
        assert counter_point["attributes"].get(key) == expected, (
            f"counter attribute {key}: {counter_point['attributes'].get(key)!r} != {expected!r}"
        )
    assert counter_point["value"] == 1, f"unexpected counter value: {counter_point['value']!r}"
    matching_exemplars = [
        exemplar
        for exemplar in counter_point["exemplars"]
        if exemplar["trace_id"] == span.trace_id and exemplar["span_id"] == span.span_id
    ]
    assert matching_exemplars, (
        f"counter exemplars {counter_point['exemplars']!r} do not reference span {span.trace_id}/{span.span_id}"
    )

    histogram = metric("gen_ai.agent.a2at.task.duration")
    assert histogram.kind == "histogram" and histogram.points, f"unexpected histogram data: {histogram}"
    histogram_point = histogram.points[0]
    assert histogram_point["attributes"].get("gen_ai.agent.a2at.task.type") == "smoke", (
        f"unexpected histogram attributes: {histogram_point['attributes']!r}"
    )
    assert histogram_point["count"] and histogram_point["count"] >= 1, f"unexpected histogram count: {histogram_point}"

    return (
        f"workflow span + log + counter + histogram exported "
        f"(trace {span.trace_id[:12]}..., exemplar linked, service.name={service_name})"
    )


def validate_a2a(
    spans: list[SpanRecord],
    metrics: list[MetricRecord],
    headers: list[dict[str, str]],
    reply_texts: list[str],
    *,
    expected_service_name: str | None = None,
) -> str:
    """Assert the real A2A round trip produced linked spans, propagation, and metrics."""

    def service_matches(record: SpanRecord | MetricRecord) -> bool:
        return expected_service_name is None or record.resource.get("service.name") == expected_service_name

    def find_spans(name: str, kind: int, scope: str) -> list[SpanRecord]:
        return [
            span
            for span in spans
            if span.name == name and span.kind == kind and span.scope == scope and service_matches(span)
        ]

    client_main = find_spans("SendStreamingMessage", 3, A2A_SCOPE_NAME)
    server_main = find_spans("SendStreamingMessage", 2, A2A_SCOPE_NAME)
    assert len(client_main) == 1, f"expected one client SendStreamingMessage span, got {len(client_main)}"
    assert len(server_main) == 1, f"expected one server SendStreamingMessage span, got {len(server_main)}"
    client, server = client_main[0], server_main[0]
    assert client.parent_span_id is None, f"client main span should be a root, got parent {client.parent_span_id}"
    assert server.trace_id == client.trace_id, f"server trace {server.trace_id} != client trace {client.trace_id}"
    assert server.parent_span_id == client.span_id, (
        f"server parent {server.parent_span_id} != client span {client.span_id}; W3C propagation failed"
    )

    reply_task_id: str | None = None
    reply_context_id: str | None = None
    for kind, main_span in ((3, client), (2, server)):
        event_spans = find_spans("SendStreamingMessage-event", kind, SCOPE_NAME)
        assert len(event_spans) == 1, f"expected one streaming-event span for kind {kind}, got {len(event_spans)}"
        event_span = event_spans[0]
        assert event_span.trace_id == client.trace_id, "streaming event span is on a different trace"
        assert event_span.parent_span_id == main_span.span_id, (
            f"streaming event span parent {event_span.parent_span_id} != main span {main_span.span_id}"
        )
        attributes = event_span.attributes
        assert attributes.get("gen_ai.agent.a2a.streaming-event") == "Message", (
            f"unexpected streaming event: {attributes!r}"
        )
        assert attributes.get("gen_ai.agent.a2a.operation.name") == "SendStreamingMessage", (
            f"unexpected operation name: {attributes!r}"
        )
        assert attributes.get("gen_ai.agent.a2a.role") == "ROLE_AGENT", f"unexpected role: {attributes!r}"
        assert attributes.get("gen_ai.agent.a2a.message_id") == "reply-1", f"unexpected message id: {attributes!r}"
        task_id = attributes.get("gen_ai.agent.a2a.task_id")
        context_id = attributes.get("gen_ai.agent.a2a.context_id")
        assert task_id and context_id, f"missing task or context id in streaming event: {attributes!r}"
        if reply_task_id is None:
            reply_task_id, reply_context_id = task_id, context_id
        else:
            assert (task_id, context_id) == (reply_task_id, reply_context_id), "client and server event ids differ"

        end_spans = find_spans("SendStreamingMessage-end", kind, SCOPE_NAME)
        assert len(end_spans) == 1, f"expected one SendStreamingMessage-end span for kind {kind}, got {len(end_spans)}"
        assert end_spans[0].parent_span_id == main_span.span_id, "end span is not a child of the main span"
        assert end_spans[0].trace_id == client.trace_id, "end span is on a different trace"

    assert reply_texts == ["echo: hello real transport"], f"unexpected A2A reply texts: {reply_texts!r}"

    traceparents = [header["traceparent"] for header in headers if "traceparent" in header]
    assert traceparents, f"no traceparent header was injected into the HTTP request; headers={headers!r}"
    matched = False
    for value in traceparents:
        match = TRACEPARENT_PATTERN.match(value)
        if (
            match
            and int(match.group(3), 16) & 0x01
            and match.group(1) == client.trace_id
            and match.group(2) == client.span_id
        ):
            matched = True
            break
    assert matched, f"traceparent {traceparents!r} does not match client span {client.trace_id}/{client.span_id}"

    def metric(name: str) -> MetricRecord:
        found = [
            record
            for record in metrics
            if record.name == name and record.scope == SCOPE_NAME and service_matches(record)
        ]
        assert found, f"missing metric {name}; available={[m.name for m in metrics]!r}"
        points = tuple(point for record in found for point in record.points)
        assert points, f"metric {name} has no data points"
        return MetricRecord(
            name=name,
            scope=SCOPE_NAME,
            kind=found[0].kind,
            points=points,
            resource=found[0].resource,
        )

    for name in ("gen_ai.client.operation.duration", "gen_ai.agent.a2a.streaming.duration"):
        record = metric(name)
        assert record.kind == "histogram" and record.points, f"unexpected {name} data: {record}"
        attributes = record.points[0]["attributes"]
        assert attributes.get("gen_ai.agent.a2a.operation.name") == "SendStreamingMessage", (
            f"unexpected {name} attributes: {attributes!r}"
        )
        assert attributes.get("gen_ai.system") == "a2a", f"unexpected {name} attributes: {attributes!r}"
        assert (record.points[0]["count"] or 0) >= 1, f"unexpected {name} count: {record.points[0]!r}"

    return (
        f"real HTTP streaming call, client/server spans linked on trace {client.trace_id[:12]}..., "
        f"traceparent propagated, {len(spans)} spans and {len(metrics)} metric series observed"
    )


def wait_until(check: Any, *, timeout: float, description: str) -> Any:
    deadline = time.monotonic() + timeout
    last_error: BaseException | None = None
    while time.monotonic() < deadline:
        try:
            return check()
        except (FileNotFoundError, json.JSONDecodeError, AssertionError, KeyError, IndexError) as error:
            last_error = error
            time.sleep(0.2)
    raise SmokeError(f"{description} not satisfied within {timeout:.1f}s: {last_error}")
