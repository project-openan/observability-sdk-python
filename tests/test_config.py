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

import unittest

from openan_observability_sdk import BatchConfig, SdkConfig

SUMMARY_KEYS = {
    "endpointOrigin", "protocol", "serviceName", "metricInterval", "exportTimeout",
    "histogramAggregation", "histogramAggregationSource", "captureA2aPayloads",
    "redactSensitiveData", "endpointSource", "protocolSource", "serviceNameSource",
    "metricIntervalSource", "exportTimeoutSource", "headersSource",
}


class ConfigResolutionTest(unittest.TestCase):
    def test_defaults_and_diagnostic_summary(self):
        resolved = SdkConfig().resolve({})
        self.assertEqual("http://localhost:4317", resolved.endpoint)
        self.assertEqual("grpc", resolved.protocol)
        self.assertEqual("unknown_service", resolved.service_name)
        self.assertEqual(60.0, resolved.metric_interval)
        self.assertEqual(10.0, resolved.export_timeout)
        self.assertEqual({}, dict(resolved.headers))
        self.assertTrue(resolved.enabled)
        self.assertEqual("explicit_bucket_histogram", resolved.histogram_aggregation)
        self.assertTrue(resolved.capture_a2a_payloads)
        self.assertFalse(resolved.redact_sensitive_data)
        self.assertEqual(5.0, resolved.span_batch.schedule_delay)
        self.assertEqual(1.0, resolved.log_batch.schedule_delay)
        for key in ("endpoint", "protocol", "serviceName", "metricInterval",
                    "histogramAggregation", "exportTimeout", "headers"):
            self.assertEqual("default", resolved.sources[key], key)
        summary = SdkConfig().diagnostic_summary({})
        self.assertEqual(SUMMARY_KEYS, set(summary))
        self.assertTrue(all(isinstance(value, str) for value in summary.values()))
        self.assertEqual("http://localhost:4317", summary["endpointOrigin"])
        self.assertEqual("grpc", summary["protocol"])
        self.assertEqual("unknown_service", summary["serviceName"])
        self.assertEqual("PT1M", summary["metricInterval"])
        self.assertEqual("PT10S", summary["exportTimeout"])
        self.assertEqual("explicit_bucket_histogram", summary["histogramAggregation"])
        self.assertEqual("true", summary["captureA2aPayloads"])
        self.assertEqual("false", summary["redactSensitiveData"])
        with self.assertRaises(TypeError):
            summary["protocol"] = "other"

    def test_explicit_values_override_environment(self):
        config = SdkConfig(
            endpoint="http://localhost:4317",
            protocol="grpc",
            service_name="explicit",
            metric_interval=2.0,
            export_timeout=0.321,
            headers={"Authorization": "Bearer explicit"},
        )
        resolved = config.resolve({
            "OTEL_SERVICE_NAME": "environment",
            "OTEL_METRIC_EXPORT_INTERVAL": "invalid",
            "OTEL_EXPORTER_OTLP_TIMEOUT": "invalid",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            "OTEL_EXPORTER_OTLP_HEADERS": "authorization=Bearer%20environment,environment-only=x",
        })
        self.assertEqual("explicit", resolved.service_name)
        self.assertEqual(2.0, resolved.metric_interval)
        self.assertEqual(0.321, resolved.export_timeout)
        self.assertEqual("grpc", resolved.protocol)
        self.assertEqual({"authorization": "Bearer explicit"}, dict(resolved.headers))
        self.assertEqual("builder", resolved.sources["serviceName"])
        self.assertEqual("builder", resolved.sources["metricInterval"])
        self.assertEqual("builder", resolved.sources["exportTimeout"])
        self.assertEqual("builder", resolved.sources["headers"])
        self.assertEqual("builder", resolved.sources["endpoint"])
        self.assertEqual("builder", resolved.sources["protocol"])

    def test_environment_units_protocol_and_header_decoding(self):
        resolved = SdkConfig().resolve({
            "OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4317",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            "OTEL_SERVICE_NAME": "test",
            "OTEL_METRIC_EXPORT_INTERVAL": "123",
            "OTEL_EXPORTER_OTLP_TIMEOUT": "456",
            "OTEL_EXPORTER_OTLP_HEADERS": "authorization=Bearer%20token,x-value=a%3Db%2Cc,plus=a+b,utf=%E4%B8%AD",
        })
        self.assertEqual("http://collector:4317", resolved.endpoint)
        self.assertEqual(0.123, resolved.metric_interval)
        self.assertEqual(0.456, resolved.export_timeout)
        self.assertEqual("Bearer token", resolved.headers["authorization"])
        self.assertEqual("a=b,c", resolved.headers["x-value"])
        self.assertEqual("a b", resolved.headers["plus"])
        self.assertEqual("中", resolved.headers["utf"])
        for key in ("endpoint", "protocol", "serviceName", "metricInterval", "exportTimeout", "headers"):
            self.assertEqual("environment", resolved.sources[key], key)
        self.assertEqual("default", resolved.sources["histogramAggregation"])
        summary = resolved.diagnostic_summary()
        self.assertEqual("environment", summary["protocolSource"])
        self.assertEqual("environment", summary["metricIntervalSource"])
        self.assertEqual("environment", summary["exportTimeoutSource"])
        self.assertEqual("environment", summary["headersSource"])

    def test_environment_blank_values_use_defaults(self):
        resolved = SdkConfig().resolve({
            "OTEL_EXPORTER_OTLP_ENDPOINT": "  ",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "  ",
            "OTEL_SERVICE_NAME": "  ",
            "OTEL_EXPORTER_OTLP_HEADERS": "   ",
            "OTEL_EXPORTER_OTLP_CERTIFICATE": "   ",
            "OTEL_METRIC_EXPORT_INTERVAL": "  ",
            "OTEL_EXPORTER_OTLP_TIMEOUT": "  ",
        })
        self.assertEqual("http://localhost:4317", resolved.endpoint)
        self.assertEqual("grpc", resolved.protocol)
        self.assertEqual("unknown_service", resolved.service_name)
        self.assertEqual({}, dict(resolved.headers))
        self.assertEqual(60.0, resolved.metric_interval)
        self.assertEqual(10.0, resolved.export_timeout)
        for key in ("endpoint", "protocol", "serviceName", "metricInterval", "exportTimeout", "headers"):
            self.assertEqual("default", resolved.sources[key], key)

    def test_blank_certificate_environment_is_unset_but_explicit_value_is_validated(self):
        for value in ("", "   ", "\t\n"):
            with self.subTest(value=value):
                resolved = SdkConfig(endpoint="http://localhost:4317").resolve(
                    {"OTEL_EXPORTER_OTLP_CERTIFICATE": value}
                )
                self.assertIsNone(resolved.trusted_certificate)
                self.assertIsNone(resolved.trusted_certificate_data)
        resolved = SdkConfig(endpoint="https://localhost:4317").resolve(
            {"OTEL_EXPORTER_OTLP_CERTIFICATE": "  "}
        )
        self.assertIsNone(resolved.trusted_certificate)
        for explicit in ("", "   "):
            with self.subTest(explicit=explicit):
                with self.assertRaises(ValueError) as caught:
                    SdkConfig(
                        endpoint="https://localhost:4317", trusted_certificate=explicit
                    ).resolve({})
                self.assertEqual(
                    'Invalid OTLP trusted certificate (option "trusted_certificate"): '
                    "cannot read the configured file",
                    str(caught.exception),
                )

    def test_endpoint_validation_and_origin(self):
        resolved = SdkConfig(endpoint="https://collector.example:4318/private-secret/").resolve({})
        self.assertEqual("https://collector.example:4318/private-secret", resolved.endpoint)
        summary = SdkConfig(
            endpoint="https://collector.example:4318/private-secret",
            service_name="app",
            headers={"authorization": "sensitive-token"},
        ).diagnostic_summary({})
        self.assertEqual("https://collector.example:4318", summary["endpointOrigin"])
        self.assertNotIn("private-secret", repr(summary))
        self.assertNotIn("sensitive-token", repr(summary))
        for endpoint in (
            "ftp://localhost:4317", "http:///path", "http://localhost:4317?x=1",
            "http://localhost:4317#frag", "http://user:pass@localhost:4317", "ht!tp://invalid",
            "http://localhost:badport",
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(ValueError):
                    SdkConfig(endpoint=endpoint).resolve({})
        with self.assertRaises(ValueError) as caught:
            SdkConfig(endpoint="http://user:pass@localhost:4317").resolve({})
        self.assertEqual(
            'Invalid OTLP endpoint (option "endpoint"): user information is not allowed; '
            "pass credentials through headers",
            str(caught.exception),
        )
        self.assertNotIn("user:pass", str(caught.exception))
        self.assertNotIn("@localhost", str(caught.exception))
        for endpoint, detail in (
            ("ftp://localhost:4317", "it must be an absolute http:// or https:// URL"),
            ("http://localhost:badport", "it must be an absolute http:// or https:// URL"),
            ("http://localhost:4317?x=1", "query strings and fragments are not supported"),
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(ValueError) as caught:
                    SdkConfig().resolve({"OTEL_EXPORTER_OTLP_ENDPOINT": endpoint})
                self.assertEqual(
                    f"Invalid OTLP endpoint (OTEL_EXPORTER_OTLP_ENDPOINT): {detail}",
                    str(caught.exception),
                )
                self.assertNotIn("localhost", str(caught.exception))

    def test_protocol_service_and_duration_validation(self):
        with self.assertRaises(ValueError) as caught:
            SdkConfig().resolve({"OTEL_EXPORTER_OTLP_PROTOCOL": "http/json"})
        self.assertEqual(
            'Invalid OTLP protocol (OTEL_EXPORTER_OTLP_PROTOCOL): expected "grpc" or "http/protobuf", '
            'got "http/json"',
            str(caught.exception),
        )
        with self.assertRaises(ValueError) as caught:
            SdkConfig(protocol=123).resolve({})  # type: ignore[arg-type]
        self.assertEqual(
            'Invalid OTLP protocol (option "protocol"): expected "grpc" or "http/protobuf", got 123',
            str(caught.exception),
        )
        self.assertEqual("http/protobuf", SdkConfig(protocol="HTTP/PROTOBUF").resolve({}).protocol)
        with self.assertRaises(ValueError) as caught:
            SdkConfig(service_name="  ").resolve({})
        self.assertEqual(
            'Invalid service name (option "service_name"): it must not be empty or whitespace',
            str(caught.exception),
        )
        with self.assertRaises(ValueError):
            SdkConfig().resolve({"OTEL_METRIC_EXPORT_INTERVAL": "not-a-number"})
        with self.assertRaises(ValueError) as caught:
            SdkConfig().resolve({"OTEL_METRIC_EXPORT_INTERVAL": "0"})
        self.assertEqual(
            "Invalid OTEL_METRIC_EXPORT_INTERVAL: it must be at least one millisecond",
            str(caught.exception),
        )
        with self.assertRaises(ValueError):
            SdkConfig().resolve({"OTEL_METRIC_EXPORT_INTERVAL": "-100"})
        with self.assertRaises(ValueError):
            SdkConfig().resolve({"OTEL_METRIC_EXPORT_INTERVAL": " 100 "})
        with self.assertRaises(ValueError):
            SdkConfig().resolve({"OTEL_EXPORTER_OTLP_TIMEOUT": "not-a-number"})
        with self.assertRaises(ValueError) as caught:
            SdkConfig().resolve({"OTEL_EXPORTER_OTLP_TIMEOUT": "-1"})
        self.assertEqual(
            "Invalid OTEL_EXPORTER_OTLP_TIMEOUT: it must not be negative", str(caught.exception)
        )
        with self.assertRaises(ValueError) as caught:
            SdkConfig().resolve({"OTEL_EXPORTER_OTLP_TIMEOUT": "later"})
        self.assertEqual(
            'Invalid OTEL_EXPORTER_OTLP_TIMEOUT: expected a whole number of milliseconds, got "later"',
            str(caught.exception),
        )
        with self.assertRaises(ValueError):
            SdkConfig(metric_interval=0.0005).resolve({})
        with self.assertRaises(ValueError) as caught:
            SdkConfig(metric_interval=0.0005).resolve({})
        self.assertEqual(
            'Invalid metric export interval (option "metric_interval"): must be at least one millisecond',
            str(caught.exception),
        )
        self.assertEqual(0.001, SdkConfig(metric_interval=0.001).resolve({}).metric_interval)
        with self.assertRaises(ValueError):
            SdkConfig(metric_interval=0).resolve({})
        with self.assertRaises(ValueError) as caught:
            SdkConfig(export_timeout=-1).resolve({})
        self.assertEqual(
            'Invalid export timeout (option "export_timeout"): must be finite and non-negative',
            str(caught.exception),
        )
        with self.assertRaises(ValueError) as caught:
            SdkConfig(export_timeout=0.0005).resolve({})
        self.assertEqual(
            'Invalid export timeout (option "export_timeout"): must be at least one millisecond',
            str(caught.exception),
        )
        with self.assertRaises(ValueError) as caught:
            SdkConfig(export_timeout="soon").resolve({})  # type: ignore[arg-type]
        self.assertEqual(
            'Invalid export timeout (option "export_timeout"): expected a number of seconds, got "soon"',
            str(caught.exception),
        )
        with self.assertRaises(ValueError):
            SdkConfig(export_timeout=float("nan")).resolve({})
        with self.assertRaises(ValueError):
            SdkConfig(metric_interval=float("inf")).resolve({})
        with self.assertRaises(ValueError) as caught:
            BatchConfig(schedule_delay="5")
        self.assertEqual(
            'Invalid BatchConfig.schedule_delay (option "BatchConfig.schedule_delay"): '
            'expected a number of seconds, got "5"',
            str(caught.exception),
        )

    def test_zero_export_timeout_is_allowed_from_builder_and_environment(self):
        self.assertEqual(0.0, SdkConfig(export_timeout=0).resolve({}).export_timeout)
        resolved = SdkConfig().resolve({"OTEL_EXPORTER_OTLP_TIMEOUT": "0"})
        self.assertEqual(0.0, resolved.export_timeout)
        self.assertEqual("PT0S", resolved.diagnostic_summary()["exportTimeout"])
        self.assertEqual("builder", SdkConfig(export_timeout=0).resolve({}).export_timeout_source)
        self.assertEqual("environment", resolved.export_timeout_source)

    def test_headers_validation_and_errors_do_not_leak_values(self):
        resolved = SdkConfig(headers={"X-Test": "value", "Authorization": "Bearer token"}).resolve({})
        self.assertEqual({"x-test": "value", "authorization": "Bearer token"}, dict(resolved.headers))
        with self.assertRaises(ValueError) as caught:
            SdkConfig(headers={"Authorization": "first", "authorization": "second"}).resolve({})
        self.assertEqual(
            'Invalid OTLP request headers (option "headers"): each header may appear once',
            str(caught.exception),
        )
        with self.assertRaises(ValueError) as caught:
            SdkConfig(headers="X-Test: value").resolve({})  # type: ignore[arg-type]
        self.assertEqual(
            'Invalid OTLP request headers (option "headers"): '
            "expected a mapping of header names to string values",
            str(caught.exception),
        )
        for headers in (
            {"X Test": "value"}, {" X-Test": "value"}, {"X-Test": "value\nwith\nnewline"},
            {"X-Test": "value\r"}, {"X-Test": "value\0null"}, {"X-Test": "value\x7f"},
            {"X-Test": None}, {"": "value"}, {"bad!": "value"},
        ):
            with self.subTest(headers=headers):
                with self.assertRaises(ValueError):
                    SdkConfig(headers=headers).resolve({})
        self.assertEqual("value\ttab", SdkConfig(headers={"X-Test": "value\ttab"}).resolve({}).headers["x-test"])
        self.assertEqual("value", SdkConfig(headers={"1st-header": "value"}).resolve({}).headers["1st-header"])
        with self.assertRaises(ValueError) as caught:
            SdkConfig().resolve({"OTEL_EXPORTER_OTLP_HEADERS": "=test-secret"})
        self.assertEqual(
            'Invalid OTEL_EXPORTER_OTLP_HEADERS: expected "key=value" pairs separated by commas, '
            "with each key appearing once",
            str(caught.exception),
        )
        self.assertNotIn("test-secret", str(caught.exception))
        for raw in ("novalue", "x=a,x=b", "x=a%ZZ", "x=a%", "x=a,"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as caught:
                    SdkConfig().resolve({"OTEL_EXPORTER_OTLP_HEADERS": raw})
                self.assertTrue(
                    str(caught.exception).startswith("Invalid OTEL_EXPORTER_OTLP_HEADERS: "),
                    str(caught.exception),
                )
                self.assertNotIn("a%", str(caught.exception))
        resolved = SdkConfig(headers={"X-Explicit": "a+b%20c"}).resolve(
            {"OTEL_EXPORTER_OTLP_HEADERS": "invalid"}
        )
        self.assertEqual({"x-explicit": "a+b%20c"}, dict(resolved.headers))
        self.assertEqual({}, dict(SdkConfig().resolve({"OTEL_EXPORTER_OTLP_HEADERS": ""}).headers))

    def test_histogram_aggregation_sources_and_validation(self):
        key = "OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION"
        self.assertEqual("explicit_bucket_histogram", SdkConfig().resolve({}).histogram_aggregation)
        resolved = SdkConfig().resolve({key: "BASE2_EXPONENTIAL_BUCKET_HISTOGRAM"})
        self.assertEqual("base2_exponential_bucket_histogram", resolved.histogram_aggregation)
        self.assertEqual("environment", resolved.sources["histogramAggregation"])
        self.assertEqual("environment", resolved.diagnostic_summary()["histogramAggregationSource"])
        explicit = SdkConfig(histogram_aggregation="BASE2_EXPONENTIAL_BUCKET_HISTOGRAM").resolve({key: "unknown"})
        self.assertEqual("base2_exponential_bucket_histogram", explicit.histogram_aggregation)
        self.assertEqual("builder", explicit.histogram_aggregation_source)
        self.assertEqual("builder", explicit.diagnostic_summary()["histogramAggregationSource"])
        for value in ("unknown", "", 1):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as caught:
                    SdkConfig(histogram_aggregation=value).resolve({})
                self.assertEqual(
                    "Invalid OTLP histogram aggregation (option \"histogram_aggregation\"): "
                    "expected one of explicit_bucket_histogram or base2_exponential_bucket_histogram, "
                    + ('got "unknown"' if value == "unknown" else 'got ""' if value == "" else "got 1"),
                    str(caught.exception),
                )
        with self.assertRaises(ValueError) as caught:
            SdkConfig().resolve({key: "unknown"})
        self.assertEqual(
            f"Invalid OTLP histogram aggregation ({key}): expected one of explicit_bucket_histogram or "
            'base2_exponential_bucket_histogram, got "unknown"',
            str(caught.exception),
        )

    def test_capture_and_redaction_settings(self):
        resolved = SdkConfig(capture_a2a_payloads=False, redact_sensitive_data=True).resolve({})
        self.assertFalse(resolved.capture_a2a_payloads)
        self.assertTrue(resolved.redact_sensitive_data)
        summary = resolved.diagnostic_summary()
        self.assertEqual("false", summary["captureA2aPayloads"])
        self.assertEqual("true", summary["redactSensitiveData"])
        with self.assertRaises(ValueError):
            SdkConfig(capture_a2a_payloads="false").resolve({})
        with self.assertRaises(ValueError):
            SdkConfig(redact_sensitive_data=1).resolve({})
        with self.assertRaises(ValueError):
            SdkConfig(enabled=1).resolve({})

    def test_batch_config_allows_zero_and_rejects_invalid(self):
        batch = BatchConfig(schedule_delay=0, export_timeout=0)
        self.assertEqual(0.0, batch.schedule_delay)
        self.assertEqual(0.0, batch.export_timeout)
        self.assertEqual(0.0, SdkConfig(span_batch=batch, log_batch=batch).resolve({}).span_batch.export_timeout)
        self.assertEqual(0.0005, BatchConfig(schedule_delay=0.0005).schedule_delay)
        for kwargs in (
            {"schedule_delay": -1}, {"export_timeout": -1}, {"schedule_delay": float("nan")},
            {"export_timeout": float("inf")}, {"schedule_delay": True}, {"export_timeout": "1"},
            {"max_queue_size": 0}, {"max_export_batch_size": 0},
            {"max_queue_size": 10, "max_export_batch_size": 11},
            {"max_queue_size": True}, {"max_export_batch_size": 1.5},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    BatchConfig(**kwargs)
        with self.assertRaises(ValueError):
            SdkConfig(span_batch=None).resolve({})
        with self.assertRaises(ValueError):
            SdkConfig(log_batch=None).resolve({})


if __name__ == "__main__":
    unittest.main()
