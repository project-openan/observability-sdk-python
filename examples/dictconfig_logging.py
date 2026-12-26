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

"""Configure OpenanLoggingHandler through logging.config.dictConfig.

The custom handler factory (``"()"``) receives the ``observe`` facade and the
handler options directly from the dictConfig mapping. Standard-library
``LogRecord`` fields stay on the console handler; only opted-in records reach
OpenAN.

Run against the default local OTLP endpoint, or configure
``OTEL_EXPORTER_OTLP_*`` environment variables before starting the example:

    python examples/dictconfig_logging.py
"""

import logging
import logging.config

from openan_observability_sdk import (
    OPENAN_MARKER_ATTRIBUTE,
    Observability,
    ObservabilitySdk,
    OpenanLoggingHandler,
    SdkConfig,
    SignalKind,
)

LOGGER_NAME = "framework-example"


def configure_logging(observe: Observability) -> logging.Logger:
    """Install console and OpenAN handlers through dictConfig."""

    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "plain": {
                    "format": "%(asctime)s %(levelname)s %(name)s: %(message)s",
                },
            },
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": "plain",
                    "level": "INFO",
                },
                # dictConfig calls the class with these keyword arguments. Do
                # not add formatter/level keys here: OpenanLoggingHandler does
                # not accept them as constructor arguments.
                "openan_workflow": {
                    "()": OpenanLoggingHandler,
                    "observe": observe,
                    "event_name": "workflow",
                    "marker": "OPENAN",
                },
                "openan_audit": {
                    "()": OpenanLoggingHandler,
                    "observe": observe,
                    "event_name": "app.audit",
                    "marker": "AUDIT",
                    "general": True,
                },
            },
            "loggers": {
                LOGGER_NAME: {
                    "handlers": ["console", "openan_workflow", "openan_audit"],
                    "level": "INFO",
                    "propagate": False,
                },
            },
        }
    )
    return logging.getLogger(LOGGER_NAME)


def detach_openan_handlers(logger: logging.Logger) -> None:
    """Detach and close only the OpenAN handlers before flushing the SDK."""

    for handler in list(logger.handlers):
        if isinstance(handler, OpenanLoggingHandler):
            logger.removeHandler(handler)
            handler.close()


def main() -> int:
    config = SdkConfig(service_name="dictconfig-logging-example")
    with ObservabilitySdk.start(config) as sdk:
        observe = sdk.observe()
        logger = configure_logging(observe)
        try:
            with observe.trace(
                "workflow",
                SignalKind.INTERNAL,
                {
                    "workflow.id": "wf-dictconfig",
                    "workflow.type": "fault-diagnosis",
                    "workflow.status": "running",
                    "workflow.automated": True,
                },
            ) as span:
                with span.make_current():
                    logger.info(
                        "workflow started",
                        extra={
                            OPENAN_MARKER_ATTRIBUTE: "OPENAN",
                            "workflow.id": "wf-dictconfig",
                            "workflow.type": "fault-diagnosis",
                            "workflow.status": "running",
                            "business.domain": "network-operations",
                        },
                    )
                span.ok()

            logger.info(
                "request accepted",
                extra={
                    OPENAN_MARKER_ATTRIBUTE: "AUDIT",
                    "app.component": "gateway",
                    "http.route": "/workflows",
                },
            )
            try:
                raise RuntimeError("upstream timed out")
            except RuntimeError:
                # The general handler records the exception type and message.
                logger.exception(
                    "request failed",
                    extra={OPENAN_MARKER_ATTRIBUTE: "AUDIT", "app.component": "gateway"},
                )

            # This record has no matching marker, so neither OpenAN handler
            # exports it; it still reaches the console handler.
            logger.info("not exported by OpenAN", extra={"app.component": "gateway"})

            if not sdk.flush(timeout=10):
                raise RuntimeError("OTLP flush failed or timed out")
        finally:
            detach_openan_handlers(logger)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
