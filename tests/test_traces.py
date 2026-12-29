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

from opentelemetry.trace import StatusCode, get_current_span
from support import MemoryTelemetry

from openan_observability_sdk import LogSeverity, SignalKind

TASK = {"extension.name": "task-t", "task.type": "diagnosis"}
NEGOTIATION = {
    "extension.name": "negotiation-t",
    "negotiation.id": "n1",
    "negotiation.round": 2,
    "negotiation.total_rounds": 3,
    "negotiation.result": "ACCEPT",
    "negotiation.performative": "PROPOSE",
}


class TraceSignalTest(unittest.TestCase):
    def test_all_listed_a2a_operations_accept_their_kinds(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            methods = [
                "SendMessage", "SendStreamingMessage", "GetTask", "CancelTask", "ListTasks",
                "SubscribeToTask", "CreateTaskPushNotificationConfig", "GetTaskPushNotificationConfig",
                "ListTaskPushNotificationConfigs", "DeleteTaskPushNotificationConfig",
            ]
            for method in methods:
                observe.trace(method, SignalKind.CLIENT, {}).end()
                observe.trace(method, SignalKind.SERVER, {}).end()
            for method in [
                "SendStreamingMessage-event", "SendStreamingMessage-end",
                "SubscribeToTask-event", "SubscribeToTask-end",
            ]:
                observe.trace(method, SignalKind.CLIENT, {}).end()
                observe.trace(method, SignalKind.SERVER, {}).end()
            for method in ["GetExtendedAgentCard", "SendPushNotification"]:
                observe.trace(method, SignalKind.CLIENT, {}).end()
                observe.trace(method, SignalKind.SERVER, {}).end()
            self.assertEqual(30, len(telemetry.spans()))
            self.assertTrue(all(not span.links for span in telemetry.spans()))

    def test_kind_rules_and_unknown_names(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            observe.trace("SendMessage", SignalKind.INTERNAL, TASK).end()
            observe.trace("SendMessage", "PRODUCER", TASK).end()
            observe.trace("SendMessage", "bogus", TASK).end()
            observe.trace("GetExtendedAgentCard", SignalKind.SERVER, {}).end()
            observe.trace("SendPushNotification", SignalKind.SERVER, {}).end()
            observe.trace("workflow", SignalKind.CLIENT, {"workflow.id": "wf", "workflow.type": "t",
                                                          "workflow.status": "running"}).end()
            observe.trace("step.one", SignalKind.SERVER, {
                "workflow.step.name": "one", "workflow.step.id": "s1", "workflow.step.status": "active"
            }).end()
            observe.trace("unknown", SignalKind.INTERNAL, {}).end()
            observe.trace("unknown", SignalKind.CLIENT, {}).end()
            observe.trace("", SignalKind.INTERNAL, {}).end()
            observe.trace("step.", SignalKind.INTERNAL, {}).end()
            self.assertEqual([], telemetry.spans())
            observe.trace("SendMessage", "client", TASK).end()
            observe.trace("SendMessage", SignalKind.SERVER, TASK).end()
            self.assertEqual(2, len(telemetry.spans()))

    def test_stream_and_subscribe_spans_are_parented_children_not_links(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            entry = observe.trace("SendStreamingMessage", SignalKind.SERVER, {
                "transport": "jsonrpc", "protocol.version": "0.3", "gen_ai.response.model": "model-1",
                "usage.input_tokens": 12, "usage.output_tokens": 8,
            })
            event = observe.trace("SendStreamingMessage-event", SignalKind.SERVER, {
                "task.status.state": "working", "artifact.name": "report",
                "artifact.append": True, "artifact.last_chunk": False,
            }, entry)
            event.end()
            end_span = observe.trace("SendStreamingMessage-end", SignalKind.SERVER, {}, entry)
            end_span.end()
            subscription = observe.trace("SubscribeToTask", SignalKind.SERVER, {})
            subscribe_event = observe.trace("SubscribeToTask-event", SignalKind.SERVER, {
                "streaming-event": "status update", "task.status.state": "completed",
            }, subscription)
            subscribe_event.end()
            subscribe_end = observe.trace("SubscribeToTask-end", SignalKind.SERVER, {}, subscription)
            subscribe_end.end()
            subscription.end()
            entry.end()

            spans = {span.name: span for span in telemetry.spans()}
            self.assertEqual(6, len(spans))
            self.assertEqual(entry.span_context.span_id, spans["SendStreamingMessage-event"].parent.span_id)
            self.assertEqual(entry.span_context.span_id, spans["SendStreamingMessage-end"].parent.span_id)
            self.assertEqual(
                subscription.span_context.span_id, spans["SubscribeToTask-event"].parent.span_id
            )
            self.assertEqual(subscription.span_context.span_id, spans["SubscribeToTask-end"].parent.span_id)
            for span in telemetry.spans():
                self.assertEqual((), span.links)
            self.assertTrue(spans["SendStreamingMessage-event"].attributes["gen_ai.agent.a2at.artifact.append"])
            self.assertEqual(
                "status update",
                spans["SubscribeToTask-event"].attributes["gen_ai.agent.a2a.streaming-event"],
            )

    def test_stream_event_uses_current_context_and_root_without_context(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            entry = observe.trace("SendStreamingMessage", SignalKind.SERVER, {})
            with entry.make_current():
                observe.trace("SendStreamingMessage-event", SignalKind.SERVER, {
                    "streaming-event": "status update",
                }).end()
            entry.end()
            root_event = observe.trace("SendStreamingMessage-event", SignalKind.SERVER, {})
            root_event.end()
            spans = telemetry.spans()
            self.assertEqual(entry.span_context.span_id, spans[0].parent.span_id)
            self.assertIsNone(spans[1].parent)
            self.assertEqual((), spans[1].links)

    def test_event_spans_use_stream_event_attribute_set(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            observe.trace("SendStreamingMessage-event", SignalKind.SERVER, {
                "streaming-event": "status", "task.status.state": "working", "artifact.name": "a",
                "artifact.append": True, "artifact.last_chunk": False,
            }).end()
            observe.trace("SubscribeToTask-event", SignalKind.SERVER, {
                "streaming-event": "status", "task.status.state": "completed",
            }).end()
            observe.trace("SendStreamingMessage-event", SignalKind.SERVER, {"task.type": "diagnosis"}).end()
            observe.trace("SendStreamingMessage", SignalKind.SERVER, {"streaming-event": "status"}).end()
            observe.trace("SendStreamingMessage-end", SignalKind.SERVER, {"streaming-event": "status"}).end()
            observe.trace("SubscribeToTask-end", SignalKind.SERVER, {"streaming-event": "status"}).end()
            self.assertEqual(2, len(telemetry.spans()))

    def test_a2a_attribute_names_aliases_and_types(self):
        with MemoryTelemetry(redact=True) as telemetry:
            observe = telemetry.observe
            full = {
                "gen_ai.agent.a2at.extension.name": "TASK-T",
                "gen_ai.agent.a2at.task.type": "diagnosis",
                "gen_ai.agent.a2at.task.object": "token=abc",
            }
            observe.trace("SendMessage", SignalKind.CLIENT, full).end()
            attrs = telemetry.spans()[0].attributes
            self.assertEqual("task-t", attrs["gen_ai.agent.a2at.extension.name"])
            self.assertNotIn("abc", attrs["gen_ai.agent.a2at.task.object"])

            observe.trace("SendMessage", SignalKind.CLIENT, {
                "gen_ai.agent.a2a.operation.name": "SendMessage",
                "gen_ai.agent.a2a.task_id": "task", "gen_ai.agent.a2a.context_id": "ctx",
                "gen_ai.agent.a2a.message_id": "msg", "gen_ai.agent.a2a.role": "AGENT",
                "gen_ai.agent.a2a.extensions": "task-t", "gen_ai.agent.a2a.parts.number": 2,
                "gen_ai.agent.a2a.config_id": "config",
                "gen_ai.agent.a2a.request": "https://example.com/test?token=secret",
                "error.type": "timeout",
            }).end()
            attrs = telemetry.spans()[1].attributes
            self.assertEqual("AGENT", attrs["gen_ai.agent.a2a.role"])
            self.assertEqual(2, attrs["gen_ai.agent.a2a.parts.number"])
            self.assertEqual("https://example.com/test", attrs["gen_ai.agent.a2a.request"])

            rejected = [
                {"gen_ai.system": "a2a"},
                {"gen_ai.agent.a2at.task_id": "x"},
                {"parts.number": -1},
                {"parts.number": 2**63},
                {"parts.number": True},
                {"agent.skills": []},
                {"agent.skills": ["ok", " "]},
                {"agent.skills": ["ok", 1]},
                {"operation.name": "SendMessage", "gen_ai.agent.a2a.operation.name": "SendMessage"},
                {"gen_ai.agent.a2a.gen_ai.agent.a2at.task.type": "x"},
                {"unknown": "x"},
            ]
            for attributes in rejected:
                with self.subTest(attributes=attributes):
                    observe.trace("SendMessage", SignalKind.CLIENT, attributes).end()
            self.assertEqual(2, len(telemetry.spans()))
            observe.trace("SendMessage", SignalKind.CLIENT, {
                "role": "admin", "parts.number": 0, "extensions": "a,b",
            }).end()
            self.assertEqual(3, len(telemetry.spans()))

    def test_payload_policy_validation_and_redaction(self):
        payload = "prefix " + "x" * 3000 + " token=private-value"
        with MemoryTelemetry(redact=True) as telemetry:
            observe = telemetry.observe
            with observe.trace("SendMessage", SignalKind.CLIENT, {
                "extension.name": "task-t", "task.type": "diagnosis", "request": payload,
            }) as span:
                observe.log("message", LogSeverity.INFO, payload, TASK, span=span)
                observe.log_record(LogSeverity.INFO, "password=general-secret", {})
            request = telemetry.spans()[0].attributes["gen_ai.agent.a2a.request"]
            self.assertGreater(len(request), 3000)
            self.assertNotIn("private-value", request)
            self.assertIn("[REDACTED]", request)
            body = telemetry.logs()[0].body
            self.assertGreater(len(body), 3000)
            self.assertNotIn("private-value", body)
            self.assertNotIn("general-secret", telemetry.logs()[1].body)
            self.assertIn("[REDACTED]", telemetry.logs()[1].body)

        with MemoryTelemetry(capture=False) as telemetry:
            observe = telemetry.observe
            with observe.trace("SendMessage", SignalKind.CLIENT, {
                "extension.name": "task-t", "task.type": "test",
                "request": "request-secret", "response": "response-secret",
            }) as span:
                span.attributes({"response": "late-response-secret"})
                observe.log("message", LogSeverity.INFO, "message-secret", TASK, span=span)
                observe.log("workflow", LogSeverity.INFO, "workflow-body", {
                    "workflow.id": "wf", "workflow.type": "t", "workflow.status": "running",
                })
                observe.log_record(LogSeverity.INFO, "general-body", {})
            attrs = telemetry.spans()[0].attributes
            self.assertNotIn("gen_ai.agent.a2a.request", attrs)
            self.assertNotIn("gen_ai.agent.a2a.response", attrs)
            self.assertEqual("test", attrs["gen_ai.agent.a2at.task.type"])
            logs = telemetry.logs()
            self.assertEqual("[REDACTED]", logs[0].body)
            self.assertEqual("workflow-body", logs[1].body)
            self.assertEqual("general-body", logs[2].body)
            observe.trace("SendMessage", SignalKind.CLIENT, {
                "extension.name": "task-t", "task.type": "test", "request": 123,
            }).end()
            self.assertEqual(1, len(telemetry.spans()))

    def test_general_attribute_cleaning_and_length_limits(self):
        with MemoryTelemetry(redact=True) as telemetry:
            observe = telemetry.observe
            observe.log_record(LogSeverity.INFO, "x" * 3000, {
                "long": "y" * 3000,
                "secret": "token=abc",
                "authorization": "Bearer synthetic-auth",
                "api_key": "synthetic-key",
                "db.password": "synthetic-pass",
                "items": ["token=abc", "ok"],
                "flag": True,
                "count": 42,
                "ratio": 0.5,
            })
            record = telemetry.logs()[0]
            self.assertEqual(2048, len(record.body))
            self.assertEqual(2048, len(record.attributes["long"]))
            self.assertEqual("[REDACTED]", record.attributes["authorization"])
            self.assertEqual("[REDACTED]", record.attributes["api_key"])
            self.assertEqual("[REDACTED]", record.attributes["db.password"])
            self.assertEqual("[REDACTED]", record.attributes["secret"])
            self.assertEqual(["token=[REDACTED]", "ok"], list(record.attributes["items"]))
            self.assertIs(True, record.attributes["flag"])
            self.assertEqual(42, record.attributes["count"])
            self.assertEqual(0.5, record.attributes["ratio"])

    def test_redaction_is_disabled_by_default(self):
        with MemoryTelemetry() as telemetry:
            telemetry.observe.log_record(LogSeverity.INFO, "password=synthetic-password",
                                         {"api_key": "synthetic-key"})
            telemetry.observe.log("message", LogSeverity.INFO, "token=synthetic-token", TASK)
            logs = telemetry.logs()
            self.assertIn("synthetic-password", logs[0].body)
            self.assertEqual("synthetic-key", logs[0].attributes["api_key"])
            self.assertIn("synthetic-token", logs[1].body)

    def test_span_attributes_are_atomic_and_diagnostics_are_value_free(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            span = observe.trace("SendMessage", SignalKind.SERVER, NEGOTIATION)
            span.attributes({"negotiation.round": 5})
            span.attributes({"negotiation.round": 9, "negotiation.max_rounds": 10})
            span.attributes({"extension.name": "task-t", "negotiation.round": 8})
            with self.assertLogs("openan_observability_sdk", level="WARNING") as captured:
                observe.trace("secret-unknown-signal", SignalKind.INTERNAL, {}).end()
                observe.trace("SendMessage", SignalKind.CLIENT, {"secret-unknown-key": "private-value"}).end()
                span.attributes({"secret-unknown-key": "private-value"})
                observe.metric("task.count", 1, {"task.type": 12})
                observe.metric("task.count", 1, {"private-field": "private-value"})
                observe.log_record(LogSeverity.INFO, "private-body", {"custom": object()})
            span.end()
            attrs = telemetry.spans()[0].attributes
            self.assertEqual(5, attrs["gen_ai.agent.a2at.negotiation.round"])
            self.assertNotIn("gen_ai.agent.a2at.negotiation.max_rounds", attrs)
            self.assertEqual("negotiation-t", attrs["gen_ai.agent.a2at.extension.name"])
            text = "\n".join(captured.output)
            self.assertIn("reason=UNKNOWN_SIGNAL", text)
            self.assertIn("reason=INVALID_ATTRIBUTE", text)
            self.assertIn("reason=INVALID_TYPE", text)
            # Identifiers name the rejected call; caller-provided values never appear.
            self.assertIn('Observation trace rejected reason=UNKNOWN_SIGNAL name="secret-unknown-signal"', text)
            self.assertIn(
                'Observation trace rejected reason=INVALID_ATTRIBUTE name="SendMessage" '
                'attribute="secret-unknown-key"',
                text,
            )
            self.assertIn(
                'Observation span attributes rejected reason=INVALID_ATTRIBUTE attribute="secret-unknown-key"',
                text,
            )
            self.assertIn(
                'Observation metric rejected reason=INVALID_TYPE name="task.count" attribute="task.type"',
                text,
            )
            self.assertIn("Observation general_log rejected reason=INVALID_TYPE", text)
            self.assertNotIn("private-value", text)
            self.assertNotIn("private-body", text)
            self.assertNotIn("task.type=12", text)

    def test_rejected_handle_preserves_current_context(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            parent = observe.trace("SendMessage", SignalKind.SERVER, TASK)
            with parent.make_current():
                rejected = observe.trace("unknown", SignalKind.CLIENT, TASK)
                self.assertFalse(rejected.valid)
                self.assertIsNone(rejected.span_context)
                self.assertEqual(
                    parent.span_context.span_id,
                    get_current_span(rejected.context).get_span_context().span_id,
                )
                with rejected.make_current():
                    observe.trace("SendMessage", SignalKind.CLIENT, TASK).end()
                    observe.log("message", LogSeverity.INFO, "body", TASK, span=rejected)
                observe.trace("SendMessage", SignalKind.CLIENT, TASK, rejected).end()
            parent.end()
            spans = telemetry.spans()
            log = telemetry.logs()[0]
            self.assertEqual(parent.span_context.span_id, spans[0].parent.span_id)
            self.assertEqual(parent.span_context.span_id, spans[1].parent.span_id)
            self.assertEqual(parent.span_context.span_id, log.span_id)

    def test_unknown_signal_name_is_reported_before_kind(self):
        # A mistyped A2A name falls into the catalog lookup path; the kind must
        # not be rejected first, because the name is the actual problem.
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            with self.assertLogs("openan_observability_sdk", level="WARNING") as captured:
                observe.trace("SendMessag", SignalKind.CLIENT, TASK).end()
                observe.trace("SendMessag", SignalKind.INTERNAL, {}).end()
            self.assertEqual(2, len(captured.output))
            for line in captured.output:
                self.assertIn('reason=UNKNOWN_SIGNAL name="SendMessag"', line)
                self.assertNotIn("INVALID_KIND", line)
            self.assertEqual([], telemetry.spans())

    def test_span_error_and_context_manager_semantics(self):
        with MemoryTelemetry(redact=True) as telemetry:
            observe = telemetry.observe
            span = observe.trace("SendMessage", SignalKind.CLIENT, TASK)
            span.error()
            span.end()
            first = telemetry.spans()[0]
            self.assertEqual(StatusCode.ERROR, first.status.status_code)
            self.assertEqual((), first.events)

            span = observe.trace("SendMessage", SignalKind.CLIENT, TASK)
            with self.assertRaises(ValueError):
                span.error(None)
            span.error(ValueError("password=synthetic-secret"))
            span.end()
            second = telemetry.spans()[1]
            self.assertEqual(StatusCode.ERROR, second.status.status_code)
            event = second.events[0]
            self.assertEqual("exception", event.name)
            self.assertEqual("builtins.ValueError", event.attributes["exception.type"])
            self.assertNotIn("synthetic-secret", event.attributes["exception.message"])
            self.assertEqual(
                {"exception.type", "exception.message"}, set(event.attributes)
            )
            self.assertNotIn("exception.stacktrace", event.attributes)

            span = observe.trace("SendMessage", SignalKind.CLIENT, TASK)
            with self.assertRaises(RuntimeError):
                with span:
                    raise RuntimeError("boom")
            third = telemetry.spans()[2]
            self.assertEqual(StatusCode.ERROR, third.status.status_code)
            self.assertEqual("exception", third.events[0].name)

            span = observe.trace("SendMessage", SignalKind.CLIENT, TASK)
            span.ok()
            span.end()
            self.assertEqual(StatusCode.OK, telemetry.spans()[3].status.status_code)
            noop = observe.trace("unknown", SignalKind.CLIENT, {})
            noop.ok()
            noop.error()
            noop.close()
            noop.end()
            with self.assertRaises(ValueError):
                noop.error(None)

    def test_disabled_facade_skips_new_signals(self):
        with MemoryTelemetry(enabled=False) as telemetry:
            observe = telemetry.observe
            self.assertFalse(observe.enabled)
            self.assertFalse(observe.is_enabled())
            span = observe.trace("SendMessage", SignalKind.CLIENT, TASK)
            self.assertFalse(span.valid)
            span.ok()
            span.error()
            span.end()
            observe.metric("task.count", 1, {"task.type": "diagnosis"})
            observe.log("message", LogSeverity.INFO, "body", TASK)
            observe.log_record(LogSeverity.WARN, "body", {"key": "value"})
            self.assertEqual([], telemetry.spans())
            self.assertEqual([], telemetry.logs())
            self.assertEqual({}, telemetry.metrics())
            telemetry.enabled.set()
            self.assertTrue(observe.enabled)
            observe.trace("SendMessage", SignalKind.CLIENT, TASK).end()
            self.assertEqual(1, len(telemetry.spans()))

    def test_invalid_arguments_never_raise(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            observe.trace(None, SignalKind.CLIENT, {})
            observe.trace("SendMessage", None, {})
            observe.trace("SendMessage", SignalKind.CLIENT, "not-a-mapping")
            observe.trace("SendMessage", SignalKind.CLIENT, TASK, parent="not-a-span")
            observe.metric(None, 1, {})
            observe.metric("task.count", None, {})
            observe.metric("task.count", True, {"task.type": "x"})
            observe.metric("task.count", "1", {"task.type": "x"})
            observe.metric("task.count", 1, [], span="not-a-span")
            observe.log(None, LogSeverity.INFO, "body", {})
            observe.log("message", None, "body", TASK)
            observe.log("message", LogSeverity.INFO, None, TASK)
            observe.log("message", LogSeverity.INFO, "body", TASK, span="x")
            observe.log("message", LogSeverity.INFO, "body", TASK, span=observe.trace("SendMessage", "CLIENT", TASK),
                        context={})
            observe.log_record(None, "body", {})
            observe.log_record(LogSeverity.INFO, None, {})
            observe.log_record(LogSeverity.INFO, "body", {"bad": object()})
            observe.log_record(LogSeverity.INFO, "body", {}, timestamp=-1)
            observe.log_record(LogSeverity.INFO, "body", {}, timestamp="now")
            observe.log_record(LogSeverity.INFO, "body", {}, exception="not-an-exception")
            self.assertEqual([], telemetry.spans())
            self.assertEqual([], telemetry.logs())


if __name__ == "__main__":
    unittest.main()
