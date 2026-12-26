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

"""Bridge Python standard-library ``logging`` records into OpenAN logs.

The Java SDK ships a Log4j2 appender with the same semantics. This module
provides the standard-library equivalent: :class:`OpenanLoggingHandler` is an
opt-in ``logging.Handler`` that forwards selected records to an
:class:`~openan_observability_sdk.observability.Observability` facade, either
as structured events (``observe.log``) or as general records
(``observe.log_record``).
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from opentelemetry.context import Context, get_current
from opentelemetry.trace import (
    NonRecordingSpan,
    SpanContext,
    TraceFlags,
    get_current_span,
    set_span_in_context,
)

from openan_observability_sdk.enums import LogSeverity
from openan_observability_sdk.observability import Observability

#: ``LogRecord`` attribute that opts a record in to a marker-filtered handler.
#:
#: Pass it through ``logging``'s ``extra`` mapping, for example
#: ``logger.info("...", extra={OPENAN_MARKER_ATTRIBUTE: "audit"})``. The
#: attribute is consumed by the handler and never exported as a log attribute.
OPENAN_MARKER_ATTRIBUTE = "openan_marker"

__all__ = ["OPENAN_MARKER_ATTRIBUTE", "OpenanLoggingHandler"]

_TRACE_ID_PATTERN = re.compile(r"^[0-9a-fA-F]{32}$")
_SPAN_ID_PATTERN = re.compile(r"^[0-9a-fA-F]{16}$")

# Standard LogRecord fields are never exported as attributes. The explicit set
# keeps the behavior stable across Python versions; the union with a probe
# record picks up fields added by the running interpreter (for example
# ``taskName`` on Python 3.12+).
_STANDARD_LOG_RECORD_FIELDS = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "taskName",
        "message",
        "asctime",
    }
) | frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__)

_INTERNAL_LOG_RECORD_FIELDS = frozenset({OPENAN_MARKER_ATTRIBUTE})


def _severity(levelno: int) -> LogSeverity:
    """Map a ``logging`` level number to an OpenAN log severity."""
    if levelno >= logging.CRITICAL:
        return LogSeverity.FATAL
    if levelno >= logging.ERROR:
        return LogSeverity.ERROR
    if levelno >= logging.WARNING:
        return LogSeverity.WARN
    if levelno >= logging.INFO:
        return LogSeverity.INFO
    if levelno >= logging.DEBUG:
        return LogSeverity.DEBUG
    return LogSeverity.TRACE


def _exception_of(record: logging.LogRecord) -> BaseException | None:
    """Return the exception carried by ``record.exc_info``, if any."""
    exc_info = getattr(record, "exc_info", None)
    if isinstance(exc_info, BaseException):
        return exc_info
    if (
        isinstance(exc_info, tuple)
        and len(exc_info) == 3
        and isinstance(exc_info[1], BaseException)
    ):
        return exc_info[1]
    return None


def _remote_context(trace_id: Any, span_id: Any) -> Context | None:
    """Build a remote sampled context from W3C hex ids, or return ``None``."""
    if not isinstance(trace_id, str) or not isinstance(span_id, str):
        return None
    if _TRACE_ID_PATTERN.fullmatch(trace_id) is None:
        return None
    if _SPAN_ID_PATTERN.fullmatch(span_id) is None:
        return None
    trace_value = int(trace_id, 16)
    span_value = int(span_id, 16)
    if trace_value == 0 or span_value == 0:
        return None
    span_context = SpanContext(
        trace_id=trace_value,
        span_id=span_value,
        is_remote=True,
        trace_flags=TraceFlags(TraceFlags.SAMPLED),
    )
    if not span_context.is_valid:
        return None
    return set_span_in_context(NonRecordingSpan(span_context))


def _current_span_is_valid() -> bool:
    return get_current_span().get_span_context().is_valid


class OpenanLoggingHandler(logging.Handler):
    """Forward selected standard-library log records to OpenAN.

    The handler is opt-in: attach it to a dedicated logger, or to a logger
    hierarchy whose records should be exported. When ``marker`` is set, only
    records carrying a matching marker are exported; when it is ``None`` every
    record that reaches the handler is exported.

    Args:
        observe: The :class:`Observability` facade used for export. Must be
            an instance of :class:`Observability`.
        event_name: Event name passed to ``observe.log`` (structured mode) or
            ``observe.log_record`` (general mode). Must be non-blank.
        marker: Optional marker value. A record opts in with
            ``extra={OPENAN_MARKER_ATTRIBUTE: "value"}``; a list, tuple, or
            set of markers is also accepted. When ``None``, no marker filter
            is applied. Marker values are never exported as attributes.
        general: When ``False`` (default) records are exported through
            ``observe.log`` as structured events without timestamp or
            exception. When ``True`` records are exported through
            ``observe.log_record`` with the record timestamp, event name, and
            exception. General mode accepts arbitrary string attribute keys;
            structured mode validates attributes against the signal catalog,
            so supply the required fields through ``attributes`` or
            ``extra``.
        attributes: Optional static attributes merged into every exported
            record. Record fields take precedence over static values. The
            ``traceId`` and ``spanId`` keys are always consumed for context
            propagation and removed from the exported attributes. The
            internal marker key is never exported, even if supplied here.

    Notes:
        * Standard ``LogRecord`` fields (``msg``, ``args``, ``levelname``,
          ``name``, ``pathname``, ``lineno``, ``exc_info``, ``created``, and
          so on) are never exported as attributes. Custom fields supplied
          through ``extra`` are exported, including dotted keys.
        * Severity mapping: ``CRITICAL`` and above map to ``FATAL``,
          ``ERROR`` to ``ERROR``, ``WARNING`` to ``WARN``, ``INFO`` to
          ``INFO``, ``DEBUG`` to ``DEBUG``, and lower custom levels to
          ``TRACE``.
        * When both ``traceId`` and ``spanId`` are valid non-zero W3C hex
          values (32 and 16 digits), a remote sampled span context is built
          from them. Structured mode uses that context when present and the
          current context otherwise. General mode prefers the current context
          when the current span is valid, and otherwise uses the remote
          context when present.
        * Export failures are reported through ``logging.Handler.handleError``
          and never propagate to the logging call. A record rejected by the
          SDK's validation is dropped by the SDK and does not raise either.
        * ``close()`` detaches the handler from ``logging`` only; it never
          flushes or closes the SDK. Close the application in this order:
          remove/close handlers first, then flush and close
          :class:`ObservabilitySdk`.
    """

    def __init__(
        self,
        observe: Observability,
        *,
        event_name: str,
        marker: str | None = None,
        general: bool = False,
        attributes: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__()
        if not isinstance(observe, Observability):
            raise TypeError("observe must be an Observability facade")
        if not isinstance(event_name, str) or not event_name.strip():
            raise ValueError("event_name must be a non-blank string")
        if marker is not None and (
            not isinstance(marker, str) or not marker.strip()
        ):
            raise ValueError("marker must be None or a non-blank string")
        if attributes is not None and not isinstance(attributes, Mapping):
            raise TypeError("attributes must be a mapping or None")
        self._observe = observe
        self._event_name = event_name
        self._marker = marker
        self._general = bool(general)
        self._attributes = dict(attributes) if attributes is not None else {}
        self._state = threading.local()
        self._closed = False

    def close(self) -> None:
        """Stop exporting records and detach from ``logging``.

        This does not touch the SDK: the caller remains responsible for
        flushing and closing :class:`ObservabilitySdk`.
        """
        self._closed = True
        super().close()

    def emit(self, record: logging.LogRecord) -> None:
        """Export ``record`` when it is selected; never raise to the caller."""
        if self._closed:
            return
        if getattr(self._state, "emitting", False):
            # A diagnostic emitted while exporting (for example an SDK
            # rejection warning) must not re-enter this handler.
            return
        self._state.emitting = True
        try:
            if not self._marker_matches(record):
                return
            self._export(record)
        except Exception:  # noqa: BLE001 - logging handlers must not propagate
            self.handleError(record)
        finally:
            self._state.emitting = False

    def _marker_matches(self, record: logging.LogRecord) -> bool:
        if self._marker is None:
            return True
        value = record.__dict__.get(OPENAN_MARKER_ATTRIBUTE)
        if isinstance(value, str):
            return value == self._marker
        if isinstance(value, (list, tuple, set, frozenset)):
            return self._marker in value
        return False

    def _collect_attributes(self, record: logging.LogRecord) -> dict[str, Any]:
        attributes: dict[str, Any] = {
            key: value for key, value in self._attributes.items() if key not in _INTERNAL_LOG_RECORD_FIELDS
        }
        for key, value in record.__dict__.items():
            if key in _STANDARD_LOG_RECORD_FIELDS:
                continue
            if key in _INTERNAL_LOG_RECORD_FIELDS:
                continue
            attributes[key] = value
        return attributes

    def _export(self, record: logging.LogRecord) -> None:
        attributes = self._collect_attributes(record)
        trace_id = attributes.pop("traceId", None)
        span_id = attributes.pop("spanId", None)
        remote_context = _remote_context(trace_id, span_id)
        message = record.getMessage()
        severity = _severity(record.levelno)
        current_context = get_current()
        if self._general:
            if _current_span_is_valid():
                context = current_context
            else:
                context = remote_context or current_context
            self._observe.log_record(
                severity,
                message,
                attributes,
                event_name=self._event_name,
                timestamp=datetime.fromtimestamp(record.created, timezone.utc),
                exception=_exception_of(record),
                context=context,
            )
            return
        self._observe.log(
            self._event_name,
            severity,
            message,
            attributes,
            context=remote_context or current_context,
        )
