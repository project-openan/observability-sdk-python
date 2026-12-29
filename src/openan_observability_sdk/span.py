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
from contextlib import contextmanager
from threading import Lock
from typing import Any, Iterator, Mapping

from opentelemetry.context import Context, attach, detach, get_current
from opentelemetry.trace import Span, SpanContext, Status, StatusCode

from openan_observability_sdk._attributes import clean, remove_a2a_payloads, validate_attributes
from openan_observability_sdk._validation import detail, reason_of
from openan_observability_sdk.definitions import SignalCatalog, SignalDefinition

_DIAGNOSTICS = logging.getLogger("openan_observability_sdk")
_UNSET = object()


class ObservationSpan:
    """Handle for a span created by :class:`Observability`."""

    def __init__(
        self,
        span: Span | None,
        context: Context,
        definition: SignalDefinition | None,
        catalog: SignalCatalog,
        capture_a2a_payloads: bool = True,
        redact_sensitive_data: bool = False,
        owned: bool = True,
    ) -> None:
        self._span = span
        self._context = context
        self._definition = definition
        self._catalog = catalog
        self._capture_a2a_payloads = capture_a2a_payloads
        self._redact_sensitive_data = redact_sensitive_data
        self._owned = owned
        self._ended = False
        self._lock = Lock()

    @property
    def context(self) -> Context:
        """OpenTelemetry context containing this span; no-op handles follow the current context."""

        if self._definition is None:
            return get_current()
        return self._context

    @property
    def valid(self) -> bool:
        return self._span is not None

    @property
    def span_context(self) -> SpanContext | None:
        return self._span.get_span_context() if self._span is not None else None

    def attributes(self, attributes: Mapping[str, Any]) -> None:
        """Add attributes permitted by this span's signal definition. Invalid input is discarded."""

        if self._span is None or self._definition is None:
            return
        try:
            converted = validate_attributes(
                attributes,
                "S",
                self._definition,
                self._catalog,
                require_fields=False,
                redact=self._redact_sensitive_data,
            )
            converted = remove_a2a_payloads(converted, self._capture_a2a_payloads)
            self._span.set_attributes(converted)
        except Exception as error:
            _DIAGNOSTICS.warning(
                "Observation span attributes rejected reason=%s%s", reason_of(error), detail(error)
            )

    def ok(self) -> None:
        if self._span is not None:
            self._span.set_status(Status(StatusCode.OK))

    def error(self, error: BaseException | None = _UNSET) -> None:
        """Mark the span failed, optionally adding an ``exception`` event without a stack trace.

        Calling without an argument only sets ERROR status. Passing ``None`` is
        rejected; pass a ``BaseException`` to add the event attributes.
        """

        if error is _UNSET:
            if self._span is not None:
                self._span.set_status(Status(StatusCode.ERROR))
            return
        if error is None:
            raise ValueError("error is required")
        if not isinstance(error, BaseException):
            raise TypeError("error must be a BaseException")
        if self._span is None:
            return
        event_attributes: dict[str, Any] = {
            "exception.type": f"{type(error).__module__}.{type(error).__qualname__}"
        }
        message = str(error)
        if message:
            event_attributes["exception.message"] = clean(message, self._redact_sensitive_data)
        self._span.add_event("exception", attributes=event_attributes)
        self._span.set_status(Status(StatusCode.ERROR))

    @contextmanager
    def make_current(self) -> Iterator[ObservationSpan]:
        """Make this span's context current for the duration of a ``with`` block."""

        token = attach(self.context)
        try:
            yield self
        finally:
            detach(token)

    def close(self) -> None:
        """End an owned span once. Closing a borrowed or no-op handle does nothing."""

        if self._span is None or not self._owned:
            return
        with self._lock:
            if self._ended:
                return
            self._ended = True
        self._span.end()

    def end(self) -> None:
        self.close()

    def __enter__(self) -> ObservationSpan:
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, traceback: Any) -> None:
        if exc is not None:
            self.error(exc)
        self.close()
