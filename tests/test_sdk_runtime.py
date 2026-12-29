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

import importlib.metadata
import threading
import time
import unittest
from unittest.mock import patch

from opentelemetry._logs import SeverityNumber
from opentelemetry.trace import SpanKind, get_current_span, set_span_in_context
from runtime_support import FakeLogExporter, FakeMetricExporter, FakeSpanExporter

from openan_observability_sdk import (
    A2AStreamCancellation,
    BatchConfig,
    LogSeverity,
    ObservabilitySdk,
    SdkConfig,
    SignalKind,
)


def make_exporters():
    return FakeSpanExporter(), FakeMetricExporter(), FakeLogExporter()


def base_config(**overrides):
    values = {"service_name": "test-sdk", "metric_interval": 3600.0}
    values.update(overrides)
    return SdkConfig(**values)


def start_with_fakes(config=None):
    exporters = make_exporters()
    with patch("openan_observability_sdk.sdk._build_exporters", return_value=exporters):
        sdk = ObservabilitySdk.start(config or base_config())
    return sdk, exporters


def record(sdk):
    if not sdk.enabled:
        return
    tracer = sdk.get_tracer_provider().get_tracer("test")
    logger = sdk.get_logger_provider().get_logger("test")
    meter = sdk.get_meter_provider().get_meter("test")
    with tracer.start_as_current_span("raw-span"):
        logger.emit(
            body="recorded",
            severity_number=SeverityNumber.INFO,
            severity_text="INFO",
            attributes={"raw.attribute": "value"},
        )
        meter.create_counter("raw.counter").add(1)


def metric_points(batch):
    points = []
    for resource_metrics in batch.resource_metrics:
        for scope_metrics in resource_metrics.scope_metrics:
            for metric in scope_metrics.metrics:
                points.append(metric)
    return points


class SdkRuntimeTest(unittest.TestCase):
    def test_runtime_status_versions_summary_and_enabled_switch(self):
        sdk, exporters = start_with_fakes()
        try:
            self.assertEqual(
                {"enabled": True, "closed": False, "reconfiguring": False},
                dict(sdk.runtime_status()),
            )
            status = sdk.runtime_status()
            with self.assertRaises(TypeError):
                status["enabled"] = False
            self.assertEqual(
                {"a2at": "1.0.0", "agent": "1.0.0", "workflow": "1.0.0"},
                dict(sdk.signal_definition_versions()),
            )
            versions = sdk.signal_definition_versions()
            with self.assertRaises(TypeError):
                versions["agent"] = "wrong"
            summary = sdk.diagnostic_summary()
            try:
                expected_version = importlib.metadata.version("openan-observability-sdk")
            except Exception:
                expected_version = "unknown"
            self.assertEqual(expected_version, summary["sdkVersion"])
            self.assertEqual("test-sdk", summary["serviceName"])
            self.assertEqual("http://localhost:4317", summary["endpointOrigin"])
            self.assertEqual("builder", summary["serviceNameSource"])
            self.assertEqual("builder", summary["metricIntervalSource"])
            self.assertEqual("default", summary["histogramAggregationSource"])
            with self.assertRaises(TypeError):
                summary["protocol"] = "other"
            with patch("importlib.metadata.version", side_effect=importlib.metadata.PackageNotFoundError):
                self.assertEqual("unknown", sdk.diagnostic_summary()["sdkVersion"])

            sdk.set_enabled(False)
            self.assertFalse(sdk.enabled)
            self.assertFalse(sdk.is_enabled())
            self.assertFalse(sdk.runtime_status()["enabled"])
            record(sdk)
            self.assertEqual([], exporters[0].spans)
            sdk.set_enabled(True)
            record(sdk)
            self.assertTrue(sdk.flush(5))
            self.assertEqual(1, len(exporters[0].spans))
            self.assertEqual(1, len(exporters[2].logs))
            with self.assertRaises(ValueError):
                sdk.set_enabled(1)
            self.assertIs(sdk.get_tracer_provider(), sdk._tracer_provider)
            self.assertIs(sdk.get_meter_provider(), sdk._meter_provider)
            self.assertIs(sdk.get_logger_provider(), sdk._logger_provider)
            self.assertIs(sdk.tracer_provider, sdk._tracer_provider)
            self.assertEqual(
                {"trace", "metric", "log"}, set(sdk.providers)
            )
            self.assertIs(sdk.providers["trace"], sdk._tracer_provider)
        finally:
            sdk.close()

    def test_close_is_idempotent_and_keeps_enabled_switch(self):
        sdk, exporters = start_with_fakes(base_config(enabled=False))
        self.assertFalse(sdk.enabled)
        sdk.close()
        sdk.close()
        self.assertTrue(sdk.runtime_status()["closed"])
        self.assertFalse(sdk.runtime_status()["enabled"])
        self.assertFalse(sdk.enabled)
        sdk.set_enabled(True)
        self.assertTrue(sdk.enabled)
        self.assertTrue(sdk.runtime_status()["enabled"])
        self.assertTrue(sdk.runtime_status()["closed"])
        sdk.set_enabled(False)
        self.assertFalse(sdk.enabled)
        self.assertEqual(1, exporters[0].shutdowns)

    def test_flush_and_export_failure_counts(self):
        sdk, exporters = start_with_fakes()
        try:
            self.assertEqual({"trace": 0, "metric": 0, "log": 0}, dict(sdk.export_failure_counts()))
            record(sdk)
            self.assertTrue(sdk.flush(5))
            self.assertEqual(1, len(exporters[0].spans))
            self.assertEqual(1, len(exporters[1].batches))
            self.assertEqual(1, len(exporters[2].logs))
            exporters[0].fail = True
            record(sdk)
            self.assertFalse(sdk.flush(5))
            counts = sdk.export_failure_counts()
            self.assertGreater(counts["trace"], 0)
            self.assertEqual(0, counts["metric"])
            self.assertEqual(0, counts["log"])
            with self.assertRaises(TypeError):
                counts["trace"] = 0
            exporters[0].fail = False
            self.assertTrue(sdk.flush(5))
            self.assertEqual(counts, sdk.export_failure_counts())
            with patch.object(sdk._logger_provider, "force_flush", return_value=False):
                self.assertFalse(sdk.flush(1))
            self.assertEqual(counts, sdk.export_failure_counts())
            self.assertIsInstance(sdk.export_failure_counts()["trace"], int)
            for invalid in (-1, float("nan"), float("inf"), True, "1"):
                with self.subTest(timeout=invalid):
                    with self.assertRaises(ValueError):
                        sdk.flush(invalid)
            self.assertTrue(sdk.force_flush(5))
        finally:
            sdk.close()

    def test_per_signal_export_failures_are_counted(self):
        sdk, exporters = start_with_fakes()
        try:
            exporters[1].fail = True
            exporters[2].fail = True
            record(sdk)
            self.assertFalse(sdk.flush(5))
            counts = sdk.export_failure_counts()
            self.assertEqual(0, counts["trace"])
            self.assertGreater(counts["metric"], 0)
            self.assertGreater(counts["log"], 0)
            exporters[1].fail = False
            exporters[2].fail = False
            record(sdk)
            self.assertTrue(sdk.flush(5))
            self.assertEqual(counts, sdk.export_failure_counts())
        finally:
            sdk.close()

    def test_set_enabled_gates_observe_signals_and_close_keeps_enabled(self):
        sdk, exporters = start_with_fakes()
        observe = sdk.observe()
        try:
            def record_observe():
                with observe.trace(
                    "SendMessage",
                    SignalKind.CLIENT,
                    {"extension.name": "task-t", "task.type": "diagnosis"},
                ) as span:
                    with span.make_current():
                        current_valid = get_current_span().get_span_context().is_valid
                    observe.metric("task.count", 1, {"task.type": "diagnosis"})
                    observe.log(
                        "agent.lcm",
                        LogSeverity.INFO,
                        "agent online",
                        {
                            "gen_ai.agent.name": "diagnosis-agent",
                            "agent.role": "diagnosis",
                            "agent.skills": ["retrieve", "reason"],
                            "agent.state": "online",
                        },
                    )
                    observe.log_record(
                        LogSeverity.INFO, "general log", {"logger.name": "a2a-t-server"}
                    )
                    span.ok()
                    return span.valid, current_valid

            self.assertTrue(sdk.enabled)
            self.assertTrue(sdk.is_enabled())
            self.assertTrue(sdk.runtime_status()["enabled"])

            sdk.set_enabled(False)
            self.assertFalse(sdk.enabled)
            self.assertFalse(sdk.is_enabled())
            self.assertFalse(sdk.runtime_status()["enabled"])
            self.assertEqual((False, False), record_observe())
            self.assertTrue(sdk.flush(5))
            self.assertEqual([], exporters[0].spans)
            self.assertEqual([], exporters[2].logs)
            self.assertEqual(
                [],
                [metric for batch in exporters[1].batches for metric in metric_points(batch)],
            )

            sdk.set_enabled(True)
            self.assertTrue(sdk.enabled)
            self.assertTrue(sdk.is_enabled())
            self.assertTrue(sdk.runtime_status()["enabled"])
            self.assertEqual((True, True), record_observe())
            self.assertTrue(sdk.flush(5))
            self.assertEqual(1, len(exporters[0].spans))
            self.assertEqual(2, len(exporters[2].logs))
            metric_names = [
                metric.name for batch in exporters[1].batches for metric in metric_points(batch)
            ]
            self.assertIn("gen_ai.agent.a2at.task.count", metric_names)
            self.assertEqual(
                {"trace": 0, "metric": 0, "log": 0}, dict(sdk.export_failure_counts())
            )
        finally:
            sdk.close()
        self.assertTrue(sdk.enabled)
        self.assertTrue(sdk.is_enabled())
        self.assertTrue(sdk.runtime_status()["enabled"])
        self.assertTrue(sdk.runtime_status()["closed"])

    def test_update_exporters_rejections(self):
        sdk, exporters = start_with_fakes()
        try:
            def messages(captured):
                return [line.split(":", 2)[2] for line in captured.output]

            with self.assertLogs("openan_observability_sdk", level="WARNING") as captured:
                self.assertFalse(sdk.update_exporters(None))
                self.assertFalse(sdk.update_exporters("http://localhost:4317"))
                self.assertFalse(sdk.update_exporters(base_config(endpoint="ftp://localhost:4317")))
            self.assertEqual(
                [
                    'Observation exporter update failed reason=INVALID_CONFIG '
                    'the update must be an "SdkConfig"',
                    'Observation exporter update failed reason=INVALID_CONFIG '
                    'the update must be an "SdkConfig"',
                    "Observation exporter update failed reason=INVALID_CONFIG ValueError: "
                    'Invalid OTLP endpoint (option "endpoint"): it must be an absolute '
                    "http:// or https:// URL",
                ],
                messages(captured),
            )
            self.assertEqual("http://localhost:4317", sdk.diagnostic_summary()["endpointOrigin"])
            variations = [
                ({"service_name": "other"}, "service_name"),
                ({"metric_interval": 7200.0}, "metric_interval"),
                ({"histogram_aggregation": "base2_exponential_bucket_histogram"}, "histogram_aggregation"),
                ({"capture_a2a_payloads": False}, "capture_a2a_payloads"),
                ({"redact_sensitive_data": True}, "redact_sensitive_data"),
                ({"span_batch": BatchConfig(schedule_delay=2.0)}, "span_batch.schedule_delay"),
                ({"log_batch": BatchConfig(schedule_delay=2.0)}, "log_batch.schedule_delay"),
            ]
            for override, option in variations:
                with self.subTest(override=override):
                    with patch(
                        "openan_observability_sdk.sdk._build_exporters",
                        side_effect=AssertionError("replacement must not be built"),
                    ), self.assertLogs("openan_observability_sdk", level="WARNING") as captured:
                        self.assertFalse(sdk.update_exporters(base_config(**override)))
                    self.assertEqual(
                        [
                            "Observation exporter update failed reason=PROVIDER_SETTINGS_CHANGED "
                            f"changed={option}"
                        ],
                        messages(captured),
                    )
            self.assertEqual(0, exporters[0].shutdowns)
            self.assertEqual("http://localhost:4317", sdk.diagnostic_summary()["endpointOrigin"])

            with (
                patch(
                    "openan_observability_sdk.sdk._build_exporters",
                    side_effect=RuntimeError("synthetic build failure"),
                ),
                self.assertLogs("openan_observability_sdk", level="WARNING") as captured,
            ):
                self.assertFalse(sdk.update_exporters(base_config(endpoint="http://localhost:4417")))
            self.assertEqual(
                [
                    "Observation exporter update failed reason=EXPORTER_INIT_FAILED "
                    "RuntimeError: synthetic build failure"
                ],
                messages(captured),
            )
            self.assertFalse(sdk.runtime_status()["reconfiguring"])
            self.assertEqual("http://localhost:4317", sdk.diagnostic_summary()["endpointOrigin"])
            self.assertEqual(0, exporters[0].shutdowns)

            replacement = make_exporters()
            with (
                patch("openan_observability_sdk.sdk._build_exporters", return_value=replacement),
                patch.object(sdk._tracer_provider, "force_flush", return_value=False),
                self.assertLogs("openan_observability_sdk", level="WARNING") as captured,
            ):
                self.assertFalse(sdk.update_exporters(base_config(endpoint="http://localhost:4417")))
            self.assertEqual(
                ["Observation exporter update failed reason=FLUSH_FAILED"], messages(captured)
            )
            self.assertEqual(1, replacement[0].shutdowns)
            self.assertEqual("http://localhost:4317", sdk.diagnostic_summary()["endpointOrigin"])
            self.assertEqual(0, exporters[0].shutdowns)
            self.assertFalse(sdk.runtime_status()["reconfiguring"])
        finally:
            sdk.close()
        with self.assertLogs("openan_observability_sdk", level="WARNING") as captured:
            self.assertFalse(sdk.update_exporters(base_config(endpoint="http://localhost:4418")))
        self.assertEqual(
            ["Observation exporter update failed reason=SDK_CLOSED"], messages(captured)
        )

    def test_update_exporters_success_ignores_enabled_and_shuts_old(self):
        sdk, exporters = start_with_fakes()
        try:
            record(sdk)
            self.assertTrue(sdk.flush(5))
            replacement = make_exporters()
            with patch("openan_observability_sdk.sdk._build_exporters", return_value=replacement):
                updated = sdk.update_exporters(base_config(
                    endpoint="http://localhost:4318", protocol="http/protobuf", headers={"x-target": "new"},
                    export_timeout=0.5, enabled=False,
                ))
            self.assertTrue(updated)
            self.assertEqual(1, exporters[0].shutdowns)
            self.assertEqual(1, exporters[1].shutdowns)
            self.assertEqual(1, exporters[2].shutdowns)
            self.assertTrue(sdk.enabled)
            self.assertEqual("http://localhost:4318", sdk.diagnostic_summary()["endpointOrigin"])
            self.assertEqual("http/protobuf", sdk.diagnostic_summary()["protocol"])
            self.assertEqual("http://localhost:4318", sdk._config.endpoint)
            self.assertEqual({"x-target": "new"}, dict(sdk._config.headers))
            record(sdk)
            self.assertTrue(sdk.flush(5))
            self.assertEqual(1, len(replacement[0].spans))
            self.assertEqual(0, len(exporters[0].spans[1:]))
            self.assertFalse(sdk.runtime_status()["reconfiguring"])
        finally:
            sdk.close()

    def test_update_exporters_ignores_prior_export_failures(self):
        sdk, exporters = start_with_fakes()
        try:
            record(sdk)
            self.assertTrue(sdk.flush(5))
            exporters[0].fail = True
            record(sdk)
            self.assertFalse(sdk.flush(5))
            counts = dict(sdk.export_failure_counts())
            self.assertGreater(counts["trace"], 0)
            reported = sdk._reported_failures
            self.assertEqual(sdk._export_failures, reported)

            replacement = make_exporters()
            with patch("openan_observability_sdk.sdk._build_exporters", return_value=replacement):
                with patch.object(
                    sdk, "flush", side_effect=AssertionError("update must not call flush")
                ):
                    self.assertTrue(
                        sdk.update_exporters(base_config(endpoint="http://localhost:4417"))
                    )
            self.assertEqual(counts, dict(sdk.export_failure_counts()))
            self.assertEqual(reported, sdk._reported_failures)
            self.assertEqual(1, exporters[0].shutdowns)

            record(sdk)
            self.assertTrue(sdk.flush(5))
            self.assertEqual(1, len(replacement[0].spans))
            self.assertEqual(reported, sdk._reported_failures)
        finally:
            sdk.close()

    def test_update_exporters_does_not_report_unreported_failures(self):
        sdk, exporters = start_with_fakes()
        try:
            exporters[0].fail = True
            record(sdk)
            sdk._tracer_provider.force_flush()
            counts = dict(sdk.export_failure_counts())
            self.assertGreater(counts["trace"], 0)
            self.assertEqual(0, sdk._reported_failures)

            replacement = make_exporters()
            with patch("openan_observability_sdk.sdk._build_exporters", return_value=replacement):
                self.assertTrue(
                    sdk.update_exporters(base_config(endpoint="http://localhost:4417"))
                )
            self.assertEqual(counts, dict(sdk.export_failure_counts()))
            self.assertEqual(0, sdk._reported_failures)

            record(sdk)
            self.assertFalse(sdk.flush(5))
            self.assertEqual(counts, dict(sdk.export_failure_counts()))
            self.assertEqual(sdk._export_failures, sdk._reported_failures)
            self.assertTrue(sdk.flush(5))
            self.assertEqual(1, len(replacement[0].spans))
        finally:
            sdk.close()

    def test_flush_hard_timeout_returns_while_provider_is_blocked(self):
        sdk, exporters = start_with_fakes()
        release = threading.Event()
        entered = threading.Event()
        finished = threading.Event()

        def blocked_force_flush(timeout_millis=30_000):
            entered.set()
            try:
                release.wait(5)
                return True
            finally:
                finished.set()

        try:
            with patch.object(
                sdk._tracer_provider, "force_flush", side_effect=blocked_force_flush
            ):
                started = time.monotonic()
                result = sdk.flush(0.05)
                elapsed = time.monotonic() - started
                self.assertFalse(result)
                self.assertLess(elapsed, 1.0)
                self.assertTrue(entered.wait(1))
                release.set()
                self.assertTrue(finished.wait(5))
            record(sdk)
            self.assertTrue(sdk.flush(5))
            self.assertEqual(1, len(exporters[0].spans))
            with patch.object(
                sdk._logger_provider, "force_flush", side_effect=RuntimeError("synthetic")
            ):
                self.assertFalse(sdk.flush(1))
        finally:
            release.set()
            sdk.close()

    def test_update_exporters_old_shutdown_failure_does_not_roll_back(self):
        sdk, exporters = start_with_fakes()
        try:
            exporters[0].shutdown_raises = True
            replacement = make_exporters()
            with patch("openan_observability_sdk.sdk._build_exporters", return_value=replacement):
                updated = sdk.update_exporters(base_config(endpoint="http://localhost:4417"))
            self.assertFalse(updated)
            self.assertEqual("http://localhost:4417", sdk.diagnostic_summary()["endpointOrigin"])
            self.assertEqual(1, exporters[0].shutdowns)
            self.assertEqual(1, exporters[1].shutdowns)
            self.assertEqual(1, exporters[2].shutdowns)
            record(sdk)
            self.assertTrue(sdk.flush(5))
            self.assertEqual(1, len(replacement[0].spans))
            self.assertEqual(0, len(exporters[0].spans))
            self.assertFalse(sdk.runtime_status()["reconfiguring"])
        finally:
            sdk.close()

    def test_update_exporters_rejects_when_reconfiguring(self):
        sdk, exporters = start_with_fakes()
        entered = threading.Event()
        release = threading.Event()
        replacement = make_exporters()

        def blocking_build(config):
            if config.endpoint == "http://localhost:4417":
                entered.set()
                release.wait(5)
            return replacement

        result = {}
        try:
            with patch("openan_observability_sdk.sdk._build_exporters", side_effect=blocking_build):
                thread = threading.Thread(
                    target=lambda: result.setdefault(
                        "first", sdk.update_exporters(base_config(endpoint="http://localhost:4417"))
                    )
                )
                thread.start()
                self.assertTrue(entered.wait(5))
                self.assertTrue(sdk.runtime_status()["reconfiguring"])
                self.assertFalse(sdk.update_exporters(base_config(endpoint="http://localhost:4418")))
                release.set()
                thread.join(5)
                self.assertFalse(thread.is_alive())
            self.assertTrue(result.get("first"))
            self.assertFalse(sdk.runtime_status()["reconfiguring"])
        finally:
            release.set()
            sdk.close()

    def test_close_during_update_does_not_install_replacement(self):
        sdk, exporters = start_with_fakes()
        entered = threading.Event()
        release = threading.Event()
        replacement = make_exporters()
        original_force_flush = sdk._tracer_provider.force_flush

        def blocking_force_flush(timeout_millis=30_000):
            entered.set()
            release.wait(5)
            return original_force_flush(timeout_millis)

        update_result = {}
        close_result = {}

        def do_update():
            update_result["value"] = sdk.update_exporters(base_config(endpoint="http://localhost:4417"))

        def do_close():
            sdk.close()
            close_result["done"] = True

        try:
            with patch.object(sdk._tracer_provider, "force_flush", side_effect=blocking_force_flush):
                with patch("openan_observability_sdk.sdk._build_exporters", return_value=replacement):
                    update_thread = threading.Thread(target=do_update)
                    update_thread.start()
                    self.assertTrue(entered.wait(5))
                    close_thread = threading.Thread(target=do_close)
                    close_thread.start()
                    deadline = time.monotonic() + 5
                    while not sdk.runtime_status()["closed"] and time.monotonic() < deadline:
                        time.sleep(0.005)
                    self.assertTrue(sdk.runtime_status()["closed"])
                    release.set()
                    update_thread.join(10)
                    close_thread.join(10)
                    self.assertFalse(update_thread.is_alive())
                    self.assertFalse(close_thread.is_alive())
            self.assertFalse(update_result.get("value"))
            self.assertTrue(close_result.get("done"))
            self.assertEqual(1, replacement[0].shutdowns)
            self.assertEqual("http://localhost:4317", sdk.diagnostic_summary()["endpointOrigin"])
            self.assertFalse(sdk.runtime_status()["reconfiguring"])
            self.assertEqual([], replacement[0].spans)
            self.assertEqual([], replacement[2].logs)
        finally:
            release.set()
            sdk.close()

    def test_histogram_aggregation_and_exemplar_filter(self):
        for aggregation, expected_type, expect_bucket in (
            ("explicit_bucket_histogram", "Histogram", True),
            ("base2_exponential_bucket_histogram", "ExponentialHistogram", False),
        ):
            with self.subTest(aggregation=aggregation):
                sdk, exporters = start_with_fakes(base_config(histogram_aggregation=aggregation))
                try:
                    span = sdk.get_tracer_provider().get_tracer("test").start_span("raw-span")
                    histogram = sdk.get_meter_provider().get_meter("test").create_histogram(
                        "gen_ai.agent.a2at.task.duration", unit="s"
                    )
                    histogram.record(0.042, context=set_span_in_context(span))
                    span.end()
                    self.assertTrue(sdk.flush(5))
                    self.assertGreaterEqual(len(exporters[1].batches), 1)
                    metrics = metric_points(exporters[1].batches[-1])
                    metric = next(item for item in metrics if item.name == "gen_ai.agent.a2at.task.duration")
                    self.assertEqual("s", metric.unit)
                    self.assertEqual(expected_type, type(metric.data).__name__)
                    point = metric.data.data_points[0]
                    self.assertEqual(0.042, point.sum)
                    if expect_bucket:
                        self.assertIn(0.05, point.explicit_bounds)
                        self.assertEqual(1, len(point.exemplars))
                        self.assertEqual(span.get_span_context().trace_id, point.exemplars[0].trace_id)
                        self.assertEqual(span.get_span_context().span_id, point.exemplars[0].span_id)
                finally:
                    sdk.close()

    def test_instrumentation_scope_names_match_java(self):
        sdk, exporters = start_with_fakes()
        try:
            observe = sdk.observe()
            with observe.trace(
                "SendMessage",
                SignalKind.CLIENT,
                {"extension.name": "task-t", "task.type": "diagnosis"},
            ) as span:
                observe.metric("task.count", 1, {"task.type": "diagnosis"})
                observe.log(
                    "agent.lcm",
                    LogSeverity.INFO,
                    "agent online",
                    {
                        "gen_ai.agent.name": "diagnosis-agent",
                        "agent.role": "diagnosis",
                        "agent.skills": ["retrieve", "reason"],
                        "agent.state": "online",
                    },
                )
                span.ok()
            self.assertTrue(sdk.flush(5))
            self.assertEqual(1, len(exporters[0].spans))
            self.assertEqual("a2at.observability", exporters[0].spans[0].instrumentation_scope.name)
            metric_scopes = [
                scope_metrics.scope.name
                for resource_metrics in exporters[1].batches[-1].resource_metrics
                for scope_metrics in resource_metrics.scope_metrics
            ]
            self.assertEqual(["a2at.observability"], metric_scopes)
            self.assertEqual(1, len(exporters[2].logs))
            self.assertEqual("a2at.observability", exporters[2].logs[0].instrumentation_scope.name)
        finally:
            sdk.close()

    def test_zero_timeouts_start_and_run(self):
        config = base_config(
            export_timeout=0,
            span_batch=BatchConfig(schedule_delay=0, export_timeout=0),
            log_batch=BatchConfig(schedule_delay=0, export_timeout=0),
        )
        sdk = ObservabilitySdk.start(config)
        try:
            self.assertTrue(sdk.enabled)
        finally:
            sdk.close()
        from openan_observability_sdk.sdk import _exporter_timeout

        self.assertNotEqual(0.0, _exporter_timeout(0.0))
        self.assertEqual(2.0, _exporter_timeout(2.0))
        sdk, exporters = start_with_fakes(config)
        try:
            record(sdk)
            self.assertTrue(sdk.flush(5))
            self.assertEqual(1, len(exporters[0].spans))
        finally:
            sdk.close()

    def test_effective_batch_timeouts_are_applied_to_exporters(self):
        from openan_observability_sdk import sdk as sdk_module

        self.assertEqual(0.05, sdk_module._effective_batch_exporter_timeout(5.0, 0.05))
        self.assertEqual(0.25, sdk_module._effective_batch_exporter_timeout(0.25, 1.0))
        self.assertEqual(30.0, sdk_module._effective_batch_exporter_timeout(0.0, 0.0))
        self.assertEqual(0.25, sdk_module._effective_batch_exporter_timeout(0.25, 0.0))

        created = []

        class _Recorder:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                created.append(self)

            def shutdown(self):
                pass

        config = base_config(
            protocol="http/protobuf",
            endpoint="http://localhost:4318",
            export_timeout=5.0,
            span_batch=BatchConfig(export_timeout=0.05),
            log_batch=BatchConfig(export_timeout=0.1),
        ).resolve()
        with (
            patch("opentelemetry.exporter.otlp.proto.http.trace_exporter.OTLPSpanExporter", _Recorder),
            patch("opentelemetry.exporter.otlp.proto.http.metric_exporter.OTLPMetricExporter", _Recorder),
            patch("opentelemetry.exporter.otlp.proto.http.log_exporter.OTLPLogExporter", _Recorder),
        ):
            sdk_module._build_exporters(config)
        self.assertEqual([0.05, 5.0, 0.1], [item.kwargs["timeout"] for item in created])

    def test_cancellation_processor_is_registered_before_batch(self):
        sdk, exporters = start_with_fakes()
        try:
            tracer = sdk._tracer_provider.get_tracer("official")
            with A2AStreamCancellation.make_current("Task-T"):
                tracer.start_span("SendStreamingMessage-end", kind=SpanKind.SERVER).end()
                tracer.start_span("unrelated", kind=SpanKind.SERVER).end()
            self.assertTrue(sdk.flush(5))
            spans = exporters[0].spans
            cancelled = next(span for span in spans if span.name == "SendStreamingMessage-end")
            self.assertEqual("SendStreamingMessage", cancelled.attributes["gen_ai.agent.a2a.operation.name"])
            self.assertIs(True, cancelled.attributes["a2a.stream.cancelled"])
            self.assertEqual("task-t", cancelled.attributes["gen_ai.agent.a2at.extension.name"])
            unrelated = next(span for span in spans if span.name == "unrelated")
            self.assertNotIn("a2a.stream.cancelled", unrelated.attributes)
            processors = sdk._tracer_provider._active_span_processor._span_processors
            self.assertIsInstance(processors[0], A2AStreamCancellation)
        finally:
            sdk.close()


if __name__ == "__main__":
    unittest.main()
