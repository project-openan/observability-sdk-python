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

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from openan_observability_sdk import ObservationSpan


@dataclass
class A2AEnrichmentOptions:
    """Optional application callbacks for A2A enrichment.

    Both callbacks are synchronous and run on the protocol call path. Their
    exceptions are logged and swallowed so an A2A call never fails because of
    observability.

    Attributes:
        attribute_provider: Called as ``(operation, request, side)`` while the
            official plugin's span is current when using ``create_a2a_plugin``.
            With the wrapper classes it is called before the wrapper's main
            span is started. ``request`` is the A2A protocol request payload,
            ``side`` is ``"client"`` or ``"server"``. Return SDK-defined
            attributes to merge over the protocol attributes; return ``None``
            or an invalid mapping to keep the protocol attributes.
        response_observer: Called as ``(operation, request, response, span)``
            with protocol payloads and the enrichment span. For unary client
            success it receives the borrowed official span (plugin path) or the
            wrapper's main span. For stream events it receives the ``-event``
            child span. For a stream end it receives the ``-end`` child span
            and the last stream event. It is not called for unary failures. The
            callback must not end the span it receives.
    """

    attribute_provider: Callable[[str, Any, str], Mapping[str, Any] | None] | None = None
    response_observer: Callable[[str, Any, Any, ObservationSpan], None] | None = None
