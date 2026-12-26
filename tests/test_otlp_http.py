# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0
#
#    Licensed under the Apache License, Version 2.0 (the License); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an AS IS BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

from __future__ import annotations

import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from opentelemetry._logs import SeverityNumber

from openan_observability_sdk import BatchConfig, ObservabilitySdk, SdkConfig


class _CollectingHandler(BaseHTTPRequestHandler):
    requests: list[tuple[str, str, dict[str, str], int]] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        headers = {key.lower(): value for key, value in self.headers.items()}
        type(self).requests.append((self.command, self.path, headers, len(body)))
        self.send_response(200)
        self.send_header("Content-Type", "application/x-protobuf")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


class OtlpHttpRequestTest(unittest.TestCase):
    def setUp(self) -> None:
        _CollectingHandler.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _CollectingHandler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        host, port = self.server.server_address[:2]
        self.endpoint = f"http://{host}:{port}"

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def test_http_protobuf_exports_to_signal_paths_with_headers(self) -> None:
        sdk = ObservabilitySdk.start(
            SdkConfig(
                protocol="http/protobuf",
                endpoint=self.endpoint,
                service_name="http-test",
                headers={"X-Test-Header": "custom-value"},
                metric_interval=3600.0,
            )
        )
        try:
            tracer = sdk.get_tracer_provider().get_tracer("http-test")
            logger = sdk.get_logger_provider().get_logger("http-test")
            meter = sdk.get_meter_provider().get_meter("http-test")
            with tracer.start_as_current_span("raw-span"):
                logger.emit(
                    body="recorded",
                    severity_number=SeverityNumber.INFO,
                    severity_text="INFO",
                )
                meter.create_counter("raw.counter").add(1)
            self.assertTrue(sdk.flush(10))
        finally:
            sdk.close()
        requests = _CollectingHandler.requests
        self.assertEqual(
            {"/v1/traces", "/v1/metrics", "/v1/logs"},
            {path for _, path, _, _ in requests},
        )
        self.assertGreaterEqual(len(requests), 3)
        for method, path, headers, length in requests:
            with self.subTest(path=path):
                self.assertEqual("POST", method)
                self.assertEqual("custom-value", headers.get("x-test-header"))
                self.assertEqual("application/x-protobuf", headers.get("content-type"))
                self.assertGreater(length, 0)


class _StalledHandler(BaseHTTPRequestHandler):
    release = threading.Event()
    entered = threading.Event()
    paths: list[str] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        type(self).paths.append(self.path)
        type(self).entered.set()
        type(self).release.wait(5)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-protobuf")
            self.send_header("Content-Length", "0")
            self.end_headers()
        except OSError:
            pass

    def log_message(self, format: str, *args: object) -> None:
        return


class OtlpHttpTimeoutTest(unittest.TestCase):
    def setUp(self) -> None:
        _StalledHandler.release = threading.Event()
        _StalledHandler.entered = threading.Event()
        _StalledHandler.paths = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _StalledHandler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        host, port = self.server.server_address[:2]
        self.endpoint = f"http://{host}:{port}"

    def _stop_server(self) -> None:
        _StalledHandler.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def test_batch_timeout_limits_real_http_exports_and_recovers(self) -> None:
        sdk = ObservabilitySdk.start(
            SdkConfig(
                protocol="http/protobuf",
                endpoint=self.endpoint,
                service_name="timeout-test",
                export_timeout=5.0,
                metric_interval=3600.0,
                span_batch=BatchConfig(schedule_delay=0.01, export_timeout=0.05),
                log_batch=BatchConfig(schedule_delay=0.01, export_timeout=0.05),
            )
        )
        try:
            tracer = sdk.get_tracer_provider().get_tracer("timeout-test")
            logger = sdk.get_logger_provider().get_logger("timeout-test")
            tracer.start_span("slow-span").end()
            logger.emit(
                body="slow-log",
                severity_number=SeverityNumber.INFO,
                severity_text="INFO",
            )
            started = time.monotonic()
            self.assertFalse(sdk.flush(2.0))
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertTrue(_StalledHandler.entered.wait(1.0))
            deadline = time.monotonic() + 1.0
            while len(_StalledHandler.paths) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual({"/v1/traces", "/v1/logs"}, set(_StalledHandler.paths))
            failures = sdk.export_failure_counts()
            self.assertGreaterEqual(failures["trace"], 1)
            self.assertGreaterEqual(failures["log"], 1)

            _StalledHandler.release.set()
            tracer.start_span("recovered-span").end()
            logger.emit(
                body="recovered-log",
                severity_number=SeverityNumber.INFO,
                severity_text="INFO",
            )
            self.assertTrue(sdk.flush(2.0))
            self.assertEqual(failures, sdk.export_failure_counts())
        finally:
            sdk.close()


if __name__ == "__main__":
    unittest.main()
