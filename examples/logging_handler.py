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

"""Export opted-in standard-library log records through the SDK.

Run against the default local OTLP endpoint, or configure ``OTEL_EXPORTER_OTLP_*``
environment variables before starting the example:

    python examples/logging_handler.py
"""

import logging

from openan_observability_sdk import (
    OPENAN_MARKER_ATTRIBUTE,
    ObservabilitySdk,
    OpenanLoggingHandler,
    SdkConfig,
    SignalKind,
)

TASK = {"extension.name": "task-t", "task.type": "diagnosis"}


def main() -> int:
    config = SdkConfig(service_name="logging-handler-example")
    with ObservabilitySdk.start(config) as sdk:
        observe = sdk.observe()
        # Structured mode exports the "message" event; static attributes supply
        # the fields the message definition requires.
        structured = OpenanLoggingHandler(
            observe,
            event_name="message",
            marker="audit",
            attributes=TASK,
        )
        # General mode adds the record timestamp and exception (type/message only).
        general = OpenanLoggingHandler(
            observe,
            event_name="app.audit",
            marker="audit",
            general=True,
        )
        logger = logging.getLogger("openan-logging-example")
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        logger.addHandler(structured)
        logger.addHandler(general)
        try:
            with observe.trace(
                "workflow",
                SignalKind.INTERNAL,
                {
                    "workflow.id": "wf-001",
                    "workflow.type": "fault-diagnosis",
                    "workflow.status": "running",
                    "workflow.automated": True,
                },
            ) as span:
                span_context = span.span_context
                with span.make_current():
                    logger.info(
                        "task accepted: %s",
                        "t-1",
                        extra={
                            OPENAN_MARKER_ATTRIBUTE: "audit",
                            "task.object": "t-1",
                            "task.status": "running",
                        },
                    )
                # Records emitted outside the current span can carry its W3C
                # traceId/spanId. The handler removes them from the exported
                # attributes and uses them as a remote parent context instead.
                if span_context is not None:
                    logger.warning(
                        "task finished: %s",
                        "t-1",
                        extra={
                            OPENAN_MARKER_ATTRIBUTE: "audit",
                            "task.object": "t-1",
                            "task.status": "completed",
                            "traceId": f"{span_context.trace_id:032x}",
                            "spanId": f"{span_context.span_id:016x}",
                        },
                    )
                span.ok()

            # Not exported: the record has no matching marker.
            logger.info("unmarked record", extra={"task.object": "t-2"})
            try:
                raise RuntimeError("diagnosis failed")
            except RuntimeError:
                # General mode exports exception.type/exception.message only;
                # structured mode exports the record without exception fields.
                logger.exception(
                    "diagnosis failed for %s",
                    "t-3",
                    extra={OPENAN_MARKER_ATTRIBUTE: "audit", "task.object": "t-3"},
                )
        finally:
            # Detach and close handlers before flushing or closing the SDK.
            logger.removeHandler(structured)
            logger.removeHandler(general)
            structured.close()
            general.close()
        # flush() uses a hard deadline; True means the providers flushed, not
        # that a backend stored the data.
        flushed = sdk.flush(timeout=10)
        print(f"flushed={flushed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
