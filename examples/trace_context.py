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

"""Propagate W3C trace context across a client/server boundary.

The client injects ``traceparent``/``tracestate`` into a carrier. The server
extracts them into a fresh root context and runs its callback inside it, so
the server span becomes a child of the client span. See
``examples/task_t_http.py`` for the same pattern over a real HTTP request.

Run against the default local OTLP endpoint, or configure
``OTEL_EXPORTER_OTLP_*`` environment variables before starting the example:

    python examples/trace_context.py
"""

from openan_observability_sdk import (
    ObservabilitySdk,
    SdkConfig,
    SignalKind,
    TraceContextPropagation,
)


def main() -> int:
    config = SdkConfig(service_name="trace-context-example")
    with ObservabilitySdk.start(config) as sdk:
        observe = sdk.observe()

        headers: dict[str, str] = {}
        with observe.trace(
            "SendMessage",
            SignalKind.CLIENT,
            {"operation.name": "SendMessage"},
        ) as client:
            with client.make_current():
                TraceContextPropagation.inject(headers)
            client.ok()
        print(f"injected traceparent={headers.get('traceparent', '<none>')}")

        def handle_request() -> None:
            with observe.trace(
                "SendMessage",
                SignalKind.SERVER,
                {"operation.name": "SendMessage"},
            ) as server:
                server.ok()

        # run_with_extracted starts from a fresh root context, so a parent span
        # that happens to be active in the caller is not inherited.
        TraceContextPropagation.run_with_extracted(headers, handle_request)

        if not sdk.flush(timeout=10):
            raise RuntimeError("OTLP flush failed or timed out")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
