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

import ssl
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runtime_support import FakeLogExporter, FakeMetricExporter, FakeSpanExporter

from openan_observability_sdk import ObservabilitySdk, SdkConfig

CERTIFICATE_PEM = """-----BEGIN CERTIFICATE-----
MIIDCTCCAfGgAwIBAgIUePkBODa0S7EPMExOVwhMKhAsa6swDQYJKoZIhvcNAQEL
BQAwFDESMBAGA1UEAwwJbG9jYWxob3N0MB4XDTI2MTIyMjAyMDgzOFoXDTM2MTIx
OTAyMDgzOFowFDESMBAGA1UEAwwJbG9jYWxob3N0MIIBIjANBgkqhkiG9w0BAQEF
AAOCAQ8AMIIBCgKCAQEAxogs1ndeQb/g1KZXcLEWtxh1l6i9gJp+Z359OsKRPpQj
EWyyVMqth0PzXXfcoBUrZYezCt/HObWqyeWxW8IpeVICW/EXVy97JlfFmazL0rWO
hZIBZT6wF4b/v1qLnaNTQlMcXm3jhRi+QlczMGiy9MOaUe67JXVSyQC+cRvHyaXC
BXDFRmq7OEkhvFOlmzoA2GyjWviPj7hVjGAb2GtDT2FlDShPYzJCsBNTMcf9ISLY
5g30rQy2w22EOSniiTb36RnhNtUIPP4c7tLu7APCo5EeIrkVMwIHOZPCPqai+F81
xB29YXn9jyAdINsbPRUR6m0S8BwaMaY7WB736EDZtwIDAQABo1MwUTAdBgNVHQ4E
FgQU2CpprUR/JFo0bfd6Wru9VRcLsVYwHwYDVR0jBBgwFoAU2CpprUR/JFo0bfd6
Wru9VRcLsVYwDwYDVR0TAQH/BAUwAwEB/zANBgkqhkiG9w0BAQsFAAOCAQEAAzcn
rdS3utnadTj6BzVBzVF/j6SDQkY9JGAhsLbJMWu5cYyI3Ou+zsq6bT7dttMjxkBy
+37/1DTeuYyzJ+1n2+m5ewMWOF5x3S76Bq8UF8BMjDfombmEAqaqZUhJ1weV+l0K
cWcjMhoK4oVDrgg+YL94AzFgfXsxp6g/aVZEkiv2GU2Cc6nHbISI6BYpRcYGiUu/
Bx7wX4JiTLKoo7cRjMEAoO4Tk3pRkzlIT01j72vgQOUR+0YnC/ZG7akBzePcNT9J
6jKeM7jGv3ghE7FopJRBBaHJq2QUWZUbd3YeaJvH5/t9w3W3OZ2W+O1K0TRUL1Oj
mhbgcTrlYiAlfkSjqQ==
-----END CERTIFICATE-----
"""

PRIVATE_KEY_PEM = """-----BEGIN PRIVATE KEY-----
MIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKgwggSkAgEAAoIBAQDGiCzWd15Bv+DU
pldwsRa3GHWXqL2Amn5nfn06wpE+lCMRbLJUyq2HQ/Ndd9ygFStlh7MK38c5tarJ
5bFbwil5UgJb8RdXL3smV8WZrMvStY6FkgFlPrAXhv+/Woudo1NCUxxebeOFGL5C
VzMwaLL0w5pR7rsldVLJAL5xG8fJpcIFcMVGars4SSG8U6WbOgDYbKNa+I+PuFWM
YBvYa0NPYWUNKE9jMkKwE1Mxx/0hItjmDfStDLbDbYQ5KeKJNvfpGeE21Qg8/hzu
0u7sA8KjkR4iuRUzAgc5k8I+pqL4XzXEHb1hef2PIB0g2xs9FRHqbRLwHBoxpjtY
HvfoQNm3AgMBAAECggEASO8F6dP4YJco9XYWcWPdQG5P5OMsmu4mucaSIuAPk7nA
GEqiSNwcW7Du2suJ1ZVxV98+OyRygBTpJTqoqVju+47RJw2u0Wy0BSYBha8hQctJ
DHDS6mrZLgt+MMIGwGab06XMqjQcfWzVmHGIcKRF+f1R1/+n6N7tBsKrM8pM3xrL
pcA61sxvNWmemoOmY5Hr7OKgUC2xVDNzcGedmA4N1pNn8JrzDbatwKmQchYSpB4j
5hcPbAtbYtjzSU/RJDcWwZy8HBIJml6rOGDflUlZT5wQDzgnscUeOAAkurIUwIzj
5Rd9XqIUuWAjJKTatWqeai85CBXojE03QZ9tHfIXwQKBgQD1x9PU9ROVyoxLEERH
DNHbpTKd6ZeTGdXng7lGAsOYnUhea7rQ7iqg9u/n/lDom1WsaNr76LroT10v0JfU
DcEb1hUyRg84Z6c512QOLfs/ZZ10QjOsyHunTwQ5L3/1n4rTAp6IfCYMMeNIJKub
KncXbZwUtIhMfM+6DwznYv3EGQKBgQDOyWq+ppUNKnF4wpP5d08Dp7HSNF3dhQSA
c6EzJzwrF9Iu82YN8/gn4EZpKcibMrpqwODpVlhHAhMSVQ7RvwqP+iR6nhw4Ey2S
VVvS8GGW7JLSYAecHVIaXVRStzUk1XkxRSPSXoHiWy/arRN6hPizc1tbo+tppc4s
Z2jtoTbGTwKBgQD0cRWBS217IMN/NGJzt5BQP3CkFVqm9p8DbsKpmr4l3ufG4KYg
fX7wMChSN2EIttTycCa7O7AItEYd8/vM7xEMOlNCeONSWeS7Zjkg0SJ83vdGVUFH
qu0wbSnqJg/BnjdXvdcmLzM4FbXSXoY+AHIJXv5IqXSVfdyrU6SlzJJOoQKBgHU3
29ii2U8TRitsMTFynkm2H6jGoobVxk2CPlie3w6WfEC9HJbAO2VvTrqCQwMm6GFn
YJckqPnnhSQZL0NahgRDibYwNlLbHDQdSuXx+X/yLvAuG2I1hLsJOKmCzQ9KK17w
kHPJutqzUhclkSscgVZIB/uUmffTU2H8ZJB/mGslAoGBALXcGRf6w9pLtgngXMdR
mf6j8hWrcUrdfbqt3rrqUffOelTNgy1aQnwyzNJA0G6abcizAADsRtZ47L4mdSKY
SEls2hcXI+tPIpjab8f72HvEw9CsG2WwXcjKGzDPZAR+NpIbMJBZc0rSfBmOfGkI
2lJ49AFXm8NScbqPk/ajqj4Z
-----END PRIVATE KEY-----
"""


class CertificateConfigTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.pem_bytes = CERTIFICATE_PEM.encode("ascii")
        self.pem_path = self.root / "ca.pem"
        self.pem_path.write_bytes(self.pem_bytes)
        self.der_path = self.root / "ca.der"
        self.der_path.write_bytes(ssl.PEM_cert_to_DER_cert(CERTIFICATE_PEM))
        self.key_path = self.root / "key.pem"
        self.key_path.write_bytes(PRIVATE_KEY_PEM.encode("ascii"))

    def test_pem_and_bundle_ca_are_accepted_without_temporary_files(self):
        resolved = SdkConfig(
            endpoint="https://localhost:4317", trusted_certificate=self.pem_path
        ).resolve({})
        self.assertEqual(self.pem_path, resolved.trusted_certificate)
        self.assertEqual(self.pem_bytes, resolved.trusted_certificate_data)
        self.assertIsNone(resolved.temporary_certificate)

        bundle_bytes = self.pem_bytes + self.pem_bytes
        bundle_path = self.root / "bundle.pem"
        bundle_path.write_bytes(bundle_bytes)
        resolved = SdkConfig(
            endpoint="https://localhost:4317", trusted_certificate=bundle_path
        ).resolve({})
        self.assertEqual(bundle_bytes, resolved.trusted_certificate_data)
        self.assertIsNone(resolved.temporary_certificate)

        resolved = SdkConfig(endpoint="https://localhost:4317").resolve(
            {"OTEL_EXPORTER_OTLP_CERTIFICATE": str(self.pem_path)}
        )
        self.assertEqual(self.pem_path, resolved.trusted_certificate)
        self.assertEqual(self.pem_bytes, resolved.trusted_certificate_data)
        self.assertIsNone(resolved.temporary_certificate)

    def test_der_ca_is_accepted_and_converted_to_pem(self):
        for explicit in (True, False):
            with self.subTest(explicit=explicit):
                if explicit:
                    resolved = SdkConfig(
                        endpoint="https://localhost:4317", trusted_certificate=self.der_path
                    ).resolve({})
                else:
                    resolved = SdkConfig(endpoint="https://localhost:4317").resolve(
                        {"OTEL_EXPORTER_OTLP_CERTIFICATE": str(self.der_path)}
                    )
                self.assertEqual(self.der_path, resolved.trusted_certificate)
                self.assertEqual(self.pem_bytes, resolved.trusted_certificate_data)
                temporary = resolved.temporary_certificate
                self.assertIsNotNone(temporary)
                self.assertNotEqual(self.der_path, temporary)
                self.assertEqual(self.pem_bytes, temporary.read_bytes())
                temporary.unlink()
                self.assertFalse(temporary.exists())

    def test_invalid_trusted_certificates_are_rejected(self):
        label = 'Invalid OTLP trusted certificate (option "trusted_certificate")'
        for name, content, detail in (
            ("invalid.der", b"not a certificate", "the file is not a usable PEM or DER certificate"),
            ("empty.der", b"", "cannot read the configured file"),
            (
                "broken.pem",
                b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n",
                "the file is not a usable PEM certificate",
            ),
        ):
            path = self.root / name
            path.write_bytes(content)
            with self.subTest(name=name):
                with self.assertRaises(ValueError) as caught:
                    SdkConfig(
                        endpoint="https://localhost:4317", trusted_certificate=path
                    ).resolve({})
                self.assertEqual(f"{label}: {detail}", str(caught.exception))

    def test_client_certificate_and_key_remain_pem_only(self):
        resolved = SdkConfig(
            endpoint="https://localhost:4317",
            client_certificate=self.pem_path,
            client_private_key=self.key_path,
        ).resolve({})
        self.assertEqual(self.pem_bytes, resolved.client_certificate_data)
        self.assertEqual(PRIVATE_KEY_PEM.encode("ascii"), resolved.client_private_key_data)
        with self.assertRaises(ValueError) as caught:
            SdkConfig(
                endpoint="https://localhost:4317",
                client_certificate=self.der_path,
                client_private_key=self.key_path,
            ).resolve({})
        self.assertEqual(
            'Invalid OTLP client certificate (option "client_certificate"): '
            "the file is not a usable PEM certificate",
            str(caught.exception),
        )
        with self.assertRaises(ValueError) as caught:
            SdkConfig(
                endpoint="https://localhost:4317", client_certificate=self.pem_path
            ).resolve({})
        self.assertEqual(
            'Invalid OTLP client certificate (option "client_certificate"): '
            "client_certificate and client_private_key must be configured together",
            str(caught.exception),
        )

    def test_http_exporters_receive_converted_pem_path_for_der(self):
        with (
            patch(
                "opentelemetry.exporter.otlp.proto.http.trace_exporter.OTLPSpanExporter"
            ) as span_exporter,
            patch(
                "opentelemetry.exporter.otlp.proto.http.metric_exporter.OTLPMetricExporter"
            ) as metric_exporter,
            patch(
                "opentelemetry.exporter.otlp.proto.http.log_exporter.OTLPLogExporter"
            ) as log_exporter,
        ):
            sdk = ObservabilitySdk.start(
                SdkConfig(
                    protocol="http/protobuf",
                    endpoint="https://localhost:4318",
                    trusted_certificate=self.der_path,
                    headers={"X-Test": "value"},
                    metric_interval=3600.0,
                )
            )
            temporary = sdk._config.temporary_certificate
            try:
                self.assertIsNotNone(temporary)
                self.assertEqual(self.pem_bytes, temporary.read_bytes())
                for exporter in (span_exporter, metric_exporter, log_exporter):
                    kwargs = exporter.call_args.kwargs
                    self.assertEqual(str(temporary), kwargs["certificate_file"])
                    self.assertEqual({"x-test": "value"}, kwargs["headers"])
                self.assertTrue(span_exporter.call_args.kwargs["endpoint"].endswith("/v1/traces"))
                self.assertTrue(metric_exporter.call_args.kwargs["endpoint"].endswith("/v1/metrics"))
                self.assertTrue(log_exporter.call_args.kwargs["endpoint"].endswith("/v1/logs"))
            finally:
                sdk.close()
        self.assertFalse(temporary.exists())

    def test_real_exporters_accept_der_ca_and_close_removes_temporary_pem(self):
        for protocol, endpoint in (
            ("grpc", "https://localhost:4317"),
            ("http/protobuf", "https://localhost:4318"),
        ):
            with self.subTest(protocol=protocol):
                sdk = ObservabilitySdk.start(
                    SdkConfig(
                        protocol=protocol,
                        endpoint=endpoint,
                        trusted_certificate=self.der_path,
                        metric_interval=3600.0,
                    )
                )
                temporary = sdk._config.temporary_certificate
                try:
                    self.assertIsNotNone(temporary)
                    self.assertEqual(self.pem_bytes, temporary.read_bytes())
                finally:
                    sdk.close()
                self.assertFalse(temporary.exists())

    def test_update_exporters_cleans_old_replacement_and_failed_temporary_files(self):
        scratch = self.root / "scratch"
        scratch.mkdir()
        initial_exporters = (FakeSpanExporter(), FakeMetricExporter(), FakeLogExporter())
        with patch.object(tempfile, "tempdir", str(scratch)):
            with patch(
                "openan_observability_sdk.sdk._build_exporters", return_value=initial_exporters
            ):
                sdk = ObservabilitySdk.start(
                    SdkConfig(
                        endpoint="https://localhost:4317",
                        trusted_certificate=self.der_path,
                        metric_interval=3600.0,
                    )
                )
            second = None
            try:
                first = sdk._config.temporary_certificate
                self.assertIsNotNone(first)
                self.assertEqual([first.name], [path.name for path in scratch.iterdir()])
                replacement = (FakeSpanExporter(), FakeMetricExporter(), FakeLogExporter())
                with patch(
                    "openan_observability_sdk.sdk._build_exporters", return_value=replacement
                ):
                    self.assertTrue(
                        sdk.update_exporters(
                            SdkConfig(
                                endpoint="https://localhost:4417",
                                trusted_certificate=self.der_path,
                                metric_interval=3600.0,
                            )
                        )
                    )
                second = sdk._config.temporary_certificate
                self.assertIsNotNone(second)
                self.assertNotEqual(first, second)
                self.assertFalse(first.exists())
                self.assertEqual(self.pem_bytes, second.read_bytes())
                self.assertEqual([second.name], [path.name for path in scratch.iterdir()])

                with patch(
                    "openan_observability_sdk.sdk._build_exporters",
                    side_effect=RuntimeError("synthetic build failure"),
                ):
                    self.assertFalse(
                        sdk.update_exporters(
                            SdkConfig(
                                endpoint="https://localhost:4418",
                                trusted_certificate=self.der_path,
                                metric_interval=3600.0,
                            )
                        )
                    )
                self.assertEqual([second.name], [path.name for path in scratch.iterdir()])
                with patch(
                    "openan_observability_sdk.sdk._build_exporters",
                    side_effect=AssertionError("replacement must not be built"),
                ):
                    self.assertFalse(
                        sdk.update_exporters(
                            SdkConfig(
                                service_name="other",
                                endpoint="https://localhost:4418",
                                trusted_certificate=self.der_path,
                                metric_interval=3600.0,
                            )
                        )
                    )
                self.assertEqual([second.name], [path.name for path in scratch.iterdir()])
                self.assertEqual(
                    "https://localhost:4417", sdk.diagnostic_summary()["endpointOrigin"]
                )
            finally:
                sdk.close()
            self.assertFalse(second.exists())
            self.assertEqual([], list(scratch.iterdir()))


if __name__ == "__main__":
    unittest.main()
