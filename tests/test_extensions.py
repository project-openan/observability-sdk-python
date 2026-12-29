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
NOTIFY = {
    "extension.name": "notification-t",
    "notification.topic": "topic",
    "push.notification.url": "https://user:pass@example.com/path?token=abc",
}
AUTH = {
    "extension.name": "authorization-t",
    "authorization.stage": "EXECUTE",
    "authorization.policy.operation.type": "create",
}


class TraceExtensionTest(unittest.TestCase):
    def test_extension_selection_and_cross_extension_rules(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            for attributes in (TASK, NEGOTIATION, NOTIFY, AUTH):
                observe.trace("SendMessage", SignalKind.CLIENT, attributes).end()
                observe.trace("SendStreamingMessage", SignalKind.SERVER, attributes).end()
            self.assertEqual(8, len(telemetry.spans()))
            attrs = telemetry.spans()[2].attributes
            self.assertEqual("negotiation-t", attrs["gen_ai.agent.a2at.extension.name"])
            self.assertEqual(2, attrs["gen_ai.agent.a2at.negotiation.round"])
            self.assertEqual("ACCEPT", attrs["gen_ai.agent.a2at.negotiation.result"])
            self.assertEqual("PROPOSE", attrs["gen_ai.agent.a2at.negotiation.performative"])
            self.assertEqual("https://user:pass@example.com/path?token=abc",
                             telemetry.spans()[4].attributes["gen_ai.agent.a2at.push.notification.url"])

            rejected = [
                ("SendMessage", SignalKind.CLIENT, {"extension.name": "unknown"}),
                ("SendMessage", SignalKind.CLIENT, {"extension.name": "task-t"}),
                ("SendMessage", SignalKind.CLIENT, {"extension.name": "task-t", "task.type": " "}),
                ("SendMessage", SignalKind.CLIENT, {"extension.name": "negotiation-t", "task.type": "x"}),
                ("SendMessage", SignalKind.CLIENT, {"extension.name": "task-t", "task.type": "x",
                                                     "negotiation.id": "x"}),
                ("SendMessage", SignalKind.CLIENT, {"extension.name": "notification-t",
                                                     "task.status": "failed"}),
                ("SendMessage", SignalKind.CLIENT, {"extension.name": "task-t", "task.type": "x",
                                                     "authorization.result": "allowed"}),
                ("SendMessage", SignalKind.CLIENT, {"task.type": "x"}),
                ("SendMessage", SignalKind.CLIENT, {"extension.name": 1}),
                ("SendMessage", SignalKind.CLIENT, {"extension.name": "task-t",
                                                     "gen_ai.agent.a2at.extension.name": "task-t",
                                                     "task.type": "x"}),
                ("GetTask", SignalKind.CLIENT, {"extension.name": "task-t"}),
                ("SubscribeToTask-event", SignalKind.SERVER, {"extension.name": "task-t"}),
                ("SubscribeToTask-end", SignalKind.SERVER, {"extension.name": "task-t"}),
                ("SendMessage", SignalKind.CLIENT, {"extension.name": "task-t", "task.type": "x",
                                                     "negotiation.max_rounds": 2}),
            ]
            for name, kind, attributes in rejected:
                with self.subTest(name=name, attributes=attributes):
                    observe.trace(name, kind, attributes).end()
            self.assertEqual(8, len(telemetry.spans()))

    def test_linked_event_and_push_spans_accept_only_extension_name(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            for name, kind in [
                ("SendStreamingMessage-event", SignalKind.SERVER),
                ("SendStreamingMessage-end", SignalKind.SERVER),
                ("SendPushNotification", SignalKind.CLIENT),
            ]:
                observe.trace(name, kind, {"extension.name": "task-t"}).end()
                observe.trace(name, kind, {"extension.name": "task-t", "task.type": "x"}).end()
                observe.trace(name, kind, {"extension.name": "unknown"}).end()
            self.assertEqual(3, len(telemetry.spans()))
            for span in telemetry.spans():
                self.assertEqual({"gen_ai.agent.a2at.extension.name": "task-t"}, dict(span.attributes))
            observe.trace("SendStreamingMessage-event", SignalKind.SERVER, {
                "extension.name": "notification-t", "streaming-event": "status",
            }).end()
            self.assertEqual(4, len(telemetry.spans()))
            self.assertEqual(
                "status",
                telemetry.spans()[3].attributes["gen_ai.agent.a2a.streaming-event"],
            )

    def test_all_extensions_export_terminal_results_on_trace_and_log(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            span = observe.trace("SendMessage", SignalKind.SERVER, TASK)
            span.attributes({"task.status": "failed"})
            observe.log("message", LogSeverity.ERROR, "task failed", {
                "extension.name": "task-t", "task.type": "diagnosis", "task.status": "failed",
            }, span=span)
            span.end()
            notify = {"extension.name": "notification-t", "notification.topic": "topic",
                      "notification.result": "failed"}
            observe.trace("SendMessage", SignalKind.SERVER, notify).end()
            observe.log("message", LogSeverity.ERROR, "notification failed", notify)
            auth = {"extension.name": "authorization-t", "authorization.stage": "execute",
                    "authorization.result": "denied"}
            observe.trace("SendMessage", SignalKind.SERVER, auth).end()
            observe.log("message", LogSeverity.WARN, "authorization denied", auth)
            spans = telemetry.spans()
            logs = telemetry.logs()
            self.assertEqual(3, len(spans))
            self.assertEqual(3, len(logs))
            self.assertEqual("failed", spans[0].attributes["gen_ai.agent.a2at.task.status"])
            self.assertEqual("failed", logs[0].attributes["gen_ai.agent.a2at.task.status"])
            self.assertEqual("failed", spans[1].attributes["gen_ai.agent.a2at.notification.result"])
            self.assertEqual("failed", logs[1].attributes["gen_ai.agent.a2at.notification.result"])
            self.assertEqual("denied", spans[2].attributes["gen_ai.agent.a2at.authorization.result"])
            self.assertEqual("denied", logs[2].attributes["gen_ai.agent.a2at.authorization.result"])
            self.assertEqual(spans[0].context.span_id, logs[0].span_id)

    def test_workflow_agent_spans_and_automation_flags(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            workflow = observe.trace("workflow", SignalKind.INTERNAL, {
                "workflow.id": "wf-1", "workflow.type": "fault-diagnosis",
                "workflow.status": "completed", "workflow.automated": True,
            })
            step = observe.trace("step.collect", SignalKind.INTERNAL, {
                "workflow.step.name": "collect", "workflow.step.id": "step-1",
                "workflow.step.status": "completed", "workflow.step.automated": False,
            }, workflow)
            substep = observe.trace("substep.analyze", SignalKind.INTERNAL, {
                "gen_ai.agent.name": "diagnosis-agent", "substep.name": "analyze",
                "substep.status": "completed", "substep.automated": False,
            }, step)
            substep.end()
            step.end()
            workflow.end()
            spans = {span.name: span for span in telemetry.spans()}
            self.assertIs(True, spans["workflow"].attributes["gen_ai.agent.a2at.workflow.automated"])
            self.assertIs(False, spans["step.collect"].attributes["gen_ai.agent.a2at.workflow.step.automated"])
            self.assertIs(False, spans["substep.analyze"].attributes["gen_ai.agent.a2at.substep.automated"])
            self.assertEqual(spans["workflow"].context.span_id, spans["step.collect"].parent.span_id)
            self.assertEqual(spans["step.collect"].context.span_id, spans["substep.analyze"].parent.span_id)

            rejected = [
                ("workflow", SignalKind.INTERNAL, {"workflow.id": "wf", "workflow.type": "t",
                                                   "workflow.status": "running", "workflow.automated": "true"}),
                ("workflow", SignalKind.INTERNAL, {"workflow.id": "wf", "workflow.type": "t",
                                                   "workflow.status": "running", "workflow.step.automated": True}),
                ("step.x", SignalKind.INTERNAL, {"workflow.step.name": "x", "workflow.step.id": "s",
                                                 "workflow.step.status": "active", "workflow.automated": True}),
                ("step.x", SignalKind.INTERNAL, {"workflow.step.name": "x", "workflow.step.id": "s",
                                                 "workflow.step.status": "active", "workflow.step.automated": 1}),
                ("substep.x", SignalKind.INTERNAL, {"gen_ai.agent.name": "a", "substep.name": "x",
                                                    "substep.status": "active", "substep.automated": "false"}),
                ("substep.x", SignalKind.INTERNAL, {"gen_ai.agent.name": "a", "substep.name": "x",
                                                    "substep.status": "active", "workflow.id": "wf"}),
                ("workflow", SignalKind.INTERNAL, {"workflow.id": "wf", "workflow.type": "t",
                                                   "workflow.status": "running", "agent.state": "online"}),
            ]
            for name, kind, attributes in rejected:
                with self.subTest(name=name, attributes=attributes):
                    observe.trace(name, kind, attributes).end()
            self.assertEqual(3, len(telemetry.spans()))

    def test_borrow_and_enrich_external_spans(self):
        with MemoryTelemetry(capture=False, redact=True) as telemetry:
            observe = telemetry.observe
            official = telemetry.tracer_provider.get_tracer("official-a2a")
            external = official.start_span("SendMessage")
            self.assertTrue(observe.enrich_a2a_span(external, "SendMessage", {
                "extension.name": "notification-t", "notification.topic": "complaint.update",
                "request": "request-secret",
            }))
            self.assertTrue(external.is_recording())
            self.assertEqual([], telemetry.spans())
            self.assertNotIn("gen_ai.agent.a2a.request", external.attributes)
            self.assertFalse(observe.enrich_a2a_span(external, "unknown", {}))
            self.assertFalse(observe.enrich_a2a_span(external, "SendMessage", {"unknown": "x"}))
            self.assertFalse(observe.enrich_a2a_span(external, "SubscribeToTask-event",
                                                     {"extension.name": "task-t"}))
            self.assertFalse(observe.enrich_a2a_span(external, "SendMessage", None))
            external.end()
            self.assertFalse(observe.enrich_a2a_span(external, "SendMessage", {}))
            self.assertEqual(1, len(telemetry.spans()))
            self.assertEqual(
                "complaint.update",
                telemetry.spans()[0].attributes["gen_ai.agent.a2at.notification.topic"],
            )

            external = official.start_span("SendMessage")
            borrowed = observe.borrow_a2a_span(external, "SendMessage", {"extension.name": "task-t"})
            self.assertIsNotNone(borrowed)
            self.assertTrue(borrowed.valid)
            borrowed.attributes({"extension.name": "task-t", "task.object": "before"})
            borrowed.attributes({"task.object": "after", "negotiation.id": "invalid"})
            borrowed.attributes({"extension.name": "negotiation-t"})
            borrowed.close()
            borrowed.end()
            self.assertTrue(external.is_recording())
            self.assertEqual(1, len(telemetry.spans()))
            external.end()
            self.assertIsNone(observe.borrow_a2a_span(external, "SendMessage", {}))
            self.assertIsNone(observe.borrow_a2a_span(external, "unknown", {}))
            self.assertIsNone(observe.borrow_a2a_span(external, "SendMessage", {"extension.name": "unknown"}))
            finished = telemetry.spans()
            self.assertEqual(2, len(finished))
            self.assertEqual("before", finished[1].attributes["gen_ai.agent.a2at.task.object"])
            self.assertEqual("task-t", finished[1].attributes["gen_ai.agent.a2at.extension.name"])
            self.assertIsNotNone(borrowed.span_context)

    def test_rejection_diagnostics_name_the_signal_and_attribute_only(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            official = telemetry.tracer_provider.get_tracer("official-a2a")
            external = official.start_span("SendMessage")
            with self.assertLogs("openan_observability_sdk", level="WARNING") as captured:
                observe.trace("SendMessage", SignalKind.CLIENT, {"extension.name": "private-extension"}).end()
                observe.trace("SendMessage", SignalKind.CLIENT, {"extension.name": "task-t"}).end()
                observe.trace("SendMessage", SignalKind.CLIENT, {"extension.name": 1}).end()
                observe.metric("task.count", 1, {"task.type": 12})
                observe.enrich_a2a_span(external, "SendMessage", {"extension.name": "private-extension"})
                observe.enrich_a2a_span(external, "SendMessage", {"private-unknown-key": "x"})
                self.assertIsNone(
                    observe.borrow_a2a_span(external, "SendMessage", {"extension.name": "private-extension"})
                )
            external.end()
            lines = [line.split("WARNING:", 1)[1] for line in captured.output]
            self.assertIn(
                'openan_observability_sdk:Observation trace rejected reason=INVALID_EXTENSION '
                'name="SendMessage" attribute="extension.name"',
                lines,
            )
            self.assertIn(
                'openan_observability_sdk:Observation trace rejected reason=MISSING_REQUIRED_ATTRIBUTE '
                'name="SendMessage" attribute="task.type"',
                lines,
            )
            self.assertIn(
                'openan_observability_sdk:Observation trace rejected reason=INVALID_VALUE '
                'name="SendMessage" attribute="extension.name"',
                lines,
            )
            self.assertIn(
                'openan_observability_sdk:Observation metric rejected reason=INVALID_TYPE '
                'name="task.count" attribute="task.type"',
                lines,
            )
            self.assertIn(
                'openan_observability_sdk:Observation A2A span attributes rejected reason=INVALID_EXTENSION '
                'name="SendMessage" attribute="extension.name"',
                lines,
            )
            self.assertIn(
                'openan_observability_sdk:Observation A2A span attributes rejected reason=INVALID_ATTRIBUTE '
                'name="SendMessage" attribute="private-unknown-key"',
                lines,
            )
            self.assertIn(
                'openan_observability_sdk:Observation A2A span handle rejected reason=INVALID_EXTENSION '
                'name="SendMessage" attribute="extension.name"',
                lines,
            )
            text = "\n".join(lines)
            self.assertNotIn("private-extension", text)
            self.assertNotIn("private-type-value", text)
            # The signal name is an identifier too: control characters are masked and long names are cut.
            with self.assertLogs("openan_observability_sdk", level="WARNING") as captured:
                observe.trace("bad\nname", SignalKind.INTERNAL, {}).end()
            self.assertIn(
                'Observation trace rejected reason=UNKNOWN_SIGNAL name="bad?name"', captured.output[0]
            )


if __name__ == "__main__":
    unittest.main()
