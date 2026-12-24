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

"""Offline tests for the support logic behind scripts/integration_smoke.py."""

from __future__ import annotations

import http.server
import importlib.util
import json
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml
from opentelemetry.trace import SpanKind

_SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
_SUPPORT_PATH = _SCRIPTS_DIR / "integration_smoke_support.py"
_SPEC = importlib.util.spec_from_file_location("openan_integration_smoke_support", _SUPPORT_PATH)
assert _SPEC is not None and _SPEC.loader is not None
support = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = support
_SPEC.loader.exec_module(support)

TRACE_ID = "a" * 32
SPAN_ID = "b" * 16
SERVICE = "openan-py-smoke-plain-http"


def _resource(service: str) -> dict[str, Any]:
    return {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]}


def _workflow_span(mode: str = "plain-http") -> dict[str, Any]:
    return {
        "traceId": TRACE_ID,
        "spanId": SPAN_ID,
        "name": "workflow",
        "kind": 1,
        "attributes": [
            {"key": "gen_ai.agent.a2at.workflow.id", "value": {"stringValue": f"wf-{mode}"}},
            {"key": "gen_ai.agent.a2at.workflow.type", "value": {"stringValue": "smoke"}},
            {"key": "gen_ai.agent.a2at.workflow.status", "value": {"stringValue": "completed"}},
            {"key": "gen_ai.agent.a2at.workflow.automated", "value": {"boolValue": True}},
        ],
    }


def _log_record(mode: str = "plain-http") -> dict[str, Any]:
    return {
        "eventName": "workflow",
        "severityText": "INFO",
        "traceId": TRACE_ID,
        "spanId": SPAN_ID,
        "body": {"stringValue": f"smoke log {mode}"},
        "attributes": [
            {"key": "gen_ai.agent.a2at.workflow.id", "value": {"stringValue": f"wf-{mode}"}},
            {"key": "gen_ai.agent.a2at.workflow.status", "value": {"stringValue": "completed"}},
        ],
    }


def _metric_batch() -> dict[str, Any]:
    counter = {
        "name": "gen_ai.agent.a2at.workflow.count",
        "sum": {
            "dataPoints": [
                {
                    "attributes": [
                        {"key": "gen_ai.agent.a2at.workflow.type", "value": {"stringValue": "smoke"}},
                        {"key": "gen_ai.agent.a2at.workflow.status", "value": {"stringValue": "completed"}},
                        {"key": "gen_ai.agent.a2at.workflow.automated", "value": {"boolValue": True}},
                    ],
                    "asInt": "1",
                    "exemplars": [{"traceId": TRACE_ID, "spanId": SPAN_ID}],
                }
            ]
        },
    }
    histogram = {
        "name": "gen_ai.agent.a2at.task.duration",
        "histogram": {
            "dataPoints": [
                {
                    "attributes": [{"key": "gen_ai.agent.a2at.task.type", "value": {"stringValue": "smoke"}}],
                    "count": "1",
                    "sum": 0.25,
                }
            ]
        },
    }
    return {
        "resourceMetrics": [
            {
                "resource": _resource(SERVICE),
                "scopeMetrics": [{"scope": {"name": support.SCOPE_NAME}, "metrics": [counter, histogram]}],
            }
        ]
    }


def _write_collector_outputs(directory: Path, mode: str = "plain-http") -> None:
    directory.mkdir(parents=True, exist_ok=True)
    traces = {
        "resourceSpans": [
            {
                "resource": _resource(SERVICE),
                "scopeSpans": [{"scope": {"name": support.SCOPE_NAME}, "spans": [_workflow_span(mode)]}],
            }
        ]
    }
    logs = {
        "resourceLogs": [
            {
                "resource": _resource(SERVICE),
                "scopeLogs": [{"scope": {"name": support.SCOPE_NAME}, "logRecords": [_log_record(mode)]}],
            }
        ]
    }
    (directory / "traces.json").write_text(json.dumps(traces), encoding="utf-8")
    (directory / "logs.json").write_text(json.dumps(logs), encoding="utf-8")
    # The periodic metric reader can export the same cumulative series in several batches.
    (directory / "metrics.json").write_text(
        json.dumps(_metric_batch()) + "\n" + json.dumps(_metric_batch()),
        encoding="utf-8",
    )


def _a2a_records(service: str | None = None) -> tuple[list[Any], list[Any], list[dict[str, str]], list[str]]:
    resource = {"service.name": service} if service else {}
    trace_id = "1" * 32
    client_span = "2" * 16
    server_span = "3" * 16
    spans = [
        support.SpanRecord(
            trace_id, client_span, None, "SendStreamingMessage", 3, support.A2A_SCOPE_NAME, resource, {}
        ),
        support.SpanRecord(
            trace_id, server_span, client_span, "SendStreamingMessage", 2, support.A2A_SCOPE_NAME, resource, {}
        ),
    ]
    for index, (kind, main_span) in enumerate(((3, client_span), (2, server_span))):
        event_attributes = {
            "gen_ai.agent.a2a.streaming-event": "Message",
            "gen_ai.agent.a2a.operation.name": "SendStreamingMessage",
            "gen_ai.agent.a2a.role": "ROLE_AGENT",
            "gen_ai.agent.a2a.message_id": "reply-1",
            "gen_ai.agent.a2a.task_id": "task-1",
            "gen_ai.agent.a2a.context_id": "ctx-1",
        }
        spans.append(
            support.SpanRecord(
                trace_id,
                f"{index + 4:016x}",
                main_span,
                "SendStreamingMessage-event",
                kind,
                support.SCOPE_NAME,
                resource,
                event_attributes,
            )
        )
        spans.append(
            support.SpanRecord(
                trace_id,
                f"{index + 6:016x}",
                main_span,
                "SendStreamingMessage-end",
                kind,
                support.SCOPE_NAME,
                resource,
                {},
            )
        )
    metrics = [
        support.MetricRecord(
            name,
            support.SCOPE_NAME,
            "histogram",
            (
                {
                    "attributes": {
                        "gen_ai.agent.a2a.operation.name": "SendStreamingMessage",
                        "gen_ai.system": "a2a",
                    },
                    "count": 1,
                },
            ),
            resource,
        )
        for name in ("gen_ai.client.operation.duration", "gen_ai.agent.a2a.streaming.duration")
    ]
    headers = [{"traceparent": f"00-{trace_id}-{client_span}-03", "content-type": "application/json"}]
    return spans, metrics, headers, ["echo: hello real transport"]


class CollectorConfigTests(unittest.TestCase):
    def test_build_collector_config(self) -> None:
        for security, expect_client_ca in (("plain", False), ("tls", False), ("mtls", True)):
            with self.subTest(security=security):
                config = yaml.safe_load(support.build_collector_config(security))
                protocols = config["receivers"]["otlp"]["protocols"]
                self.assertEqual(protocols["grpc"]["endpoint"], "0.0.0.0:4317")
                self.assertEqual(protocols["http"]["endpoint"], "0.0.0.0:4318")
                for protocol in ("grpc", "http"):
                    if security == "plain":
                        self.assertNotIn("tls", protocols[protocol])
                    else:
                        tls = protocols[protocol]["tls"]
                        self.assertEqual(tls["cert_file"], "/certs/server-cert.pem")
                        self.assertEqual(tls["key_file"], "/certs/server-key.pem")
                        self.assertEqual("client_ca_file" in tls, expect_client_ca)
                        if expect_client_ca:
                            self.assertEqual(tls["client_ca_file"], "/certs/ca-cert.pem")
                pipelines = config["service"]["pipelines"]
                for signal in ("traces", "metrics", "logs"):
                    self.assertEqual(pipelines[signal]["receivers"], ["otlp"])
                    exporter = pipelines[signal]["exporters"][0]
                    self.assertEqual(config["exporters"][exporter]["path"], f"/out/{signal}.json")
                    self.assertEqual(config["exporters"][exporter]["flush_interval"], "100ms")

    def test_build_collector_config_rejects_unknown_security(self) -> None:
        with self.assertRaisesRegex(ValueError, "unknown security profile"):
            support.build_collector_config("bogus")

    def test_modes_cover_both_protocols_and_all_security_profiles(self) -> None:
        self.assertEqual(
            set(support.MODES),
            {"plain-http", "plain-grpc", "tls-http", "tls-grpc", "mtls-http", "mtls-grpc"},
        )
        self.assertEqual({protocol for protocol, _ in support.MODES.values()}, {"http/protobuf", "grpc"})
        self.assertEqual({security for _, security in support.MODES.values()}, {"plain", "tls", "mtls"})

    def test_all_modes_adds_authenticated_http_mode(self) -> None:
        self.assertEqual(support.AUTH_MODE, "auth-http")
        self.assertNotIn(support.AUTH_MODE, support.MODES)
        self.assertEqual(set(support.ALL_MODES), set(support.MODES) | {support.AUTH_MODE})


class OtlpParsingTests(unittest.TestCase):
    def test_attr_map_converts_otlp_value_types(self) -> None:
        attributes = [
            {"key": "text", "value": {"stringValue": "hello"}},
            {"key": "flag", "value": {"boolValue": True}},
            {"key": "count", "value": {"intValue": "42"}},
            {"key": "ratio", "value": {"doubleValue": 0.5}},
        ]
        self.assertEqual(
            support.attr_map(attributes),
            {"text": "hello", "flag": True, "count": 42, "ratio": 0.5},
        )

    def test_read_otlp_json_handles_concatenated_and_newline_delimited_objects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "metrics.json"
            path.write_text('{"a": 1}\n{"b": 2}{"c": 3}\n', encoding="utf-8")
            self.assertEqual(support.read_otlp_json(path), [{"a": 1}, {"b": 2}, {"c": 3}])

    def test_spans_logs_metrics_from_otlp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _write_collector_outputs(directory)
            spans = support.spans_from_otlp(support.read_otlp_json(directory / "traces.json"))
            logs = support.logs_from_otlp(support.read_otlp_json(directory / "logs.json"))
            metrics = support.metrics_from_otlp(support.read_otlp_json(directory / "metrics.json"))
        self.assertEqual(len(spans), 1)
        span = spans[0]
        self.assertEqual(
            (span.trace_id, span.span_id, span.kind, span.scope), (TRACE_ID, SPAN_ID, 1, support.SCOPE_NAME)
        )
        self.assertEqual(span.resource, {"service.name": SERVICE})
        self.assertIs(span.attributes["gen_ai.agent.a2at.workflow.automated"], True)
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].body, "smoke log plain-http")
        self.assertEqual(logs[0].event_name, "workflow")
        self.assertEqual(logs[0].severity_text, "INFO")
        self.assertEqual((logs[0].trace_id, logs[0].span_id), (TRACE_ID, SPAN_ID))
        self.assertEqual(len(metrics), 4)
        counter = next(metric for metric in metrics if metric.name == "gen_ai.agent.a2at.workflow.count")
        self.assertEqual(counter.kind, "sum")
        self.assertEqual(counter.points[0]["value"], 1)
        self.assertEqual(counter.points[0]["exemplars"], [{"trace_id": TRACE_ID, "span_id": SPAN_ID}])
        histogram = next(metric for metric in metrics if metric.name == "gen_ai.agent.a2at.task.duration")
        self.assertEqual(histogram.kind, "histogram")
        self.assertEqual(histogram.points[0]["count"], 1)
        self.assertEqual(histogram.points[0]["sum"], 0.25)


class CollectorValidationTests(unittest.TestCase):
    def test_accepts_cumulative_metric_batches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _write_collector_outputs(directory)
            summary = support.validate_collector_outputs(directory, "plain-http", SERVICE)
        self.assertIn("workflow span + log + counter + histogram exported", summary)
        self.assertIn("service.name=" + SERVICE, summary)

    def test_rejects_missing_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _write_collector_outputs(directory)
            (directory / "logs.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(AssertionError, "expected one smoke log"):
                support.validate_collector_outputs(directory, "plain-http", SERVICE)

    def test_rejects_unlinked_exemplar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _write_collector_outputs(directory)
            metrics = _metric_batch()
            metrics["resourceMetrics"][0]["scopeMetrics"][0]["metrics"][0]["sum"]["dataPoints"][0]["exemplars"] = [
                {"traceId": "c" * 32, "spanId": SPAN_ID}
            ]
            (directory / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
            with self.assertRaisesRegex(AssertionError, "do not reference span"):
                support.validate_collector_outputs(directory, "plain-http", SERVICE)

    def test_rejects_wrong_service_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _write_collector_outputs(directory)
            with self.assertRaisesRegex(AssertionError, "expected one workflow span"):
                support.validate_collector_outputs(directory, "plain-http", "another-service")


class A2AValidationTests(unittest.TestCase):
    def test_accepts_linked_spans_and_sampled_traceparent(self) -> None:
        spans, metrics, headers, replies = _a2a_records(service="svc")
        summary = support.validate_a2a(spans, metrics, headers, replies, expected_service_name="svc")
        self.assertIn("client/server spans linked", summary)
        self.assertIn("traceparent propagated", summary)

    def test_rejects_broken_propagation(self) -> None:
        spans, metrics, headers, replies = _a2a_records()
        broken = [
            support.SpanRecord(
                span.trace_id,
                span.span_id,
                "f" * 16 if span.name == "SendStreamingMessage" and span.kind == 2 else span.parent_span_id,
                span.name,
                span.kind,
                span.scope,
                span.resource,
                span.attributes,
            )
            for span in spans
        ]
        with self.assertRaisesRegex(AssertionError, "W3C propagation failed"):
            support.validate_a2a(broken, metrics, headers, replies)

    def test_rejects_missing_traceparent(self) -> None:
        spans, metrics, _headers, replies = _a2a_records()
        with self.assertRaisesRegex(AssertionError, "no traceparent header"):
            support.validate_a2a(spans, metrics, [], replies)

    def test_rejects_wrong_metric_attributes(self) -> None:
        spans, metrics, headers, replies = _a2a_records()
        broken = [
            support.MetricRecord(
                metric.name, metric.scope, metric.kind, ({"attributes": {}, "count": 1},), metric.resource
            )
            for metric in metrics
        ]
        with self.assertRaisesRegex(AssertionError, "unexpected .* attributes"):
            support.validate_a2a(spans, broken, headers, replies)


class InMemoryConversionTests(unittest.TestCase):
    def test_spans_from_readable_maps_kind_and_hex_ids(self) -> None:
        readable = SimpleNamespace(
            context=SimpleNamespace(trace_id=0x1, span_id=0x2),
            parent=SimpleNamespace(span_id=0x3),
            name="SendStreamingMessage",
            kind=SpanKind.CLIENT,
            instrumentation_scope=SimpleNamespace(name=support.A2A_SCOPE_NAME),
            attributes={"gen_ai.system": "a2a"},
        )
        spans = support.spans_from_readable([readable])
        self.assertEqual(spans[0].trace_id, "0" * 31 + "1")
        self.assertEqual(spans[0].span_id, "0" * 15 + "2")
        self.assertEqual(spans[0].parent_span_id, "0" * 15 + "3")
        self.assertEqual(spans[0].kind, 3)
        self.assertEqual(spans[0].scope, support.A2A_SCOPE_NAME)

    def test_metrics_from_inmemory_reads_histogram_points(self) -> None:
        class Histogram:  # matches the SDK class name used for kind detection
            pass

        point = SimpleNamespace(
            attributes={"gen_ai.agent.a2a.operation.name": "SendStreamingMessage"},
            count=1,
            sum=0.5,
            exemplars=[SimpleNamespace(trace_id=0xAB, span_id=0xCD)],
        )
        data = SimpleNamespace(
            resource_metrics=[
                SimpleNamespace(
                    scope_metrics=[
                        SimpleNamespace(
                            scope=SimpleNamespace(name=support.SCOPE_NAME),
                            metrics=[
                                SimpleNamespace(
                                    name="gen_ai.client.operation.duration",
                                    data=Histogram(),
                                )
                            ],
                        )
                    ]
                )
            ]
        )
        data.resource_metrics[0].scope_metrics[0].metrics[0].data.data_points = [point]
        metrics = support.metrics_from_inmemory(data)
        self.assertEqual(metrics[0].name, "gen_ai.client.operation.duration")
        self.assertEqual(metrics[0].kind, "histogram")
        self.assertEqual(metrics[0].points[0]["count"], 1)
        self.assertEqual(
            metrics[0].points[0]["exemplars"],
            [{"trace_id": "0" * 30 + "ab", "span_id": "0" * 14 + "cd"}],
        )


class EnvironmentTests(unittest.TestCase):
    def test_find_openssl_prefers_explicit_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "openssl"
            fake.write_text("", encoding="utf-8")
            self.assertEqual(support.find_openssl(str(fake)), str(fake))

    def test_find_openssl_rejects_missing_explicit_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(support.SmokeError, "OpenSSL was not found"):
                support.find_openssl(str(Path(tmp) / "missing-openssl"))

    def test_generate_certificates_creates_usable_tls_material(self) -> None:
        try:
            openssl = support.find_openssl()
        except support.SmokeError:
            self.skipTest("OpenSSL is not available in this environment")
        with tempfile.TemporaryDirectory() as tmp:
            certs = support.generate_certificates(openssl, Path(tmp) / "certs")
            for path in (certs.ca_cert, certs.server_cert, certs.server_key, certs.client_cert, certs.client_key):
                self.assertTrue(path.is_file(), path)
            server_text = certs.server_cert.read_text(encoding="ascii")
            self.assertIn("BEGIN CERTIFICATE", server_text)
            self.assertNotEqual(certs.client_cert.read_text(encoding="ascii"), server_text)
            result = subprocess.run(
                [openssl, "x509", "-in", str(certs.server_cert), "-noout", "-text"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("DNS:localhost", result.stdout)
            self.assertIn("IP Address:127.0.0.1", result.stdout)
            self.assertIn("TLS Web Server Authentication", result.stdout)
            client = subprocess.run(
                [openssl, "x509", "-in", str(certs.client_cert), "-noout", "-text"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(client.returncode, 0, client.stderr)
            self.assertIn("TLS Web Client Authentication", client.stdout)


class _UpstreamHandler(http.server.BaseHTTPRequestHandler):
    """Minimal upstream for the authentication-gateway test."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or "0")
        body = self.rfile.read(length) if length else b""
        self.server.requests.append(  # type: ignore[attr-defined]
            {
                "path": self.path,
                "body": body,
                "headers": {key.lower(): value for key, value in self.headers.items()},
            }
        )
        payload = b'{"ok":true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def _post(url: str, *, headers: dict[str, str], body: bytes, cafile: Path) -> tuple[int, bytes]:
    context = ssl.create_default_context(cafile=str(cafile))
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, context=context, timeout=10) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as error:
        try:
            return int(error.code), error.read()
        finally:
            error.close()


class AuthGatewayTests(unittest.TestCase):
    def test_bearer_token_matches(self) -> None:
        self.assertTrue(support.bearer_token_matches("Bearer secret", "secret"))
        self.assertTrue(support.bearer_token_matches("bearer secret", "secret"))
        self.assertFalse(support.bearer_token_matches("Bearer other", "secret"))
        self.assertFalse(support.bearer_token_matches("Basic secret", "secret"))
        self.assertFalse(support.bearer_token_matches("Bearer ", "secret"))
        self.assertFalse(support.bearer_token_matches(None, "secret"))
        self.assertFalse(support.bearer_token_matches("Bearer secret", ""))

    def test_gateway_enforces_bearer_and_custom_header(self) -> None:
        try:
            openssl = support.find_openssl()
        except support.SmokeError:
            self.skipTest("OpenSSL is not available in this environment")
        with tempfile.TemporaryDirectory() as tmp:
            certs = support.generate_certificates(openssl, Path(tmp) / "certs")
            upstream = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _UpstreamHandler)
            upstream.requests = []  # type: ignore[attr-defined]
            upstream_thread = threading.Thread(
                target=upstream.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
            )
            upstream_thread.start()
            gateway = support.BearerAuthGateway(
                token="secret-token",
                api_key="secret-key",
                upstream_port=int(upstream.server_address[1]),
                certs=certs,
            )
            try:
                port = gateway.start()
                url = f"https://127.0.0.1:{port}/v1/traces"
                body = b'{"resourceSpans":[]}'
                status, payload = _post(
                    url,
                    headers={
                        "Authorization": "Bearer secret-token",
                        "x-openan-api-key": "secret-key",
                        "Content-Type": "application/json",
                    },
                    body=body,
                    cafile=certs.ca_cert,
                )
                self.assertEqual(status, 200)
                self.assertEqual(payload, b'{"ok":true}')
                self.assertEqual(len(upstream.requests), 1)  # type: ignore[attr-defined]
                forwarded = upstream.requests[0]  # type: ignore[attr-defined]
                self.assertEqual(forwarded["path"], "/v1/traces")
                self.assertEqual(forwarded["body"], body)
                self.assertNotIn("authorization", forwarded["headers"])
                self.assertNotIn("x-openan-api-key", forwarded["headers"])
                for headers, expected in (
                    ({"Authorization": "Bearer wrong-token", "x-openan-api-key": "secret-key"}, 401),
                    ({"Authorization": "Bearer secret-token", "x-openan-api-key": "wrong-key"}, 403),
                    ({"Authorization": "Bearer secret-token"}, 403),
                ):
                    status, _ = _post(
                        url,
                        headers={**headers, "Content-Type": "application/json"},
                        body=body,
                        cafile=certs.ca_cert,
                    )
                    self.assertEqual(status, expected)
                self.assertEqual(len(upstream.requests), 1)  # type: ignore[attr-defined]
                self.assertEqual([entry["status"] for entry in gateway.requests], [200, 401, 403, 403])
            finally:
                gateway.stop()
                upstream.shutdown()
                upstream.server_close()
                upstream_thread.join(timeout=5)


class HangingServerTests(unittest.TestCase):
    def test_accepts_connections_without_responding(self) -> None:
        hanging = support.HangingTcpServer()
        hanging.start()
        try:
            with socket.create_connection(("127.0.0.1", hanging.port), timeout=5):
                pass
            deadline = time.monotonic() + 3
            while hanging.accepted < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertGreaterEqual(hanging.accepted, 1)
            self.assertTrue(hanging.is_alive)
        finally:
            hanging.close()
        self.assertFalse(hanging.is_alive)


class NegativeCheckHelperTests(unittest.TestCase):
    def test_assert_no_collector_output_detects_unexpected_service(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _write_collector_outputs(directory)
            support.assert_no_collector_output(directory, "some-other-service")
            with self.assertRaisesRegex(AssertionError, "unexpectedly received"):
                support.assert_no_collector_output(directory, SERVICE)

    def test_generate_certificates_honours_custom_san(self) -> None:
        try:
            openssl = support.find_openssl()
        except support.SmokeError:
            self.skipTest("OpenSSL is not available in this environment")
        with tempfile.TemporaryDirectory() as tmp:
            certs = support.generate_certificates(openssl, Path(tmp) / "certs", server_san="DNS:localhost")
            result = subprocess.run(
                [openssl, "x509", "-in", str(certs.server_cert), "-noout", "-text"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("DNS:localhost", result.stdout)
            self.assertNotIn("IP Address:127.0.0.1", result.stdout)


if __name__ == "__main__":
    unittest.main()
