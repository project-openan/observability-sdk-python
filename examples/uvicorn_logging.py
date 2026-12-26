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

"""Serve a minimal ASGI app with uvicorn and export its logs through OpenAN.

Configure ``uvicorn``, ``uvicorn.error``, ``uvicorn.access`` and the
application logger with ``logging.config.dictConfig`` before starting uvicorn,
then pass ``log_config=None`` so uvicorn keeps that configuration.

Run against the default local OTLP endpoint, or configure
``OTEL_EXPORTER_OTLP_*`` environment variables before starting the example:

    python examples/uvicorn_logging.py

Then open http://127.0.0.1:8000/health in another terminal.
"""

import logging
import logging.config
from collections.abc import Awaitable, Callable
from typing import Any

import uvicorn

from openan_observability_sdk import (
    Observability,
    ObservabilitySdk,
    OpenanLoggingHandler,
    SdkConfig,
    SignalKind,
)

APP_LOGGER_NAME = "uvicorn-example"

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]
AsgiApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def configure_logging(observe: Observability) -> None:
    """Configure uvicorn and application loggers for console and OpenAN output."""

    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "plain": {"format": "%(levelname)s: %(message)s"},
            },
            "handlers": {
                "default": {
                    "class": "logging.StreamHandler",
                    "formatter": "plain",
                    "level": "INFO",
                },
                # General mode forwards the timestamp and any extra fields.
                # Uvicorn's own records carry no extra fields, so their
                # formatted message is the exported body.
                "openan_uvicorn": {
                    "()": OpenanLoggingHandler,
                    "observe": observe,
                    "event_name": "uvicorn",
                    "general": True,
                },
                "openan_access": {
                    "()": OpenanLoggingHandler,
                    "observe": observe,
                    "event_name": "uvicorn.access",
                    "general": True,
                },
                "openan_app": {
                    "()": OpenanLoggingHandler,
                    "observe": observe,
                    "event_name": "app.request",
                    "general": True,
                },
            },
            "loggers": {
                "uvicorn": {
                    "handlers": ["default", "openan_uvicorn"],
                    "level": "INFO",
                    "propagate": False,
                },
                "uvicorn.error": {
                    "handlers": [],
                    "level": "INFO",
                    "propagate": True,
                },
                "uvicorn.access": {
                    "handlers": ["default", "openan_access"],
                    "level": "INFO",
                    "propagate": False,
                },
                APP_LOGGER_NAME: {
                    "handlers": ["default", "openan_app"],
                    "level": "INFO",
                    "propagate": False,
                },
            },
        }
    )


def create_app(observe: Observability) -> AsgiApp:
    """Return a small ASGI app that emits one application log and one trace."""

    logger = logging.getLogger(APP_LOGGER_NAME)

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        method = scope.get("method", "GET")
        path = scope.get("path", "/")
        with observe.trace(
            "workflow",
            SignalKind.INTERNAL,
            {
                "workflow.id": "wf-uvicorn",
                "workflow.type": "http-request",
                "workflow.status": "running",
                "workflow.automated": True,
            },
        ) as span:
            with span.make_current():
                logger.info(
                    "request received",
                    extra={"http.method": method, "http.route": path},
                )
            body = b"ok\n"
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", b"text/plain"),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            span.ok()

    return app


def detach_openan_handlers() -> None:
    """Detach and close OpenAN handlers before flushing the SDK."""

    for name in ("uvicorn", "uvicorn.access", APP_LOGGER_NAME):
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            if isinstance(handler, OpenanLoggingHandler):
                logger.removeHandler(handler)
                handler.close()


def main() -> int:
    config = SdkConfig(service_name="uvicorn-logging-example")
    with ObservabilitySdk.start(config) as sdk:
        observe = sdk.observe()
        configure_logging(observe)
        try:
            # log_config=None keeps the dictConfig setup above; otherwise
            # uvicorn installs its own logging configuration.
            uvicorn.run(
                create_app(observe),
                host="127.0.0.1",
                port=8000,
                log_config=None,
                lifespan="off",
            )
        finally:
            detach_openan_handlers()
        if not sdk.flush(timeout=10):
            raise RuntimeError("OTLP flush failed or timed out")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
