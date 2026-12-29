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

"""Export a workflow trace, log, and metric to a TLS or mTLS Collector.

Environment variables:

- ``OPENAN_EXAMPLE_ENDPOINT``: Collector or TLS gateway endpoint, for example
  ``https://127.0.0.1:4318`` for HTTP/protobuf or ``https://127.0.0.1:4317``
  for gRPC. The default is ``https://127.0.0.1:4318``.
- ``OPENAN_EXAMPLE_PROTOCOL``: ``http/protobuf`` (default) or ``grpc``.
- ``OPENAN_EXAMPLE_CA``: PEM CA bundle that signed the server certificate.
- ``OPENAN_EXAMPLE_CLIENT_CERT`` and ``OPENAN_EXAMPLE_CLIENT_KEY``: optional
  PEM client certificate and private key for mTLS; supply both or neither.
- ``OPENAN_EXAMPLE_BEARER_TOKEN``: optional value for ``Authorization: Bearer``.
- ``OPENAN_EXAMPLE_API_KEY``: optional value for ``x-openan-api-key``.

For a plaintext Collector, use ``http://127.0.0.1:4318`` and leave the CA and
client variables unset. The repository's ``scripts/integration_smoke.py``
starts disposable TLS/mTLS Collectors and an authentication gateway that this
example can target.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from openan_observability_sdk import LogSeverity, ObservabilitySdk, SdkConfig, SignalKind


def main() -> int:
    endpoint = os.environ.get("OPENAN_EXAMPLE_ENDPOINT", "https://127.0.0.1:4318")
    protocol = os.environ.get("OPENAN_EXAMPLE_PROTOCOL", "http/protobuf")
    options: dict[str, Any] = {}
    ca = os.environ.get("OPENAN_EXAMPLE_CA")
    if ca:
        options["trusted_certificate"] = Path(ca)
    client_cert = os.environ.get("OPENAN_EXAMPLE_CLIENT_CERT")
    client_key = os.environ.get("OPENAN_EXAMPLE_CLIENT_KEY")
    if client_cert and client_key:
        options["client_certificate"] = Path(client_cert)
        options["client_private_key"] = Path(client_key)
    headers: dict[str, str] = {}
    bearer_token = os.environ.get("OPENAN_EXAMPLE_BEARER_TOKEN")
    if bearer_token:
        headers["Authorization"] = f"Bearer {bearer_token}"
    api_key = os.environ.get("OPENAN_EXAMPLE_API_KEY")
    if api_key:
        headers["x-openan-api-key"] = api_key
    if headers:
        options["headers"] = headers

    config = SdkConfig(
        service_name="openan-collector-tls-example",
        endpoint=endpoint,
        protocol=protocol,
        metric_interval=0.5,
        export_timeout=5.0,
        **options,
    )
    workflow_attributes = {
        "workflow.id": "example",
        "workflow.type": "demo",
        "workflow.status": "completed",
        "workflow.automated": True,
    }
    with ObservabilitySdk.start(config) as sdk:
        observe = sdk.observe()
        with observe.trace("workflow", SignalKind.INTERNAL, workflow_attributes) as span:
            with span.make_current():
                observe.log(
                    "workflow",
                    LogSeverity.INFO,
                    "collector TLS example",
                    {
                        "workflow.id": "example",
                        "workflow.type": "demo",
                        "workflow.status": "completed",
                    },
                    span=span,
                )
                observe.metric(
                    "workflow.count",
                    1,
                    {"workflow.type": "demo", "workflow.status": "completed"},
                    span=span,
                )
                span.ok()
        if not sdk.flush(timeout=15):
            print(
                "flush failed or timed out; check the endpoint, CA, client certificate, headers, and Collector logs",
                file=sys.stderr,
            )
            return 1
    print(f"exported workflow trace, log, and metric to {endpoint} ({protocol})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
