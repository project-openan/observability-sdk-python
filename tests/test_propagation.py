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
import os
import subprocess
import sys
import threading
import unittest
from concurrent.futures import Executor, ThreadPoolExecutor
from typing import Any

from opentelemetry import baggage
from opentelemetry.context import attach, detach, get_current
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import get_current_span

from openan_observability_sdk import TaskTraceContext, TraceContextPropagation

TRACEPARENT = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"

_CROSS_PROCESS_CHILD = """
import json
import os
import sys

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import get_current_span

from openan_observability_sdk import TaskTraceContext

payload = json.load(sys.stdin)
saved = TaskTraceContext.from_headers(payload["headers"])
assert saved is not None
restored = saved.restore()
remote = get_current_span(restored).get_span_context()

exporter = InMemorySpanExporter()
provider = TracerProvider()
provider.add_span_processor(SimpleSpanProcessor(exporter))
tracer = provider.get_tracer("cross-process-test")
with tracer.start_as_current_span("child", context=restored) as child:
    child_context = child.get_span_context()
provider.shutdown()

spans = list(exporter.get_finished_spans())
assert len(spans) == 1
exported = spans[0]
print(
    json.dumps(
        {
            "pid": os.getpid(),
            "remote_is_remote": remote.is_remote,
            "remote_trace_id": f"{remote.trace_id:032x}",
            "remote_span_id": f"{remote.span_id:016x}",
            "child_trace_id": f"{exported.context.trace_id:032x}",
            "child_span_id": f"{exported.context.span_id:016x}",
            "child_parent_span_id": f"{exported.parent.span_id:016x}",
            "current_is_child": exported.context.span_id == child_context.span_id,
            "valid_after_exit": get_current_span().get_span_context().is_valid,
        }
    )
)
"""


class _TraceRecorder:
    """Raw OpenTelemetry pipeline independent of the SDK signal catalog."""

    def __init__(self) -> None:
        self.exporter = InMemorySpanExporter()
        self.provider = TracerProvider()
        self.provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        self.tracer = self.provider.get_tracer("test")

    def spans(self) -> list[Any]:
        return list(self.exporter.get_finished_spans())

    def __enter__(self) -> _TraceRecorder:
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, traceback: Any) -> None:
        self.provider.shutdown()


class _CustomGetter:
    def __init__(self):
        self.keys_called = False

    def get(self, carrier, key):
        return carrier.get("X-" + key)

    def keys(self, carrier):
        self.keys_called = True
        return ["X-traceparent", "X-tracestate"]


class TraceContextPropagationTest(unittest.TestCase):
    def test_inject_extract_and_extract_to_current(self):
        with _TraceRecorder() as telemetry:
            with telemetry.tracer.start_as_current_span("client", end_on_exit=False) as client:
                carrier: dict[str, str] = {}
                self.assertIs(carrier, TraceContextPropagation.inject(carrier))
                captured = TraceContextPropagation.capture()
            self.assertIn("traceparent", carrier)
            self.assertNotIn("tracestate", carrier)
            client_context = client.get_span_context()

            extracted = TraceContextPropagation.extract(carrier)
            remote = get_current_span(extracted).get_span_context()
            self.assertTrue(remote.is_remote)
            self.assertEqual(client_context.trace_id, remote.trace_id)
            self.assertEqual(client_context.span_id, remote.span_id)

            with TraceContextPropagation.extract_to_current(carrier) as context:
                self.assertEqual(remote.trace_id, get_current_span().get_span_context().trace_id)
                server = telemetry.tracer.start_span("server")
                server.end()
                self.assertEqual(remote.trace_id, get_current_span(context).get_span_context().trace_id)
            self.assertFalse(get_current_span().get_span_context().is_valid)
            client.end()
            spans = telemetry.spans()
            self.assertEqual(2, len(spans))
            self.assertEqual(client_context.span_id, spans[0].parent.span_id)
            self.assertEqual(client_context.trace_id, spans[0].context.trace_id)

            explicit: dict[str, str] = {}
            TraceContextPropagation.inject(explicit, captured)
            self.assertEqual(carrier["traceparent"], explicit["traceparent"])
            empty: dict[str, str] = {}
            TraceContextPropagation.inject(empty)
            self.assertEqual({}, empty)

    def test_extract_uses_root_and_does_not_propagate_baggage(self):
        with _TraceRecorder() as telemetry:
            with telemetry.tracer.start_as_current_span("client", end_on_exit=False) as client:
                carrier: dict[str, str] = {}
                TraceContextPropagation.inject(carrier)
            client_context = client.get_span_context()
            with telemetry.tracer.start_as_current_span("unrelated", end_on_exit=False) as unrelated:
                extracted = TraceContextPropagation.extract(carrier)
                remote = get_current_span(extracted).get_span_context()
                self.assertEqual(client_context.trace_id, remote.trace_id)
                self.assertTrue(remote.is_remote)

                def callback():
                    self.assertEqual(remote.trace_id, get_current_span().get_span_context().trace_id)
                    telemetry.tracer.start_span("server").end()
                    return "result"

                self.assertEqual("result", TraceContextPropagation.run_with_extracted(carrier, callback))
                self.assertEqual(
                    unrelated.get_span_context().span_id,
                    get_current_span().get_span_context().span_id,
                )
            client.end()
            unrelated.end()
            spans = telemetry.spans()
            server = next(span for span in spans if span.name == "server")
            self.assertEqual(client_context.trace_id, server.context.trace_id)
            self.assertEqual(client_context.span_id, server.parent.span_id)

            token = attach(baggage.set_baggage("task", "secret"))
            try:
                with telemetry.tracer.start_as_current_span("client", end_on_exit=False) as baggage_client:
                    carrier_with_baggage: dict[str, str] = {}
                    TraceContextPropagation.inject(carrier_with_baggage)
                baggage_client.end()
                self.assertNotIn("baggage", carrier_with_baggage)
            finally:
                detach(token)
            extracted = TraceContextPropagation.extract({
                "traceparent": TRACEPARENT, "baggage": "task=secret",
            })
            self.assertIsNone(baggage.get_baggage("task", extracted))
            self.assertIsNone(baggage.get_baggage("task", get_current()))

    def test_custom_getters_callables_and_context_base(self):
        carrier = {"X-traceparent": TRACEPARENT}
        getter = _CustomGetter()
        extracted = TraceContextPropagation.extract(carrier, getter)
        remote = get_current_span(extracted).get_span_context()
        self.assertTrue(remote.is_valid)
        callable_context = TraceContextPropagation.extract(carrier, lambda c, k: c.get("X-" + k))
        self.assertEqual(remote.span_id, get_current_span(callable_context).get_span_context().span_id)
        with TraceContextPropagation.extract_to_current(carrier, getter):
            self.assertTrue(get_current_span().get_span_context().is_valid)
        self.assertFalse(get_current_span().get_span_context().is_valid)
        with self.assertRaises(ValueError):
            TraceContextPropagation.extract(carrier, object())
        with self.assertRaises(ValueError):
            TraceContextPropagation.extract(None)
        with self.assertRaises(ValueError):
            TraceContextPropagation.inject(None)
        with self.assertRaises(ValueError):
            TraceContextPropagation.run_with_extracted(carrier, "not-callable")
        with self.assertRaises(ValueError):
            TraceContextPropagation.wrap(None, lambda: None)
        with self.assertRaises(ValueError):
            TraceContextPropagation.wrap(get_current(), None)

    def test_custom_setters_accept_objects_and_callables(self):
        carrier = {"X-traceparent": TRACEPARENT}
        context = TraceContextPropagation.extract(carrier, lambda c, k: c.get("X-" + k))
        written: dict[str, str] = {}

        class Setter:
            def set(self, target, key, value):
                target["X-" + key] = value

        self.assertIs(written, TraceContextPropagation.inject(written, context, setter=Setter()))
        self.assertEqual(TRACEPARENT, written["X-traceparent"])
        callable_written: dict[str, str] = {}
        TraceContextPropagation.inject(
            callable_written,
            context,
            setter=lambda target, key, value: target.__setitem__("X-" + key, value),
        )
        self.assertEqual(TRACEPARENT, callable_written["X-traceparent"])
        with self.assertRaises(ValueError):
            TraceContextPropagation.inject({}, context, setter=object())

    def test_wrap_runs_task_in_captured_context_and_restores_worker(self):
        with _TraceRecorder() as telemetry:
            with telemetry.tracer.start_as_current_span("root", end_on_exit=False) as root:
                captured = TraceContextPropagation.capture()
            results = {}
            errors = []

            def worker():
                wrapped = TraceContextPropagation.wrap(
                    captured,
                    lambda value: (telemetry.tracer.start_span("server").end(), value * 2)[1],
                )
                results["value"] = wrapped(21)
                results["valid_after"] = get_current_span().get_span_context().is_valid

                def failing():
                    raise RuntimeError("boom")

                try:
                    TraceContextPropagation.wrap(captured, failing)()
                except RuntimeError:
                    errors.append("raised")
                results["valid_after_error"] = get_current_span().get_span_context().is_valid

                def check_context():
                    return get_current_span().get_span_context().span_id

                results["inner"] = TraceContextPropagation.wrap(captured, check_context)()

            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(5)
            root.end()
            self.assertFalse(thread.is_alive())
            self.assertEqual(42, results["value"])
            self.assertFalse(results["valid_after"])
            self.assertFalse(results["valid_after_error"])
            root_context = root.get_span_context()
            self.assertEqual(root_context.span_id, results["inner"])
            self.assertEqual(["raised"], errors)
            spans = telemetry.spans()
            self.assertEqual(2, len(spans))
            server = next(span for span in spans if span.parent and span.parent.span_id == root_context.span_id)
            self.assertEqual(root_context.trace_id, server.context.trace_id)

    def test_wrap_consumer_and_bi_consumer_restore_context_after_success_and_error(self):
        with _TraceRecorder() as telemetry:
            with telemetry.tracer.start_as_current_span("root", end_on_exit=False) as root:
                captured = TraceContextPropagation.capture()
            root_context = root.get_span_context()
            seen: list[tuple[str, Any, int]] = []
            errors: list[str] = []
            results: dict[str, Any] = {}

            def consumer(value):
                seen.append(("consumer", value, get_current_span().get_span_context().span_id))
                telemetry.tracer.start_span("consumer-child").end()
                return value * 2

            def bi_consumer(value, error):
                seen.append(("bi", (value, error), get_current_span().get_span_context().span_id))
                telemetry.tracer.start_span("bi-child").end()
                return value

            def failing_consumer(value):
                raise RuntimeError("consumer failed")

            def failing_bi_consumer(value, error):
                raise RuntimeError("bi consumer failed")

            wrapped_consumer = TraceContextPropagation.wrap_consumer(captured, consumer)
            wrapped_bi = TraceContextPropagation.wrap_bi_consumer(captured, bi_consumer)
            failing = TraceContextPropagation.wrap_consumer(captured, failing_consumer)
            failing_bi = TraceContextPropagation.wrap_bi_consumer(captured, failing_bi_consumer)

            def worker():
                results["consumer"] = wrapped_consumer(5)
                results["valid_after_consumer"] = get_current_span().get_span_context().is_valid
                try:
                    failing("boom")
                except RuntimeError:
                    errors.append("consumer")
                results["valid_after_consumer_error"] = get_current_span().get_span_context().is_valid
                results["bi"] = wrapped_bi("ok", None)
                results["valid_after_bi"] = get_current_span().get_span_context().is_valid
                try:
                    failing_bi("boom", None)
                except RuntimeError:
                    errors.append("bi")
                results["valid_after_bi_error"] = get_current_span().get_span_context().is_valid

            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(5)
            root.end()
            self.assertFalse(thread.is_alive())
            self.assertEqual(10, results["consumer"])
            self.assertEqual("ok", results["bi"])
            self.assertEqual(["consumer", "bi"], errors)
            self.assertFalse(results["valid_after_consumer"])
            self.assertFalse(results["valid_after_consumer_error"])
            self.assertFalse(results["valid_after_bi"])
            self.assertFalse(results["valid_after_bi_error"])
            self.assertEqual(
                [
                    ("consumer", 5, root_context.span_id),
                    ("bi", ("ok", None), root_context.span_id),
                ],
                seen,
            )
            children = {
                span.name: span
                for span in telemetry.spans()
                if span.name in {"consumer-child", "bi-child"}
            }
            self.assertEqual({"consumer-child", "bi-child"}, set(children))
            for child in children.values():
                self.assertEqual(root_context.trace_id, child.context.trace_id)
                self.assertEqual(root_context.span_id, child.parent.span_id)

    def test_wrap_helpers_validate_arguments(self):
        context = get_current()
        with self.assertRaises(ValueError):
            TraceContextPropagation.wrap_consumer(None, lambda value: value)
        with self.assertRaises(ValueError):
            TraceContextPropagation.wrap_consumer(context, None)
        with self.assertRaises(ValueError):
            TraceContextPropagation.wrap_consumer(context, "not-callable")
        with self.assertRaises(ValueError):
            TraceContextPropagation.wrap_bi_consumer(None, lambda first, second: None)
        with self.assertRaises(ValueError):
            TraceContextPropagation.wrap_bi_consumer(context, None)
        with self.assertRaises(ValueError):
            TraceContextPropagation.wrap_bi_consumer(context, 1)
        with self.assertRaises(ValueError):
            TraceContextPropagation.wrap_executor(None)
        with self.assertRaises(ValueError):
            TraceContextPropagation.wrap_executor(object())

    def test_wrap_executor_captures_context_per_submit_and_map(self):
        with _TraceRecorder() as telemetry:
            executor = ThreadPoolExecutor(max_workers=1)
            executor.marker = "preserved"
            wrapped = TraceContextPropagation.wrap_executor(executor)
            try:
                self.assertIsInstance(wrapped, Executor)
                self.assertEqual("preserved", wrapped.marker)
                self.assertEqual(1, wrapped._max_workers)
                seen: dict[str, int | None] = {}

                def observe(label):
                    span = get_current_span().get_span_context()
                    seen[label] = span.span_id if span.is_valid else None
                    telemetry.tracer.start_span(f"child-{label}").end()
                    return label.upper()

                with telemetry.tracer.start_as_current_span("first", end_on_exit=False) as first:
                    future_one = wrapped.submit(observe, "one")
                with telemetry.tracer.start_as_current_span("second", end_on_exit=False) as second:
                    future_two = wrapped.submit(observe, "two")
                with telemetry.tracer.start_as_current_span("third", end_on_exit=False) as third:
                    mapped = list(wrapped.map(observe, ["three", "four"]))
                self.assertEqual("ONE", future_one.result(5))
                self.assertEqual("TWO", future_two.result(5))
                self.assertEqual(["THREE", "FOUR"], mapped)
                first_id = first.get_span_context().span_id
                second_id = second.get_span_context().span_id
                third_id = third.get_span_context().span_id
                self.assertEqual(
                    {"one": first_id, "two": second_id, "three": third_id, "four": third_id},
                    seen,
                )
                self.assertFalse(
                    executor.submit(
                        lambda: get_current_span().get_span_context().is_valid
                    ).result(5)
                )
                failed = wrapped.submit(lambda: 1 / 0)
                with self.assertRaises(ZeroDivisionError):
                    failed.result(5)
                self.assertFalse(
                    executor.submit(
                        lambda: get_current_span().get_span_context().is_valid
                    ).result(5)
                )
                first.end()
                second.end()
                third.end()
                children = {
                    span.name: span
                    for span in telemetry.spans()
                    if span.name.startswith("child-")
                }
                self.assertEqual(
                    {"child-one", "child-two", "child-three", "child-four"},
                    set(children),
                )
                self.assertEqual(first_id, children["child-one"].parent.span_id)
                self.assertEqual(second_id, children["child-two"].parent.span_id)
                self.assertEqual(third_id, children["child-three"].parent.span_id)
                self.assertEqual(third_id, children["child-four"].parent.span_id)
            finally:
                wrapped.shutdown(wait=True)
            self.assertTrue(executor._shutdown)


class TaskTraceContextTest(unittest.TestCase):
    def test_capture_headers_restore_in_fresh_child_process_creates_child_span(self):
        with _TraceRecorder() as telemetry:
            with telemetry.tracer.start_as_current_span("parent", end_on_exit=False) as parent:
                saved = TaskTraceContext.capture()
            self.assertIsNotNone(saved)
            parent_context = parent.get_span_context()
            payload = json.dumps({"headers": dict(saved.headers)})
            parent.end()

        completed = subprocess.run(
            [sys.executable, "-c", _CROSS_PROCESS_CHILD],
            input=payload,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            check=False,
        )
        self.assertEqual(0, completed.returncode, completed.stderr)
        result = json.loads(completed.stdout.strip().splitlines()[-1])
        self.assertNotEqual(os.getpid(), result["pid"])
        self.assertTrue(result["remote_is_remote"])
        self.assertEqual(f"{parent_context.trace_id:032x}", result["remote_trace_id"])
        self.assertEqual(f"{parent_context.span_id:016x}", result["remote_span_id"])
        self.assertEqual(result["remote_trace_id"], result["child_trace_id"])
        self.assertEqual(result["remote_span_id"], result["child_parent_span_id"])
        self.assertNotEqual(result["remote_span_id"], result["child_span_id"])
        self.assertTrue(result["current_is_child"])
        self.assertFalse(result["valid_after_exit"])

    def test_capture_headers_are_minimal_frozen_and_restore_remote(self):
        with _TraceRecorder() as telemetry:
            self.assertIsNone(TaskTraceContext.capture())
            self.assertIsNone(TaskTraceContext.capture(get_current()))
            with telemetry.tracer.start_as_current_span("parent", end_on_exit=False) as parent:
                saved = TaskTraceContext.capture()
                self.assertIsNotNone(saved)
                self.assertEqual({"traceparent"}, set(saved.headers))
                self.assertNotIn("baggage", saved.headers)
                with self.assertRaises(TypeError):
                    saved.headers["other"] = "value"
                explicit = TaskTraceContext.capture(get_current())
                self.assertEqual(dict(saved.headers), dict(explicit.headers))
            self.assertIsNone(TaskTraceContext.capture())
            parent_context = parent.get_span_context()
            restored = saved.restore()
            remote = get_current_span(restored).get_span_context()
            self.assertTrue(remote.is_remote)
            self.assertEqual(parent_context.trace_id, remote.trace_id)
            self.assertEqual(parent_context.span_id, remote.span_id)
            with telemetry.tracer.start_as_current_span("unrelated", end_on_exit=False) as unrelated:
                restored_again = saved.restore()
                self.assertEqual(remote.span_id, get_current_span(restored_again).get_span_context().span_id)
                self.assertNotEqual(
                    unrelated.get_span_context().span_id,
                    get_current_span(restored_again).get_span_context().span_id,
                )
            parent.end()
            unrelated.end()

    def test_from_headers_filters_fields_and_validates(self):
        saved = TaskTraceContext.from_headers({
            "traceparent": TRACEPARENT,
            "tracestate": "vendor=value",
            "authorization": "synthetic-secret",
            "baggage": "task=secret",
            "task.id": "task-1",
        })
        self.assertIsNotNone(saved)
        self.assertEqual({"traceparent", "tracestate"}, set(saved.headers))
        self.assertNotIn("synthetic-secret", repr(saved.headers))
        self.assertNotIn("secret", repr(saved.headers))
        self.assertEqual(TRACEPARENT, saved.headers["traceparent"])
        remote = get_current_span(saved.restore()).get_span_context()
        self.assertTrue(remote.is_remote)
        self.assertEqual("0123456789abcdef0123456789abcdef", f"{remote.trace_id:032x}")
        self.assertEqual("0123456789abcdef", f"{remote.span_id:016x}")
        self.assertEqual("value", remote.trace_state.get("vendor"))
        self.assertIsNone(TaskTraceContext.from_headers({}))
        self.assertIsNone(TaskTraceContext.from_headers({"traceparent": "invalid"}))
        self.assertIsNone(TaskTraceContext.from_headers({"traceparent": "00-" + "0" * 32 + "-" + "0" * 16 + "-01"}))
        self.assertIsNone(TaskTraceContext.from_headers({"authorization": "Bearer secret"}))
        with self.assertRaises(ValueError):
            TaskTraceContext.from_headers(None)
        with self.assertRaises(ValueError):
            TaskTraceContext.from_headers("not-a-mapping")

    def test_restore_across_thread_creates_child_of_saved_span(self):
        with _TraceRecorder() as telemetry:
            with telemetry.tracer.start_as_current_span("parent", end_on_exit=False) as parent:
                saved = TaskTraceContext.capture()
            result = {}

            def worker():
                restored = saved.restore()
                token = attach(restored)
                try:
                    child = telemetry.tracer.start_span("child")
                    child.end()
                    result["parent"] = get_current_span(restored).get_span_context().span_id
                finally:
                    detach(token)
                result["valid_after"] = get_current_span().get_span_context().is_valid

            thread = threading.Thread(target=worker)
            thread.start()
            thread.join(5)
            parent.end()
            self.assertFalse(thread.is_alive())
            parent_context = parent.get_span_context()
            self.assertEqual(parent_context.span_id, result["parent"])
            self.assertFalse(result["valid_after"])
            spans = telemetry.spans()
            self.assertEqual(2, len(spans))
            child = next(span for span in spans if span.parent and span.parent.span_id == parent_context.span_id)
            self.assertEqual(parent_context.trace_id, child.context.trace_id)


if __name__ == "__main__":
    unittest.main()
