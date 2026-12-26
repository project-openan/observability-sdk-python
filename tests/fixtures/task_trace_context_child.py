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

import json
import sys

from opentelemetry import trace
from opentelemetry.context import attach, detach
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import get_current_span

from openan_observability_sdk import TaskTraceContext, TraceContextPropagation


def _ids(span_context: trace.SpanContext) -> dict[str, str]:
    return {
        "trace_id": f"{span_context.trace_id:032x}",
        "span_id": f"{span_context.span_id:016x}",
    }


def main() -> None:
    record = json.loads(sys.stdin.read())
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    try:
        tracer = provider.get_tracer("task-trace-context-child")
        initial_active = get_current_span().get_span_context().is_valid
        saved = TaskTraceContext.from_headers(record)
        if saved is None:
            raise RuntimeError("child process could not restore the durable carrier")
        restored = saved.restore()
        remote = get_current_span(restored).get_span_context()

        worker_span = tracer.start_span("worker-span")
        token = attach(trace.set_span_in_context(worker_span))
        try:
            active_before = get_current_span().get_span_context()
            active_after_restore = get_current_span().get_span_context()
            def _create_wrapped_child() -> trace.Span:
                wrapped_span = tracer.start_span("wrapped-child")
                wrapped_span.end()
                return wrapped_span

            wrapped_span = TraceContextPropagation.wrap(restored, _create_wrapped_child)()
            child_span = tracer.start_span("remote-child", context=restored)
            child_span.end()
            active_after = get_current_span().get_span_context()
        finally:
            detach(token)
            worker_span.end()

        output = {
            "initial_active": initial_active,
            "header_keys": sorted(saved.headers),
            "headers": dict(saved.headers),
            "remote": {
                **_ids(remote),
                "trace_flags": int(remote.trace_flags),
                "is_remote": remote.is_remote,
                "trace_state_vendor": remote.trace_state.get("vendor"),
            },
            "restored_active_span": _ids(get_current_span(restored).get_span_context()),
            "worker_span": _ids(worker_span.get_span_context()),
            "active_before": _ids(active_before),
            "active_after_restore": _ids(active_after_restore),
            "active_after": _ids(active_after),
            "child_span": _ids(child_span.get_span_context()),
            "wrapped_span": _ids(wrapped_span.get_span_context()),
            "spans": [
                {
                    "name": span.name,
                    **_ids(span.context),
                    "parent_span_id": f"{span.parent.span_id:016x}" if span.parent else None,
                    "parent_trace_id": f"{span.parent.trace_id:032x}" if span.parent else None,
                }
                for span in exporter.get_finished_spans()
            ],
        }
        print(json.dumps(output))
    finally:
        provider.shutdown()


if __name__ == "__main__":
    main()
