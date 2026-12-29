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

"""Exporter configuration wiring tests.

These tests replace the OTLP exporter classes with mocks and exercise the
SDK's real exporter-building path. They verify which exporter family is
constructed and which endpoint, headers, timeout, and TLS arguments reach it;
they do not open network connections. `test_otlp_http.py` covers the real
in-process OTLP/HTTP request path instead.
"""

import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_certificates import CERTIFICATE_PEM, PRIVATE_KEY_PEM

from openan_observability_sdk.config import SdkConfig
from openan_observability_sdk.sdk import (
    _DEFAULT_BATCH_TIMEOUT_MILLIS,
    _NO_EXPORT_DEADLINE_SECONDS,
    _build_exporters,
)

_HTTP = "opentelemetry.exporter.otlp.proto.http"
_GRPC = "opentelemetry.exporter.otlp.proto.grpc"


@contextmanager
def _patched_exporters():
    with (
        patch(f"{_HTTP}.trace_exporter.OTLPSpanExporter") as http_span,
        patch(f"{_HTTP}.metric_exporter.OTLPMetricExporter") as http_metric,
        patch(f"{_HTTP}.log_exporter.OTLPLogExporter") as http_log,
        patch(f"{_GRPC}.trace_exporter.OTLPSpanExporter") as grpc_span,
        patch(f"{_GRPC}.metric_exporter.OTLPMetricExporter") as grpc_metric,
        patch(f"{_GRPC}.log_exporter.OTLPLogExporter") as grpc_log,
        patch("grpc.ssl_channel_credentials") as ssl_credentials,
    ):
        yield SimpleNamespace(
            http_span=http_span,
            http_metric=http_metric,
            http_log=http_log,
            grpc_span=grpc_span,
            grpc_metric=grpc_metric,
            grpc_log=grpc_log,
            ssl_credentials=ssl_credentials,
        )


class ExporterWiringTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tempdir = tempfile.TemporaryDirectory()
        root = Path(cls._tempdir.name)
        cls.pem_path = root / "cert.pem"
        cls.pem_path.write_bytes(CERTIFICATE_PEM.encode("ascii"))
        cls.key_path = root / "key.pem"
        cls.key_path.write_bytes(PRIVATE_KEY_PEM.encode("ascii"))
        cls.pem_bytes = CERTIFICATE_PEM.encode("ascii")
        cls.key_bytes = PRIVATE_KEY_PEM.encode("ascii")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tempdir.cleanup()

    def _resolved(self, **overrides):
        values = {"service_name": "exporter-wiring-test", "metric_interval": 3600.0}
        values.update(overrides)
        return SdkConfig(**values).resolve({})

    def test_http_protobuf_wires_http_exporters_with_suffixes_headers_and_tls(
        self,
    ) -> None:
        config = self._resolved(
            protocol="http/protobuf",
            endpoint="https://collector.example:4318",
            headers={"Authorization": "Bearer test-token", "X-Tenant": "demo"},
            export_timeout=4.5,
            trusted_certificate=self.pem_path,
            client_certificate=self.pem_path,
            client_private_key=self.key_path,
        )
        with _patched_exporters() as mocks:
            exporters = _build_exporters(config)

        self.assertEqual(
            (mocks.http_span.return_value, mocks.http_metric.return_value, mocks.http_log.return_value),
            exporters,
        )
        expected_common = {
            "certificate_file": str(self.pem_path),
            "client_certificate_file": str(self.pem_path),
            "client_key_file": str(self.key_path),
            "headers": {"authorization": "Bearer test-token", "x-tenant": "demo"},
            "timeout": 4.5,
        }
        for mock, suffix in (
            (mocks.http_span, "/v1/traces"),
            (mocks.http_metric, "/v1/metrics"),
            (mocks.http_log, "/v1/logs"),
        ):
            mock.assert_called_once_with(
                endpoint=f"https://collector.example:4318{suffix}", **expected_common
            )

        mocks.grpc_span.assert_not_called()
        mocks.grpc_metric.assert_not_called()
        mocks.grpc_log.assert_not_called()
        mocks.ssl_credentials.assert_not_called()

    def test_grpc_wires_grpc_exporters_without_suffix_and_builds_tls_credentials(
        self,
    ) -> None:
        config = self._resolved(
            protocol="GRPC",
            endpoint="https://collector.example:4317",
            headers={"Authorization": "Bearer test-token", "X-Tenant": "demo"},
            export_timeout=7.0,
            trusted_certificate=self.pem_path,
            client_certificate=self.pem_path,
            client_private_key=self.key_path,
        )
        with _patched_exporters() as mocks:
            credentials = object()
            mocks.ssl_credentials.return_value = credentials
            exporters = _build_exporters(config)

        self.assertEqual(
            (mocks.grpc_span.return_value, mocks.grpc_metric.return_value, mocks.grpc_log.return_value),
            exporters,
        )
        mocks.ssl_credentials.assert_called_once_with(
            root_certificates=self.pem_bytes,
            private_key=self.key_bytes,
            certificate_chain=self.pem_bytes,
        )
        expected_common = {
            "endpoint": "https://collector.example:4317",
            "headers": {"authorization": "Bearer test-token", "x-tenant": "demo"},
            "timeout": 7.0,
            "credentials": credentials,
        }
        for mock in (mocks.grpc_span, mocks.grpc_metric, mocks.grpc_log):
            mock.assert_called_once_with(**expected_common)

        mocks.http_span.assert_not_called()
        mocks.http_metric.assert_not_called()
        mocks.http_log.assert_not_called()

    def test_grpc_without_tls_material_passes_no_credentials(self) -> None:
        config = self._resolved(
            protocol="grpc",
            endpoint="http://collector.example:4317",
            export_timeout=2.0,
        )
        with _patched_exporters() as mocks:
            _build_exporters(config)

        mocks.ssl_credentials.assert_not_called()
        for mock in (mocks.grpc_span, mocks.grpc_metric, mocks.grpc_log):
            mock.assert_called_once_with(
                endpoint="http://collector.example:4317",
                headers={},
                timeout=2.0,
                credentials=None,
            )

    def test_grpc_with_trusted_ca_only_passes_root_certificate(self) -> None:
        config = self._resolved(
            protocol="grpc",
            endpoint="https://collector.example:4317",
            trusted_certificate=self.pem_path,
        )
        with _patched_exporters() as mocks:
            credentials = object()
            mocks.ssl_credentials.return_value = credentials
            _build_exporters(config)

        mocks.ssl_credentials.assert_called_once_with(
            root_certificates=self.pem_bytes,
            private_key=None,
            certificate_chain=None,
        )
        for mock in (mocks.grpc_span, mocks.grpc_metric, mocks.grpc_log):
            self.assertIs(credentials, mock.call_args.kwargs["credentials"])

    def test_zero_export_timeout_caps_batches_and_keeps_metric_one_year_deadline(self) -> None:
        config = self._resolved(
            protocol="http/protobuf",
            endpoint="http://collector.example:4318",
            export_timeout=0,
        )
        self.assertEqual(0.0, config.export_timeout)
        self.assertEqual(365 * 24 * 60 * 60.0, _NO_EXPORT_DEADLINE_SECONDS)
        with _patched_exporters() as mocks:
            _build_exporters(config)

        for mock in (mocks.http_span, mocks.http_log):
            self.assertEqual(
                _DEFAULT_BATCH_TIMEOUT_MILLIS / 1000.0,
                mock.call_args.kwargs["timeout"],
            )
        self.assertEqual(
            _NO_EXPORT_DEADLINE_SECONDS,
            mocks.http_metric.call_args.kwargs["timeout"],
        )

    def test_partial_build_failure_shuts_down_already_created_exporters(self) -> None:
        config = self._resolved(
            protocol="http/protobuf",
            endpoint="http://collector.example:4318",
        )
        with _patched_exporters() as mocks:
            mocks.http_log.side_effect = RuntimeError("synthetic log exporter failure")
            with self.assertRaisesRegex(RuntimeError, "synthetic log exporter failure"):
                _build_exporters(config)

        mocks.http_span.return_value.shutdown.assert_called_once_with()
        mocks.http_metric.return_value.shutdown.assert_called_once_with()
        mocks.http_log.return_value.shutdown.assert_not_called()

    def test_invalid_protocol_is_rejected_before_building_exporters(self) -> None:
        for protocol in ("http", "http/json", "grpc/protobuf"):
            with self.subTest(protocol=protocol):
                with self.assertRaisesRegex(
                    ValueError,
                    'Invalid OTLP protocol \\(option "protocol"\\): expected "grpc" or "http/protobuf"',
                ):
                    self._resolved(protocol=protocol, endpoint="http://collector:4318")


if __name__ == "__main__":
    unittest.main()
