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

"""Optional OpenAN observability for the A2A Python SDK."""

from openan_observability_sdk_a2a.options import A2AEnrichmentOptions
from openan_observability_sdk_a2a.plugin import OpenanEnrichmentPlugin, create_a2a_plugin
from openan_observability_sdk_a2a.wrappers import (
    OpenanA2ARequestHandler,
    OpenanA2ATransport,
    observe_a2a_request_handler,
    observe_a2a_transport,
)

__all__ = [
    "A2AEnrichmentOptions",
    "OpenanA2ARequestHandler",
    "OpenanA2ATransport",
    "OpenanEnrichmentPlugin",
    "create_a2a_plugin",
    "observe_a2a_request_handler",
    "observe_a2a_transport",
]
