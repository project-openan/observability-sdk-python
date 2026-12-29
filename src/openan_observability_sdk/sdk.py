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
import inspect
import logging
import math
import os
import re
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

from opentelemetry.metrics import Histogram
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor, LogRecordExporter, LogRecordExportResult
from opentelemetry.sdk.metrics import MeterProvider as SdkMeterProvider
from opentelemetry.sdk.metrics import TraceBasedExemplarFilter
from opentelemetry.sdk.metrics.export import (
    MetricExporter,
    MetricExportResult,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.metrics.view import (
    ExplicitBucketHistogramAggregation,
    ExponentialBucketHistogramAggregation,
    View,
)
from opentelemetry.sdk.resources import SERVICE_NAME, OTELResourceDetector, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

from openan_observability_sdk.a2a_stream_cancellation import A2AStreamCancellation
from openan_observability_sdk.config import ResolvedSdkConfig, SdkConfig, _decode_percent
from openan_observability_sdk.definitions import SignalCatalog, load_catalog
from openan_observability_sdk.observability import Observability

_LOG = logging.getLogger("openan_observability_sdk")
_EXPLICIT_DURATION_BOUNDARIES = [
    0.001,
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    30.0,
    60.0,
    120.0,
    300.0,
    600.0,
    1800.0,
    3600.0,
]
_EXPLICIT_DURATION_METRICS = (
    "task.duration",
    "authorization.duration",
    "workflow.duration",
    "step.duration",
    "substep.duration",
)
_DEFAULT_BATCH_TIMEOUT_MILLIS = 30_000.0
# OpenTelemetry Python treats ``None`` as "use the environment/default", not as
# "no deadline". A one-year timeout is the practical equivalent of Java's zero.
_NO_EXPORT_DEADLINE_SECONDS = 365 * 24 * 60 * 60.0


class ObservabilitySdk:
    """Owns the OpenTelemetry providers used by this SDK instance."""

    @classmethod
    def start(cls, config: SdkConfig | None = None) -> ObservabilitySdk:
        """Create an SDK instance with the supplied settings and environment defaults."""

        return cls((config or SdkConfig()).resolve())

    @staticmethod
    def instance_id(attributes: str | None = None) -> str:
        """Resolve ``service.instance.id`` using Java-compatible resource rules."""

        env = dict(os.environ)
        if attributes is None:
            env.pop("OTEL_RESOURCE_ATTRIBUTES", None)
        else:
            env["OTEL_RESOURCE_ATTRIBUTES"] = attributes
        return _instance_id(env)

    def __init__(self, config: ResolvedSdkConfig) -> None:
        self._config = config
        self._provider_config = config
        self._closed = False
        self._providers_closed = False
        self._reconfiguring = False
        self._state_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._failure_lock = threading.Lock()
        self._export_failures = 0
        self._reported_failures = 0
        self._signal_failures = {"trace": 0, "metric": 0, "log": 0}
        self._enabled = threading.Event()
        if config.enabled:
            self._enabled.set()

        self._catalog: SignalCatalog = load_catalog()
        instance_id = _instance_id()
        resource = Resource.create(
            {
                SERVICE_NAME: config.service_name,
                "service.instance.id": instance_id,
            }
        )
        exporters = _build_exporters(config)
        self._span_exporter = _SwitchingSpanExporter(
            exporters[0], lambda: self._record_export_failure("trace")
        )
        self._metric_exporter = _SwitchingMetricExporter(
            exporters[1], lambda: self._record_export_failure("metric")
        )
        self._log_exporter = _SwitchingLogExporter(
            exporters[2], lambda: self._record_export_failure("log")
        )

        self._tracer_provider = TracerProvider(resource=resource)
        self._tracer_provider.add_span_processor(A2AStreamCancellation())
        self._tracer_provider.add_span_processor(
            BatchSpanProcessor(
                self._span_exporter,
                max_queue_size=config.span_batch.max_queue_size,
                schedule_delay_millis=_to_millis(config.span_batch.schedule_delay),
                max_export_batch_size=config.span_batch.max_export_batch_size,
                export_timeout_millis=_batch_timeout_millis(config.span_batch.export_timeout),
            )
        )

        metric_reader = PeriodicExportingMetricReader(
            self._metric_exporter,
            export_interval_millis=_to_millis(config.metric_interval),
            export_timeout_millis=_batch_timeout_millis(config.export_timeout),
        )
        self._meter_provider: SdkMeterProvider = SdkMeterProvider(
            resource=resource,
            metric_readers=[metric_reader],
            exemplar_filter=TraceBasedExemplarFilter(),
            views=_histogram_views(config.histogram_aggregation),
        )

        self._logger_provider = LoggerProvider(resource=resource)
        self._logger_provider.add_log_record_processor(
            BatchLogRecordProcessor(
                self._log_exporter,
                max_queue_size=config.log_batch.max_queue_size,
                schedule_delay_millis=_to_millis(config.log_batch.schedule_delay),
                max_export_batch_size=config.log_batch.max_export_batch_size,
                export_timeout_millis=_batch_timeout_millis(config.log_batch.export_timeout),
            )
        )

        observability_options: dict[str, Any] = {
            "capture_a2a_payloads": config.capture_a2a_payloads,
            "redact_sensitive_data": config.redact_sensitive_data,
            "tracer_provider": self._tracer_provider,
            "meter_provider": self._meter_provider,
            "logger_provider": self._logger_provider,
        }
        supported_options = inspect.signature(Observability).parameters
        self._observability = Observability(
            tracer=self._tracer_provider.get_tracer("a2at.observability"),
            meter=self._meter_provider.get_meter("a2at.observability"),
            logger=self._logger_provider.get_logger("a2at.observability"),
            catalog=self._catalog,
            enabled=self._enabled,
            **{name: value for name, value in observability_options.items() if name in supported_options},
        )

    def observe(self) -> Observability:
        """Return the signal recording facade associated with this SDK instance."""

        return self._observability

    @property
    def enabled(self) -> bool:
        return self._enabled.is_set()

    def is_enabled(self) -> bool:
        return self.enabled

    @property
    def tracer_provider(self) -> TracerProvider:
        """Low-level provider for third-party OpenTelemetry instrumentation."""

        return self._tracer_provider

    @property
    def meter_provider(self) -> SdkMeterProvider:
        return self._meter_provider

    @property
    def logger_provider(self) -> LoggerProvider:
        return self._logger_provider

    @property
    def providers(self) -> Mapping[str, Any]:
        """Immutable mapping of the trace, metric, and log providers owned by this SDK."""

        return MappingProxyType(
            {
                "trace": self._tracer_provider,
                "metric": self._meter_provider,
                "log": self._logger_provider,
            }
        )

    def get_tracer_provider(self) -> TracerProvider:
        return self._tracer_provider

    def get_meter_provider(self) -> SdkMeterProvider:
        return self._meter_provider

    def get_logger_provider(self) -> LoggerProvider:
        return self._logger_provider

    def set_enabled(self, value: bool) -> None:
        """Enable or disable creation of new telemetry records."""

        if not isinstance(value, bool):
            raise ValueError("enabled state must be a boolean")
        if value:
            self._enabled.set()
        else:
            self._enabled.clear()

    def runtime_status(self) -> Mapping[str, bool]:
        """Return a point-in-time snapshot of enabled, closed, and reconfiguring."""

        with self._state_lock:
            closed = self._closed
            reconfiguring = self._reconfiguring
        return MappingProxyType(
            {
                "enabled": self._enabled.is_set(),
                "closed": closed,
                "reconfiguring": reconfiguring,
            }
        )

    def signal_definition_versions(self) -> Mapping[str, str]:
        """Return immutable versions of the bundled a2at, agent, and workflow definitions."""

        return MappingProxyType(dict(self._catalog.versions))

    def diagnostic_summary(self) -> Mapping[str, str]:
        """Return the active non-secret export configuration and SDK version."""

        summary = dict(self._config.diagnostic_summary())
        provider_summary = self._provider_config.diagnostic_summary()
        for key in ("serviceNameSource", "metricIntervalSource", "histogramAggregationSource"):
            summary[key] = provider_summary[key]
        summary["sdkVersion"] = _sdk_version()
        return MappingProxyType(summary)

    def export_failure_counts(self) -> Mapping[str, int]:
        """Return cumulative failed export batches per signal; never reset by flush or updates."""

        with self._failure_lock:
            return MappingProxyType(dict(self._signal_failures))

    def flush(self, timeout: float = 10.0) -> bool:
        """Wait up to ``timeout`` seconds for pending telemetry and report failures.

        The trace, metric, and log providers are flushed concurrently on daemon
        threads. Returns False when the deadline expires before all providers
        finish, a provider flush fails, or an exporter has failed since the
        previous flush. ``SdkConfig.export_timeout`` sets the OTLP exporter
        request timeout; for traces and logs the SDK caps that timeout at the
        effective ``BatchConfig.export_timeout``. ``flush(timeout)`` itself is
        always a hard wait deadline.
        """

        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout < 0
        ):
            raise ValueError("timeout must be finite and non-negative")
        with self._flush_lock:
            previous_failures = self._reported_failures
            deadline = time.monotonic() + timeout
            providers = (self._tracer_provider, self._meter_provider, self._logger_provider)
            results = [False] * len(providers)
            threads: list[threading.Thread] = []
            for index, provider in enumerate(providers):
                remaining_ms = max(0.0, (deadline - time.monotonic()) * 1000.0)
                thread = threading.Thread(
                    target=_force_flush,
                    args=(provider, remaining_ms, results, index),
                    name=f"openan-observability-flush-{index}",
                    daemon=True,
                )
                thread.start()
                threads.append(thread)
            for thread in threads:
                thread.join(max(0.0, deadline - time.monotonic()))
            completed = not any(thread.is_alive() for thread in threads)
            with self._failure_lock:
                current_failures = self._export_failures
                self._reported_failures = current_failures
            return completed and all(results) and current_failures == previous_failures

    def force_flush(self, timeout: float = 10.0) -> bool:
        """Alias for :meth:`flush`."""

        return self.flush(timeout)

    def _drain_providers(self) -> bool:
        """Flush all providers without consulting or updating flush failure history."""

        results = []
        for provider in (self._tracer_provider, self._meter_provider, self._logger_provider):
            try:
                results.append(bool(provider.force_flush()))
            except Exception:
                results.append(False)
        return all(results)

    def update_exporters(self, config: SdkConfig) -> bool:
        """Replace OTLP exporters while retaining the active providers and instruments.

        Only endpoint, protocol, headers, export timeout, and TLS material may
        change. The current providers are drained with their normal
        ``force_flush`` semantics; earlier export failures and the ``flush``
        timeout do not reject an update. Returns False instead of raising for
        rejected or failed updates; each rejection is logged as
        ``Observation exporter update failed reason=<REASON>`` followed by an
        optional detail that never contains option values.
        """

        if not isinstance(config, SdkConfig):
            return self._reject_update("INVALID_CONFIG", 'the update must be an "SdkConfig"')
        with self._state_lock:
            if self._closed:
                return self._reject_update("SDK_CLOSED")
            if self._reconfiguring:
                return self._reject_update("UPDATE_IN_PROGRESS")
            self._reconfiguring = True
        replacement_config: ResolvedSdkConfig | None = None
        installed = False
        try:
            try:
                replacement_config = config.resolve()
            except Exception as error:
                return self._reject_update("INVALID_CONFIG", _diagnostic_message(error))
            changed = _changed_provider_settings(self._provider_config, replacement_config)
            if changed:
                return self._reject_update(
                    "PROVIDER_SETTINGS_CHANGED", "changed=" + ",".join(changed)
                )
            try:
                replacement = _build_exporters(replacement_config)
            except Exception as error:
                return self._reject_update("EXPORTER_INIT_FAILED", _diagnostic_message(error))
            if not self._drain_providers():
                _shutdown_exporters(replacement)
                return self._reject_update("FLUSH_FAILED")
            retired: list[bool] = []
            previous_config = self._config
            with self._state_lock:
                if not self._closed:
                    retired.append(self._span_exporter.replace(replacement[0]))
                    retired.append(self._metric_exporter.replace(replacement[1]))
                    retired.append(self._log_exporter.replace(replacement[2]))
                    self._config = replacement_config
                    installed = True
            if not installed:
                _shutdown_exporters(replacement)
                return self._reject_update("SDK_CLOSED")
            _discard_temporary_certificate(previous_config)
            if not all(retired):
                self._reject_update("EXPORTER_SHUTDOWN_FAILED")
            return all(retired)
        finally:
            if replacement_config is not None and not installed:
                _discard_temporary_certificate(replacement_config)
            with self._state_lock:
                self._reconfiguring = False

    @staticmethod
    def _reject_update(reason: str, detail: str | None = None) -> bool:
        """Reports a failed exporter update with a fixed reason and an optional detail."""

        message = f"Observation exporter update failed reason={reason}"
        if detail:
            message += f" {detail}"
        _LOG.warning(message)
        return False

    def close(self) -> None:
        """Close providers and release exporter resources. Repeated calls are safe."""

        with self._state_lock:
            if self._closed:
                return
            self._closed = True
        with self._close_lock:
            if self._providers_closed:
                return
            self._providers_closed = True
            for provider in (self._tracer_provider, self._meter_provider, self._logger_provider):
                try:
                    provider.shutdown()
                except Exception:
                    _LOG.warning("Observation provider shutdown failed")
            _discard_temporary_certificate(self._config)

    def __enter__(self) -> ObservabilitySdk:
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, traceback: Any) -> None:
        self.close()

    def _record_export_failure(self, signal: str) -> None:
        with self._failure_lock:
            self._export_failures += 1
            self._signal_failures[signal] += 1


def _instance_id(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    try:
        existing: Any = OTELResourceDetector().detect().attributes.get("service.instance.id")
    except Exception:
        existing = None
    if not isinstance(existing, str):
        existing = None
    attributes = env.get("OTEL_RESOURCE_ATTRIBUTES")
    if isinstance(attributes, str):
        for attribute in attributes.split(","):
            pair = attribute.split("=", 1)
            if len(pair) == 2 and pair[0].strip() == "service.instance.id":
                try:
                    existing = _decode_percent(pair[1].strip().replace("+", "%2B"), plus_as_space=False)
                except (UnicodeError, ValueError):
                    existing = None
    if existing is not None and existing.strip() and len(existing) <= 200:
        return existing
    return str(uuid.uuid4())


def _force_flush(provider: Any, timeout_millis: float, results: list[bool], index: int) -> None:
    try:
        results[index] = bool(provider.force_flush(timeout_millis=timeout_millis))
    except Exception:
        results[index] = False


def _to_millis(seconds: float) -> float:
    return seconds * 1000.0


def _batch_timeout_millis(seconds: float) -> float:
    if seconds <= 0:
        return _DEFAULT_BATCH_TIMEOUT_MILLIS
    return _to_millis(seconds)


def _exporter_timeout(seconds: float) -> float:
    if seconds == 0:
        return _NO_EXPORT_DEADLINE_SECONDS
    return seconds


def _effective_batch_exporter_timeout(export_timeout: float, batch_timeout: float) -> float:
    return min(_exporter_timeout(export_timeout), _batch_timeout_millis(batch_timeout) / 1000.0)


def _histogram_views(aggregation: str) -> list[View]:
    if aggregation == "base2_exponential_bucket_histogram":
        return [
            View(
                instrument_type=Histogram,
                aggregation=ExponentialBucketHistogramAggregation(),
            )
        ]
    return [
        View(
            instrument_type=Histogram,
            instrument_name=f"gen_ai.agent.a2at.{name}",
            aggregation=ExplicitBucketHistogramAggregation(_EXPLICIT_DURATION_BOUNDARIES),
        )
        for name in _EXPLICIT_DURATION_METRICS
    ]


def _sdk_version() -> str:
    try:
        version = importlib.metadata.version("openan-observability-sdk")
    except Exception:
        return "unknown"
    return version if isinstance(version, str) and version else "unknown"


def _changed_provider_settings(left: ResolvedSdkConfig, right: ResolvedSdkConfig) -> list[str]:
    """Lists the provider-fixed options that differ between two resolved configs."""

    changed = []
    for option in (
        "service_name",
        "metric_interval",
        "histogram_aggregation",
        "capture_a2a_payloads",
        "redact_sensitive_data",
    ):
        if getattr(left, option) != getattr(right, option):
            changed.append(option)
    for batch in ("span_batch", "log_batch"):
        left_batch = getattr(left, batch)
        right_batch = getattr(right, batch)
        for field in ("max_queue_size", "max_export_batch_size", "schedule_delay", "export_timeout"):
            if getattr(left_batch, field) != getattr(right_batch, field):
                changed.append(f"{batch}.{field}")
    return changed


def _diagnostic_message(error: BaseException) -> str:
    """Describes an exception for diagnostics; control characters are masked and long text is cut."""

    text = re.sub(r"[\x00-\x1f\x7f]", "? ", f"{type(error).__name__}: {error}").strip()
    if len(text) > 200:
        text = text[:199] + "…"
    return text


def _build_exporters(config: ResolvedSdkConfig) -> tuple[SpanExporter, MetricExporter, LogRecordExporter]:
    created: list[Any] = []
    metric_timeout = _exporter_timeout(config.export_timeout)
    span_timeout = _effective_batch_exporter_timeout(config.export_timeout, config.span_batch.export_timeout)
    log_timeout = _effective_batch_exporter_timeout(config.export_timeout, config.log_batch.export_timeout)
    try:
        if config.protocol == "grpc":
            import grpc
            from opentelemetry.exporter.otlp.proto.grpc.log_exporter import OTLPLogExporter
            from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter

            credentials = None
            if config.trusted_certificate_data is not None or config.client_certificate_data is not None:
                credentials = grpc.ssl_channel_credentials(
                    root_certificates=config.trusted_certificate_data,
                    private_key=config.client_private_key_data,
                    certificate_chain=config.client_certificate_data,
                )
            span = OTLPSpanExporter(
                endpoint=config.endpoint,
                headers=dict(config.headers),
                timeout=span_timeout,
                credentials=credentials,
            )
            created.append(span)
            metric = OTLPMetricExporter(
                endpoint=config.endpoint,
                headers=dict(config.headers),
                timeout=metric_timeout,
                credentials=credentials,
            )
            created.append(metric)
            logs = OTLPLogExporter(
                endpoint=config.endpoint,
                headers=dict(config.headers),
                timeout=log_timeout,
                credentials=credentials,
            )
            created.append(logs)
        else:
            from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            certificate_path = config.temporary_certificate or config.trusted_certificate
            common = {
                "certificate_file": str(certificate_path) if certificate_path else None,
                "client_key_file": str(config.client_private_key) if config.client_private_key else None,
                "client_certificate_file": str(config.client_certificate) if config.client_certificate else None,
                "headers": dict(config.headers),
            }
            span = OTLPSpanExporter(endpoint=f"{config.endpoint}/v1/traces", timeout=span_timeout, **common)
            created.append(span)
            metric = OTLPMetricExporter(endpoint=f"{config.endpoint}/v1/metrics", timeout=metric_timeout, **common)
            created.append(metric)
            logs = OTLPLogExporter(endpoint=f"{config.endpoint}/v1/logs", timeout=log_timeout, **common)
            created.append(logs)
        return span, metric, logs
    except Exception:
        _shutdown_exporters(tuple(created))
        raise


def _shutdown_exporters(exporters: Sequence[Any]) -> None:
    for exporter in exporters:
        try:
            exporter.shutdown()
        except Exception:
            _LOG.warning("OTLP exporter shutdown failed")


def _discard_temporary_certificate(config: ResolvedSdkConfig) -> None:
    path = config.temporary_certificate
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        _LOG.warning("Temporary OTLP certificate cleanup failed")


class _SwitchingSpanExporter(SpanExporter):
    def __init__(self, delegate: SpanExporter, failed: Any) -> None:
        self._delegate = delegate
        self._failed = failed
        self._lock = threading.RLock()

    def export(self, spans):
        with self._lock:
            delegate = self._delegate
        try:
            result = delegate.export(spans)
        except Exception:
            self._failed()
            raise
        if result != SpanExportResult.SUCCESS:
            self._failed()
        return result

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        with self._lock:
            delegate = self._delegate
        return delegate.force_flush(timeout_millis) if hasattr(delegate, "force_flush") else True

    def shutdown(self) -> None:
        with self._lock:
            delegate = self._delegate
        delegate.shutdown()

    def replace(self, replacement: SpanExporter) -> bool:
        with self._lock:
            previous = self._delegate
            self._delegate = replacement
        try:
            previous.shutdown()
            return True
        except Exception:
            _LOG.warning("OTLP exporter shutdown failed")
            return False


class _SwitchingMetricExporter(MetricExporter):
    def __init__(self, delegate: MetricExporter, failed: Any) -> None:
        super().__init__(
            preferred_temporality=getattr(delegate, "_preferred_temporality", None),
            preferred_aggregation=getattr(delegate, "_preferred_aggregation", None),
        )
        self._delegate = delegate
        self._failed = failed
        self._lock = threading.RLock()

    def get_aggregation_temporality(self, instrument_type):
        with self._lock:
            delegate = self._delegate
        return delegate.get_aggregation_temporality(instrument_type)

    def get_default_aggregation(self, instrument_type):
        with self._lock:
            delegate = self._delegate
        return delegate.get_default_aggregation(instrument_type)

    def export(self, metrics, timeout_millis: float = 10_000, **kwargs):
        with self._lock:
            delegate = self._delegate
        try:
            result = delegate.export(metrics, timeout_millis=timeout_millis, **kwargs)
        except Exception:
            self._failed()
            raise
        if result != MetricExportResult.SUCCESS:
            self._failed()
        return result

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        with self._lock:
            delegate = self._delegate
        return delegate.force_flush(timeout_millis) if hasattr(delegate, "force_flush") else True

    def shutdown(self, timeout_millis: int = 30_000, **kwargs) -> None:
        with self._lock:
            delegate = self._delegate
        try:
            delegate.shutdown(timeout_millis=timeout_millis, **kwargs)
        except TypeError:
            delegate.shutdown()

    def replace(self, replacement: MetricExporter) -> bool:
        with self._lock:
            previous = self._delegate
            self._delegate = replacement
        try:
            previous.shutdown()
            return True
        except Exception:
            _LOG.warning("OTLP exporter shutdown failed")
            return False


class _SwitchingLogExporter(LogRecordExporter):
    def __init__(self, delegate: LogRecordExporter, failed: Any) -> None:
        self._delegate = delegate
        self._failed = failed
        self._lock = threading.RLock()

    def export(self, batch):
        with self._lock:
            delegate = self._delegate
        try:
            result = delegate.export(batch)
        except Exception:
            self._failed()
            raise
        if result != LogRecordExportResult.SUCCESS:
            self._failed()
        return result

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        with self._lock:
            delegate = self._delegate
        return delegate.force_flush(timeout_millis) if hasattr(delegate, "force_flush") else True

    def shutdown(self, timeout_millis: int = 30_000, **kwargs) -> None:
        with self._lock:
            delegate = self._delegate
        try:
            delegate.shutdown(timeout_millis=timeout_millis, **kwargs)
        except TypeError:
            delegate.shutdown()

    def replace(self, replacement: LogRecordExporter) -> bool:
        with self._lock:
            previous = self._delegate
            self._delegate = replacement
        try:
            previous.shutdown()
            return True
        except Exception:
            _LOG.warning("OTLP exporter shutdown failed")
            return False
