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

import io
import logging
import time
import unittest
from contextlib import contextmanager, redirect_stderr
from datetime import datetime, timezone
from unittest import mock

from opentelemetry.trace import TraceFlags
from support import MemoryTelemetry

from openan_observability_sdk import (
    OPENAN_MARKER_ATTRIBUTE,
    LogSeverity,
    OpenanLoggingHandler,
    SignalKind,
)

TASK = {"extension.name": "task-t", "task.type": "diagnosis"}
STRUCTURED_TASK = {
    "gen_ai.agent.a2at.extension.name": "task-t",
    "gen_ai.agent.a2at.task.type": "diagnosis",
}
VALID_TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
VALID_SPAN_ID = "b7ad6b7169203331"
STANDARD_FIELDS = (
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
)


class _RecordCollector(logging.Filter):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def filter(self, record: logging.LogRecord) -> bool:
        self.records.append(record)
        return True


class _FormattingHandler(logging.Handler):
    """Handler that formats records so ``record.message``/``asctime`` get set."""

    def __init__(self) -> None:
        super().__init__()
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        self.format(record)


@contextmanager
def _quiet_otel_export_logger():
    otel_logger = logging.getLogger("opentelemetry.sdk.logs._internal.export")
    previous_level = otel_logger.level
    otel_logger.setLevel(logging.CRITICAL + 1)
    try:
        yield
    finally:
        otel_logger.setLevel(previous_level)


def _timestamp_ns(value: datetime) -> int:
    delta = value - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000


class LoggingHandlerTest(unittest.TestCase):
    def setUp(self) -> None:
        self._loggers: list[logging.Logger] = []

    def tearDown(self) -> None:
        for logger in self._loggers:
            for handler in list(logger.handlers):
                logger.removeHandler(handler)
                handler.close()
            logger.filters.clear()

    def _logger(self, name: str) -> logging.Logger:
        logger = logging.getLogger(f"openan.test.logging_handler.{name}.{self.id()}")
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        logger.filters.clear()
        logger.setLevel(1)
        logger.propagate = False
        self._loggers.append(logger)
        return logger

    def test_severity_thresholds_and_custom_levels(self):
        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="app", general=True)
            logger = self._logger("severity")
            logger.addHandler(handler)
            logger.log(5, "trace")
            logger.debug("debug")
            logger.info("info")
            logger.warning("warn")
            logger.error("error")
            logger.critical("critical")
            logger.log(60, "above-critical")
            logger.log(45, "between-warn-and-error")
            logs = telemetry.logs()
            self.assertEqual(
                ["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL", "FATAL", "ERROR"],
                [log.severity_text for log in logs],
            )
            self.assertEqual(
                ["trace", "debug", "info", "warn", "error", "critical", "above-critical", "between-warn-and-error"],
                [log.body for log in logs],
            )

    def test_marker_filters_records_and_is_not_exported(self):
        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="app", marker="audit", general=True)
            logger = self._logger("marker")
            logger.addHandler(handler)
            logger.info("plain")
            logger.info("other", extra={OPENAN_MARKER_ATTRIBUTE: "other"})
            logger.info("numeric", extra={OPENAN_MARKER_ATTRIBUTE: 42})
            logger.info("missing value")
            self.assertEqual([], telemetry.logs())

            logger.info(
                "audit %s",
                "record",
                extra={OPENAN_MARKER_ATTRIBUTE: "audit", "task.object": "obj"},
            )
            logger.info("listed", extra={OPENAN_MARKER_ATTRIBUTE: ["audit", "billing"]})
            logger.info("tupled", extra={OPENAN_MARKER_ATTRIBUTE: ("audit",)})
            logger.info("setted", extra={OPENAN_MARKER_ATTRIBUTE: {"audit"}})
            logs = telemetry.logs()
            self.assertEqual(["audit record", "listed", "tupled", "setted"], [log.body for log in logs])
            self.assertEqual({"task.object": "obj"}, dict(logs[0].attributes))
            for log in logs:
                self.assertNotIn(OPENAN_MARKER_ATTRIBUTE, log.attributes)

        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="app", general=True)
            logger = self._logger("marker-opt-in")
            logger.addHandler(handler)
            logger.info("unmarked")
            logger.info("tagged", extra={OPENAN_MARKER_ATTRIBUTE: "anything", "task.object": "obj"})
            logs = telemetry.logs()
            self.assertEqual(["unmarked", "tagged"], [log.body for log in logs])
            self.assertEqual({}, dict(logs[0].attributes))
            self.assertEqual({"task.object": "obj"}, dict(logs[1].attributes))

    def test_structured_mode_exports_event_and_attributes(self):
        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="message", attributes=TASK)
            logger = self._logger("structured")
            logger.addHandler(handler)
            logger.info("structured %s", "body", extra={"task.object": "obj"})
            logger.warning("second", extra={"task.status": "done"})
            logs = telemetry.logs()
            self.assertEqual(2, len(logs))
            first, second = logs
            self.assertEqual("message", first.event_name)
            self.assertEqual("INFO", first.severity_text)
            self.assertEqual("structured body", first.body)
            self.assertEqual(
                {**STRUCTURED_TASK, "gen_ai.agent.a2at.task.object": "obj"},
                dict(first.attributes),
            )
            self.assertEqual("WARN", second.severity_text)
            self.assertEqual(
                {**STRUCTURED_TASK, "gen_ai.agent.a2at.task.status": "done"},
                dict(second.attributes),
            )
            self.assertEqual(0, first.trace_id)
            self.assertEqual(0, first.span_id)

    def test_static_marker_attribute_is_never_exported(self):
        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(
                telemetry.observe,
                event_name="app",
                marker="audit",
                general=True,
                attributes={OPENAN_MARKER_ATTRIBUTE: "audit", "task.object": "obj"},
            )
            logger = self._logger("static-marker-general")
            logger.addHandler(handler)
            logger.info("unmarked")
            logger.info("tagged", extra={OPENAN_MARKER_ATTRIBUTE: "audit"})
            logs = telemetry.logs()
            self.assertEqual(["tagged"], [log.body for log in logs])
            self.assertEqual({"task.object": "obj"}, dict(logs[0].attributes))
            self.assertNotIn(OPENAN_MARKER_ATTRIBUTE, logs[0].attributes)

        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(
                telemetry.observe,
                event_name="message",
                attributes={OPENAN_MARKER_ATTRIBUTE: "audit", **TASK},
            )
            logger = self._logger("static-marker-structured")
            logger.addHandler(handler)
            logger.info("structured")
            logs = telemetry.logs()
            self.assertEqual(1, len(logs))
            self.assertEqual(STRUCTURED_TASK, dict(logs[0].attributes))
            self.assertNotIn(OPENAN_MARKER_ATTRIBUTE, logs[0].attributes)

    def test_structured_mode_does_not_export_timestamp_or_exception(self):
        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="message", attributes=TASK)
            logger = self._logger("structured-exception")
            logger.addHandler(handler)
            before = time.time_ns()
            try:
                raise ValueError("structured failure")
            except ValueError:
                logger.exception("failed %s", "op")
            after = time.time_ns() + 1_000_000
            logs = telemetry.logs()
            self.assertEqual(1, len(logs))
            log = logs[0]
            self.assertEqual("ERROR", log.severity_text)
            self.assertEqual("failed op", log.body)
            self.assertNotIn("structured failure", log.body)
            self.assertEqual(STRUCTURED_TASK, dict(log.attributes))
            self.assertFalse(any(key.startswith("exception.") for key in log.attributes))
            self.assertTrue(before <= log.timestamp <= after)

    def test_general_mode_uses_event_name_timestamp_and_exception(self):
        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="app.audit", general=True)
            logger = self._logger("general")
            collector = _RecordCollector()
            logger.addFilter(collector)
            logger.addHandler(handler)
            logger.info("started %s", "worker", extra={"task.object": "obj"})
            try:
                raise ValueError("bad input")
            except ValueError:
                logger.exception("failed %s", "op")
            logger.error("direct", exc_info=KeyError("missing"))
            logger.error("empty-tuple", exc_info=(None, None, None))
            logs = telemetry.logs()
            self.assertEqual(4, len(logs))

            first, failed, direct, empty = logs
            self.assertEqual("app.audit", first.event_name)
            self.assertEqual("INFO", first.severity_text)
            self.assertEqual("started worker", first.body)
            self.assertEqual({"task.object": "obj"}, dict(first.attributes))
            expected_timestamp = _timestamp_ns(datetime.fromtimestamp(collector.records[0].created, timezone.utc))
            self.assertEqual(expected_timestamp, first.timestamp)

            self.assertEqual("ERROR", failed.severity_text)
            self.assertEqual("failed op", failed.body)
            self.assertNotIn("Traceback", failed.body)
            self.assertEqual("builtins.ValueError", failed.attributes["exception.type"])
            self.assertEqual("builtins.ValueError: bad input", failed.attributes["exception.message"])
            self.assertEqual({"exception.type", "exception.message"}, set(failed.attributes))
            self.assertEqual(
                _timestamp_ns(datetime.fromtimestamp(collector.records[1].created, timezone.utc)),
                failed.timestamp,
            )

            self.assertEqual("builtins.KeyError", direct.attributes["exception.type"])
            self.assertEqual("builtins.KeyError: 'missing'", direct.attributes["exception.message"])
            self.assertEqual({}, dict(empty.attributes))
            self.assertNotIn("exception.type", empty.attributes)

    def test_record_fields_static_attributes_and_standard_fields(self):
        static = {"service.component": "static", "deployment.environment": "test"}
        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(
                telemetry.observe,
                event_name="app",
                general=True,
                attributes=static,
            )
            logger = self._logger("attributes")
            logger.addHandler(handler)
            logger.info(
                "value=%s count=%d",
                7,
                3,
                extra={
                    "service.component": "record",
                    "custom.key": "v",
                    "count": 3,
                    "flag": True,
                    "ratio": 0.5,
                    "tags": ["a", "b"],
                },
            )
            logs = telemetry.logs()
            self.assertEqual(1, len(logs))
            attributes = dict(logs[0].attributes)
            self.assertEqual(
                {
                    "service.component": "record",
                    "deployment.environment": "test",
                    "custom.key": "v",
                    "count": 3,
                    "flag": True,
                    "ratio": 0.5,
                },
                {key: value for key, value in attributes.items() if key != "tags"},
            )
            self.assertEqual(["a", "b"], list(attributes["tags"]))
            self.assertEqual("value=7 count=3", logs[0].body)
            self.assertEqual({"service.component": "static", "deployment.environment": "test"}, static)
            for field in STANDARD_FIELDS:
                self.assertNotIn(field, attributes)

        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="app", general=True)
            logger = self._logger("standard-fields")
            logger.addHandler(_FormattingHandler())
            logger.addHandler(handler)
            logger.warning("formatted %s", "record", extra={"custom.key": "v"}, stack_info=True)
            try:
                raise RuntimeError("synthetic")
            except RuntimeError:
                logger.exception("failed")
            logs = telemetry.logs()
            self.assertEqual(2, len(logs))
            self.assertEqual({"custom.key": "v"}, dict(logs[0].attributes))
            self.assertEqual({"exception.type", "exception.message"}, set(logs[1].attributes))
            for log in logs:
                for field in STANDARD_FIELDS:
                    self.assertNotIn(field, log.attributes)

    def test_trace_ids_are_removed_and_valid_ids_create_remote_context(self):
        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="app", general=True)
            logger = self._logger("trace-ids")
            logger.addHandler(handler)
            logger.info(
                "valid",
                extra={"traceId": VALID_TRACE_ID, "spanId": VALID_SPAN_ID, "task.object": "obj"},
            )
            logger.info(
                "uppercase",
                extra={
                    "traceId": VALID_TRACE_ID.upper(),
                    "spanId": VALID_SPAN_ID.upper(),
                    "task.object": "obj",
                },
            )
            logs = telemetry.logs()
            self.assertEqual(2, len(logs))
            for log in logs:
                self.assertEqual(int(VALID_TRACE_ID, 16), log.trace_id)
                self.assertEqual(int(VALID_SPAN_ID, 16), log.span_id)
                self.assertEqual(int(TraceFlags.SAMPLED), int(log.trace_flags))
                self.assertEqual({"task.object": "obj"}, dict(log.attributes))

            invalid_pairs = [
                (None, None),
                (VALID_TRACE_ID, None),
                (None, VALID_SPAN_ID),
                ("0" * 32, VALID_SPAN_ID),
                (VALID_TRACE_ID, "0" * 16),
                ("0" * 31, VALID_SPAN_ID),
                (VALID_TRACE_ID, "0" * 15),
                ("z" * 32, VALID_SPAN_ID),
                (VALID_TRACE_ID, "g" * 16),
                (" " + VALID_TRACE_ID[1:], VALID_SPAN_ID),
                (int(VALID_TRACE_ID, 16), VALID_SPAN_ID),
                (VALID_TRACE_ID, int(VALID_SPAN_ID, 16)),
                ("", ""),
                (" " * 32, " " * 16),
            ]
            for trace_id, span_id in invalid_pairs:
                with self.subTest(trace_id=trace_id, span_id=span_id):
                    extra: dict[str, object] = {"task.object": "obj"}
                    if trace_id is not None:
                        extra["traceId"] = trace_id
                    if span_id is not None:
                        extra["spanId"] = span_id
                    logger.info("invalid", extra=extra)
            logs = telemetry.logs()[2:]
            self.assertEqual(len(invalid_pairs), len(logs))
            for log in logs:
                self.assertEqual(0, log.trace_id)
                self.assertEqual(0, log.span_id)
                self.assertEqual({"task.object": "obj"}, dict(log.attributes))

    def test_structured_mode_trace_ids(self):
        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="message", attributes=TASK)
            logger = self._logger("structured-trace-ids")
            logger.addHandler(handler)
            logger.info("valid", extra={"traceId": VALID_TRACE_ID, "spanId": VALID_SPAN_ID})
            logger.info("invalid", extra={"traceId": "not-hex", "spanId": "0" * 16})
            logs = telemetry.logs()
            self.assertEqual(2, len(logs))
            self.assertEqual(int(VALID_TRACE_ID, 16), logs[0].trace_id)
            self.assertEqual(int(VALID_SPAN_ID, 16), logs[0].span_id)
            self.assertEqual(STRUCTURED_TASK, dict(logs[0].attributes))
            self.assertEqual(0, logs[1].trace_id)
            self.assertEqual(0, logs[1].span_id)
            self.assertEqual(STRUCTURED_TASK, dict(logs[1].attributes))

    def test_context_selection_for_general_and_structured_modes(self):
        with MemoryTelemetry() as telemetry:
            general = OpenanLoggingHandler(telemetry.observe, event_name="app", general=True)
            logger = self._logger("context-general")
            logger.addHandler(general)
            span = telemetry.observe.trace("SendMessage", SignalKind.CLIENT, TASK)
            with span.make_current():
                logger.info("current")
                logger.info("current beats remote", extra={"traceId": VALID_TRACE_ID, "spanId": VALID_SPAN_ID})
            logger.info("remote", extra={"traceId": VALID_TRACE_ID, "spanId": VALID_SPAN_ID})
            span.end()
            logs = telemetry.logs()
            self.assertEqual(3, len(logs))
            self.assertEqual(span.span_context.trace_id, logs[0].trace_id)
            self.assertEqual(span.span_context.span_id, logs[0].span_id)
            self.assertEqual(span.span_context.trace_id, logs[1].trace_id)
            self.assertEqual(span.span_context.span_id, logs[1].span_id)
            self.assertEqual(int(VALID_TRACE_ID, 16), logs[2].trace_id)
            self.assertEqual(int(VALID_SPAN_ID, 16), logs[2].span_id)

        with MemoryTelemetry() as telemetry:
            structured = OpenanLoggingHandler(telemetry.observe, event_name="message", attributes=TASK)
            logger = self._logger("context-structured")
            logger.addHandler(structured)
            span = telemetry.observe.trace("SendMessage", SignalKind.CLIENT, TASK)
            logger.info("remote", extra={"traceId": VALID_TRACE_ID, "spanId": VALID_SPAN_ID})
            with span.make_current():
                logger.info("current")
                logger.info("remote beats current", extra={"traceId": VALID_TRACE_ID, "spanId": VALID_SPAN_ID})
            span.end()
            logs = telemetry.logs()
            self.assertEqual(3, len(logs))
            self.assertEqual(int(VALID_TRACE_ID, 16), logs[0].trace_id)
            self.assertEqual(int(VALID_SPAN_ID, 16), logs[0].span_id)
            self.assertEqual(span.span_context.trace_id, logs[1].trace_id)
            self.assertEqual(span.span_context.span_id, logs[1].span_id)
            self.assertEqual(int(VALID_TRACE_ID, 16), logs[2].trace_id)
            self.assertEqual(int(VALID_SPAN_ID, 16), logs[2].span_id)

    def test_export_failures_do_not_reach_the_caller(self):
        with MemoryTelemetry() as telemetry:
            general = OpenanLoggingHandler(telemetry.observe, event_name="app", general=True)
            logger = self._logger("export-failure-general")
            logger.addHandler(general)
            calls: list[logging.LogRecord] = []
            general.handleError = calls.append  # type: ignore[method-assign]
            with mock.patch.object(
                telemetry.observe,
                "log_record",
                side_effect=RuntimeError("synthetic general export failure"),
            ):
                logger.info("must not raise")
            self.assertEqual(1, len(calls))
            self.assertEqual("must not raise", calls[0].getMessage())

            structured = OpenanLoggingHandler(telemetry.observe, event_name="message", attributes=TASK)
            logger2 = self._logger("export-failure-structured")
            logger2.addHandler(structured)
            calls2: list[logging.LogRecord] = []
            structured.handleError = calls2.append  # type: ignore[method-assign]
            with mock.patch.object(
                telemetry.observe,
                "log",
                side_effect=RuntimeError("synthetic structured export failure"),
            ):
                logger2.error("must not raise either")
            self.assertEqual(1, len(calls2))
            self.assertEqual("must not raise either", calls2[0].getMessage())

    def test_handle_error_respects_raise_exceptions(self):
        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="app", general=True)
            logger = self._logger("handle-error")
            logger.addHandler(handler)
            with mock.patch.object(
                telemetry.observe,
                "log_record",
                side_effect=RuntimeError("synthetic export failure"),
            ):
                quiet_stderr = io.StringIO()
                with mock.patch.object(logging, "raiseExceptions", False), redirect_stderr(quiet_stderr):
                    logger.info("quiet failure")
                self.assertEqual("", quiet_stderr.getvalue())

                noisy_stderr = io.StringIO()
                with mock.patch.object(logging, "raiseExceptions", True), redirect_stderr(noisy_stderr):
                    logger.info("noisy failure")
                output = noisy_stderr.getvalue()
                self.assertIn("--- Logging error ---", output)
                self.assertIn("synthetic export failure", output)

    def test_records_rejected_by_sdk_do_not_raise(self):
        with MemoryTelemetry() as telemetry:
            general = OpenanLoggingHandler(telemetry.observe, event_name="app", general=True)
            logger = self._logger("rejected-general")
            logger.addHandler(general)
            logger.info("nested", extra={"nested": {"a": 1}})
            logger.info("none-value", extra={"key": None})
            logger.info("accepted", extra={"task.object": "obj"})
            logs = telemetry.logs()
            self.assertEqual(1, len(logs))
            self.assertEqual("accepted", logs[0].body)

            structured = OpenanLoggingHandler(telemetry.observe, event_name="message", attributes=TASK)
            logger2 = self._logger("rejected-structured")
            logger2.addHandler(structured)
            logger2.info("disallowed", extra={"not.in.catalog": "value"})
            logger2.info("allowed", extra={"task.object": "obj"})
            logs = telemetry.logs()
            self.assertEqual(2, len(logs))
            self.assertEqual("allowed", logs[1].body)
            self.assertEqual(
                {**STRUCTURED_TASK, "gen_ai.agent.a2at.task.object": "obj"},
                dict(logs[1].attributes),
            )

    def test_closed_sdk_does_not_raise(self):
        telemetry = MemoryTelemetry()
        closed = False
        try:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="app", general=True)
            logger = self._logger("closed-sdk")
            logger.addHandler(handler)
            logger.info("before close")
            self.assertEqual(1, len(telemetry.logs()))
            telemetry.close()
            closed = True
            with _quiet_otel_export_logger():
                logger.info("after close")
            self.assertEqual(1, len(telemetry.logs()))
        finally:
            if not closed:
                telemetry.close()

    def test_close_detaches_handler_without_closing_sdk(self):
        telemetry = MemoryTelemetry()
        try:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="app", general=True)
            logger = self._logger("close")
            logger.addHandler(handler)
            logger.info("before close")
            self.assertEqual(1, len(telemetry.logs()))
            handler.close()
            handler.close()
            logger.info("after close")
            self.assertEqual(1, len(telemetry.logs()))

            replacement = OpenanLoggingHandler(telemetry.observe, event_name="app", general=True)
            logger.addHandler(replacement)
            logger.info("after replacement")
            self.assertEqual(2, len(telemetry.logs()))
            telemetry.observe.log_record(LogSeverity.INFO, "direct after handler close")
            self.assertEqual(3, len(telemetry.logs()))
        finally:
            telemetry.close()

    def test_reentrant_export_is_suppressed(self):
        with MemoryTelemetry() as telemetry:
            handler = OpenanLoggingHandler(telemetry.observe, event_name="app", general=True)
            logger = self._logger("reentrant")
            logger.addHandler(handler)
            original = telemetry.observe.log_record
            calls: list[str] = []

            def reentrant_log_record(*args, **kwargs):
                calls.append(args[1])
                logger.info("nested record")
                return original(*args, **kwargs)

            with mock.patch.object(
                telemetry.observe,
                "log_record",
                side_effect=reentrant_log_record,
            ):
                logger.info("outer record")
            self.assertEqual(["outer record"], calls)
            self.assertEqual(["outer record"], [log.body for log in telemetry.logs()])

    def test_constructor_validation_and_handler_level(self):
        with MemoryTelemetry() as telemetry:
            observe = telemetry.observe
            for invalid_observe in (None, object(), mock.Mock()):
                with self.subTest(observe=invalid_observe), self.assertRaises(TypeError):
                    OpenanLoggingHandler(invalid_observe, event_name="app")  # type: ignore[arg-type]
            for event_name in ("", "   ", None):
                with self.subTest(event_name=event_name), self.assertRaises(ValueError):
                    OpenanLoggingHandler(observe, event_name=event_name)  # type: ignore[arg-type]
            for marker in ("", "   ", 123):
                with self.subTest(marker=marker), self.assertRaises(ValueError):
                    OpenanLoggingHandler(observe, event_name="app", marker=marker)  # type: ignore[arg-type]
            with self.assertRaises(TypeError):
                OpenanLoggingHandler(observe, event_name="app", attributes=[("a", "b")])  # type: ignore[arg-type]

            handler = OpenanLoggingHandler(observe, event_name="app", general=True)
            handler.setLevel(logging.WARNING)
            logger = self._logger("handler-level")
            logger.addHandler(handler)
            logger.debug("debug filtered by handler")
            logger.info("info filtered by handler")
            logger.warning("warning exported")
            logs = telemetry.logs()
            self.assertEqual(["warning exported"], [log.body for log in logs])
            self.assertEqual("WARN", logs[0].severity_text)


if __name__ == "__main__":
    unittest.main()
