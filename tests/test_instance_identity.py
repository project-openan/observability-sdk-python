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

import os
import unittest
from unittest.mock import patch

from openan_observability_sdk.sdk import ObservabilitySdk


class InstanceIdentityTest(unittest.TestCase):
    def test_provider_identity_and_environment_override(self):
        with patch.dict(os.environ, {"OTEL_RESOURCE_ATTRIBUTES": ""}):
            a, b = ObservabilitySdk.start(), ObservabilitySdk.start()
            try:
                first = a._tracer_provider.resource.attributes["service.instance.id"]
                self.assertNotEqual(first, b._tracer_provider.resource.attributes["service.instance.id"])
                self.assertEqual(first, a._meter_provider._sdk_config.resource.attributes["service.instance.id"])
            finally:
                a.close()
                b.close()
        with patch.dict(os.environ, {"OTEL_RESOURCE_ATTRIBUTES": "service.instance.id=provided"}):
            sdk = ObservabilitySdk.start()
            try:
                self.assertEqual("provided", sdk._tracer_provider.resource.attributes["service.instance.id"])
            finally:
                sdk.close()
