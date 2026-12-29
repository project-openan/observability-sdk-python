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

import logging
import math
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from threading import Event
from types import MappingProxyType
from typing import Any

from opentelemetry._logs import Logger
from opentelemetry._logs.severity import SeverityNumber
from opentelemetry.context import Context, get_current
from opentelemetry.metrics import Meter
from opentelemetry.trace import SpanKind as OtelSpanKind
from opentelemetry.trace import Tracer, set_span_in_context

from openan_observability_sdk._attributes import (
    A2AT_PREFIX,
    attribute_name,
    clean,
    clean_payload,
    convert_general_log_attributes,
    remove_a2a_payloads,
    select_extension,
    short_name,
    validate_attributes,
)
from openan_observability_sdk._validation import (
    INVALID_ARGUMENT,
    INVALID_EXTENSION,
    INVALID_KIND,
    INVALID_VALUE,
    MISSING_REQUIRED_ATTRIBUTE,
    UNKNOWN_SIGNAL,
    ValidationFailure,
    detail,
    reason_of,
)
from openan_observability_sdk.definitions import (
    MetricDefinition,
    SignalCatalog,
    SignalDefinition,
    span_definition,
)
from openan_observability_sdk.enums import LogSeverity, SignalKind
from openan_observability_sdk.span import ObservationSpan

_DIAGNOSTICS = logging.getLogger("openan_observability_sdk")
_SEVERITY_NUMBERS = {
    LogSeverity.TRACE: SeverityNumber.TRACE,
    LogSeverity.DEBUG: SeverityNumber.DEBUG,
    LogSeverity.INFO: SeverityNumber.INFO,
    LogSeverity.WARN: SeverityNumber.WARN,
    LogSeverity.ERROR: SeverityNumber.ERROR,
    LogSeverity.FATAL: SeverityNumber.FATAL,
}
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class Observability:
    """Records configured A2A-T, workflow, and agent signals."""

    def __init__(
        self,
        tracer: Tracer,
        meter: Meter,
        logger: Logger,
        catalog: SignalCatalog,
        enabled: Event,
        *,
        capture_a2a_payloads: bool = True,
        redact_sensitive_data: bool = False,
        tracer_provider: Any = None,
        meter_provider: Any = None,
        logger_provider: Any = None,
    ) -> None:
        self._tracer = tracer
        self._meter = meter
        self._logger = logger
        self._catalog = catalog
        self._enabled = enabled
        self._capture_a2a_payloads = bool(capture_a2a_payloads)
        self._redact_sensitive_data = bool(redact_sensitive_data)
        self._tracer_provider = tracer_provider
        self._meter_provider = meter_provider
        self._logger_provider = logger_provider
        self._histograms: dict[str, Any] = {}
        self._counters: dict[str, Any] = {}
        for definition in catalog.metrics.values():
            if definition.histogram:
                self._histograms[definition.name] = meter.create_histogram(definition.name, unit=definition.unit)
            else:
                self._counters[definition.name] = meter.create_counter(definition.name, unit=definition.unit)

    @property
    def enabled(self) -> bool:
        """Whether the facade currently records new signals."""

        return self._enabled.is_set()

    def is_enabled(self) -> bool:
        return self.enabled

    @property
    def providers(self) -> Mapping[str, Any]:
        """Optional low-level providers passed by the owning SDK instance."""

        return MappingProxyType(
            {
                "trace": self._tracer_provider,
                "metric": self._meter_provider,
                "log": self._logger_provider,
            }
        )

    def get_tracer_provider(self) -> Any:
        return self._tracer_provider

    def get_meter_provider(self) -> Any:
        return self._meter_provider

    def get_logger_provider(self) -> Any:
        return self._logger_provider

    def enrich_a2a_span(self, span: Any, name: str, attributes: Mapping[str, Any] | None) -> bool:
        """Add configured A2A attributes to an existing recording span.

        The caller owns the span lifecycle. This method never creates or ends a
        span and does not require mandatory attributes to be present.
        """

        if (
            not self._enabled.is_set()
            or span is None
            or not _is_recording(span)
            or not isinstance(name, str)
            or name not in self._catalog.a2a.trace_names
        ):
            return False
        try:
            if not isinstance(attributes, Mapping):
                raise ValidationFailure(INVALID_ARGUMENT)
            extension = select_extension(attributes, self._catalog.spans, self._catalog)
            definition = span_definition(name, extension, self._catalog)
            converted = validate_attributes(
                attributes,
                "S",
                definition,
                self._catalog,
                require_fields=False,
                redact=self._redact_sensitive_data,
            )
            converted = remove_a2a_payloads(converted, self._capture_a2a_payloads)
            span.set_attributes(converted)
            return True
        except Exception as error:
            _DIAGNOSTICS.warning(
                "Observation A2A span attributes rejected reason=%s%s", reason_of(error), detail(error, name)
            )
            return False

    def borrow_a2a_span(
        self, span: Any, name: str, attributes: Mapping[str, Any] | None
    ) -> ObservationSpan | None:
        """Borrow an existing recording A2A span as an ``ObservationSpan``.

        Closing the returned handle never ends the underlying span.
        """

        if (
            not self._enabled.is_set()
            or span is None
            or not _is_recording(span)
            or not isinstance(name, str)
            or name not in self._catalog.a2a.trace_names
        ):
            return None
        try:
            extension = select_extension(attributes, self._catalog.spans, self._catalog)
            definition = span_definition(name, extension, self._catalog)
        except Exception as error:
            _DIAGNOSTICS.warning(
                "Observation A2A span handle rejected reason=%s%s", reason_of(error), detail(error, name)
            )
            return None
        context = set_span_in_context(span, get_current())
        return ObservationSpan(
            span,
            context,
            definition,
            self._catalog,
            self._capture_a2a_payloads,
            self._redact_sensitive_data,
            owned=False,
        )

    def trace(
        self,
        name: str,
        kind: SignalKind | str,
        attributes: Mapping[str, Any] | None = None,
        parent: ObservationSpan | None = None,
    ) -> ObservationSpan:
        """Start a span. Rejected signals return a safe no-op handle.

        Streaming and subscription event/end spans are ordinary children of the
        supplied parent or the current context. With no valid context they
        naturally become root spans.
        """

        if not self._enabled.is_set():
            return self._noop()
        try:
            if not isinstance(name, str) or not name:
                raise ValidationFailure(UNKNOWN_SIGNAL)
            if attributes is None:
                attrs: Mapping[str, Any] = {}
            elif isinstance(attributes, Mapping):
                attrs = attributes
            else:
                raise ValidationFailure(INVALID_ARGUMENT)
            if parent is not None and not isinstance(parent, ObservationSpan):
                raise ValidationFailure(INVALID_ARGUMENT)
            a2a = self._catalog.a2a
            if name in a2a.trace_names:
                span_kind = _span_kind(kind)
                client_only = name in a2a.client_only_traces
                server_only = name in a2a.server_only_traces
                if (
                    (client_only and span_kind != OtelSpanKind.CLIENT)
                    or (server_only and span_kind != OtelSpanKind.SERVER)
                    or (
                        not client_only
                        and not server_only
                        and span_kind not in {OtelSpanKind.CLIENT, OtelSpanKind.SERVER}
                    )
                ):
                    raise ValidationFailure(INVALID_KIND)
                extension = select_extension(attrs, self._catalog.spans, self._catalog)
                definition = span_definition(name, extension, self._catalog)
            else:
                definition = self._catalog.named_trace(name)
                if definition is None:
                    raise ValidationFailure(UNKNOWN_SIGNAL)
                span_kind = _span_kind(kind)
                if span_kind != OtelSpanKind.INTERNAL:
                    raise ValidationFailure(INVALID_KIND)
            converted = validate_attributes(
                attrs,
                "S",
                definition,
                self._catalog,
                require_fields=True,
                redact=self._redact_sensitive_data,
            )
            converted = remove_a2a_payloads(converted, self._capture_a2a_payloads)
            parent_context = parent.context if parent is not None else get_current()
            span = self._tracer.start_span(name, context=parent_context, kind=span_kind, attributes=converted)
            return ObservationSpan(
                span,
                set_span_in_context(span, parent_context),
                definition,
                self._catalog,
                self._capture_a2a_payloads,
                self._redact_sensitive_data,
                owned=True,
            )
        except Exception as error:
            self._reject("trace", error, name)
            return self._noop()

    def metric(
        self,
        metric_id: str,
        value: int | float,
        attributes: Mapping[str, Any] | None = None,
        *,
        span: ObservationSpan | None = None,
    ) -> None:
        """Record a metric sample, optionally associating it with an explicit span."""

        if not self._enabled.is_set():
            return
        try:
            if not isinstance(metric_id, str) or not metric_id or value is None:
                raise ValidationFailure(INVALID_ARGUMENT)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValidationFailure(INVALID_ARGUMENT)
            if span is not None and not isinstance(span, ObservationSpan):
                raise ValidationFailure(INVALID_ARGUMENT)
            name = short_name(metric_id, self._catalog)
            definition = self._catalog.metrics.get(name)
            if definition is None or (metric_id.startswith(A2AT_PREFIX) and definition.a2a):
                raise ValidationFailure(UNKNOWN_SIGNAL)
            if isinstance(value, int) and (value < 0 or value > 2**63 - 1):
                raise ValidationFailure(INVALID_ARGUMENT)
            number = float(value)
            if not math.isfinite(number) or math.copysign(1.0, number) < 0:
                raise ValidationFailure(INVALID_ARGUMENT)
            if definition.integer and not isinstance(value, int):
                raise ValidationFailure(INVALID_ARGUMENT)
            attrs = {} if attributes is None else attributes
            if not isinstance(attrs, Mapping):
                raise ValidationFailure(INVALID_ARGUMENT)
            converted = validate_attributes(
                attrs,
                "M",
                None,
                self._catalog,
                allowed=definition.allowed,
                redact=self._redact_sensitive_data,
            )
            if definition.a2a:
                operation_key = attribute_name("operation.name", self._catalog)
                if operation_key not in converted:
                    raise ValidationFailure(MISSING_REQUIRED_ATTRIBUTE, "operation.name")
                converted["gen_ai.system"] = "a2a"
            else:
                for required in definition.required:
                    required_value = converted.get(attribute_name(required, self._catalog))
                    if required_value is None or (
                        isinstance(required_value, str) and not required_value.strip()
                    ):
                        raise ValidationFailure(MISSING_REQUIRED_ATTRIBUTE, required)
            metric_context = span.context if span is not None else get_current()
            if definition.histogram:
                self._histograms[definition.name].record(number, attributes=converted, context=metric_context)
            else:
                self._counters[definition.name].add(int(value), attributes=converted, context=metric_context)
        except Exception as error:
            self._reject("metric", error, metric_id)

    def log(
        self,
        name: str,
        severity: LogSeverity | str,
        body: str,
        attributes: Mapping[str, Any] | None = None,
        *,
        span: ObservationSpan | None = None,
        context: Context | None = None,
    ) -> None:
        """Emit a structured log record associated with a span or context."""

        if not self._enabled.is_set():
            return
        try:
            if not isinstance(name, str) or not name or not isinstance(body, str):
                raise ValidationFailure(INVALID_ARGUMENT)
            if span is not None and context is not None:
                raise ValidationFailure(INVALID_ARGUMENT)
            if span is not None and not isinstance(span, ObservationSpan):
                raise ValidationFailure(INVALID_ARGUMENT)
            normalized_severity = _severity(severity)
            attrs = {} if attributes is None else attributes
            if not isinstance(attrs, Mapping):
                raise ValidationFailure(INVALID_ARGUMENT)
            if name == self._catalog.message_log:
                definition = select_extension(attrs, self._catalog.logs, self._catalog)
                if definition is None:
                    raise ValidationFailure(INVALID_EXTENSION)
            else:
                definition = self._catalog.named_log(name)
                if definition is None:
                    raise ValidationFailure(UNKNOWN_SIGNAL)
            converted = validate_attributes(
                attrs,
                "L",
                definition,
                self._catalog,
                require_fields=True,
                redact=self._redact_sensitive_data,
            )
            converted = remove_a2a_payloads(converted, self._capture_a2a_payloads)
            if span is not None:
                log_context = span.context
            elif context is not None:
                log_context = context
            else:
                log_context = get_current()
            if name == self._catalog.message_log:
                log_body = (
                    "[REDACTED]"
                    if not self._capture_a2a_payloads
                    else clean_payload(body, self._redact_sensitive_data)
                )
            else:
                log_body = clean(body, self._redact_sensitive_data)
            self._logger.emit(
                event_name=name,
                timestamp=time.time_ns(),
                severity_number=_SEVERITY_NUMBERS[normalized_severity],
                severity_text=normalized_severity.value,
                body=log_body,
                attributes=converted,
                context=log_context,
            )
        except Exception as error:
            self._reject("log", error, name)

    def log_record(
        self,
        severity: LogSeverity | str,
        body: str,
        attributes: Mapping[str, Any] | None = None,
        *,
        event_name: str | None = None,
        timestamp: datetime | int | None = None,
        exception: BaseException | None = None,
        context: Context | None = None,
    ) -> None:
        """Emit a general OpenTelemetry log record without a structured schema."""

        if not self._enabled.is_set():
            return
        try:
            if not isinstance(body, str):
                raise ValidationFailure(INVALID_ARGUMENT)
            if event_name is not None and not isinstance(event_name, str):
                raise ValidationFailure(INVALID_ARGUMENT)
            if exception is not None and not isinstance(exception, BaseException):
                raise ValidationFailure(INVALID_ARGUMENT)
            if context is not None and not isinstance(context, Context):
                raise ValidationFailure(INVALID_ARGUMENT)
            normalized_severity = _severity(severity)
            timestamp_ns = _timestamp_ns(timestamp)
            if timestamp_ns is None:
                timestamp_ns = time.time_ns()
            converted = convert_general_log_attributes(attributes, self._redact_sensitive_data)
            if exception is not None:
                type_name = f"{type(exception).__module__}.{type(exception).__qualname__}"
                message = str(exception)
                text = f"{type_name}: {message}" if message else type_name
                converted["exception.type"] = type_name
                converted["exception.message"] = clean(text, self._redact_sensitive_data)
            cleaned_event_name = None
            if event_name is not None and event_name.strip():
                cleaned_event_name = clean(event_name, self._redact_sensitive_data)
            self._logger.emit(
                event_name=cleaned_event_name,
                timestamp=timestamp_ns,
                context=get_current() if context is None else context,
                severity_number=_SEVERITY_NUMBERS[normalized_severity],
                severity_text=normalized_severity.value,
                body=clean(body, self._redact_sensitive_data),
                attributes=converted,
            )
        except Exception as error:
            self._reject("general_log", error)

    def _reject(self, signal: str, error: BaseException, name: object = None) -> None:
        _DIAGNOSTICS.warning(
            "Observation %s rejected reason=%s%s", signal, reason_of(error), detail(error, name)
        )

    def _noop(self) -> ObservationSpan:
        return ObservationSpan(None, Context(), None, self._catalog)


def _is_recording(span: Any) -> bool:
    is_recording = getattr(span, "is_recording", None)
    return bool(callable(is_recording) and is_recording())


def _span_kind(value: SignalKind | str) -> OtelSpanKind:
    if isinstance(value, SignalKind):
        name = value.value
    elif isinstance(value, str):
        name = value.upper()
    else:
        raise ValidationFailure(INVALID_KIND)
    try:
        return OtelSpanKind[name]
    except KeyError as error:
        raise ValidationFailure(INVALID_KIND) from error


def _severity(value: LogSeverity | str) -> LogSeverity:
    if isinstance(value, LogSeverity):
        return value
    if isinstance(value, str):
        try:
            return LogSeverity(value.upper())
        except ValueError as error:
            raise ValidationFailure(INVALID_ARGUMENT) from error
    raise ValidationFailure(INVALID_ARGUMENT)


def _timestamp_ns(value: datetime | int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValidationFailure(INVALID_ARGUMENT)
    if isinstance(value, int):
        if value < 0:
            raise ValidationFailure(INVALID_VALUE)
        return value
    if isinstance(value, datetime):
        if value.tzinfo is None:
            utc_value = value.replace(tzinfo=timezone.utc)
        else:
            utc_value = value.astimezone(timezone.utc)
        delta = utc_value - _EPOCH
        nanoseconds = (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000
        if nanoseconds < 0:
            raise ValidationFailure(INVALID_VALUE)
        return nanoseconds
    raise ValidationFailure(INVALID_ARGUMENT)


# Re-exported for type checkers and callers that only need the metric definition type.
__all__ = ["MetricDefinition", "Observability", "SignalDefinition"]
