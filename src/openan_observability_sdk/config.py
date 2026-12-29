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

import json
import math
import os
import re
import ssl
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Mapping
from urllib.parse import urlsplit

_HEADER_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]*\Z")
_INTEGER = re.compile(r"[+-]?[0-9]+\Z")
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")
_HEX = frozenset("0123456789abcdefABCDEF")
_HISTOGRAM_AGGREGATIONS = frozenset({"explicit_bucket_histogram", "base2_exponential_bucket_histogram"})
_SOURCE_KEYS = (
    "endpoint",
    "protocol",
    "serviceName",
    "metricInterval",
    "histogramAggregation",
    "exportTimeout",
    "headers",
)


@dataclass(frozen=True, slots=True)
class BatchConfig:
    """Batch processor settings for spans or log records.

    Durations are non-negative seconds. Zero ``schedule_delay`` exports as soon
    as possible. A zero ``export_timeout`` is mapped to the default 30000 ms,
    because OpenTelemetry Python treats ``None`` as "use the default". Current
    OpenTelemetry Python batch processors ignore this value, so the SDK also
    caps the trace and log OTLP exporter request timeout at the smaller of the
    effective ``SdkConfig.export_timeout`` and the effective value of this
    field.
    """

    max_queue_size: int = 2048
    max_export_batch_size: int = 512
    schedule_delay: float = 5.0
    export_timeout: float = 30.0

    def __post_init__(self) -> None:
        if not _is_integer(self.max_queue_size) or self.max_queue_size < 1:
            raise ValueError("max_queue_size must be positive")
        if (
            not _is_integer(self.max_export_batch_size)
            or self.max_export_batch_size < 1
            or self.max_export_batch_size > self.max_queue_size
        ):
            raise ValueError("max_export_batch_size must be positive and no larger than max_queue_size")
        for name in ("schedule_delay", "export_timeout"):
            try:
                _validate_seconds(getattr(self, name), allow_zero=True, min_millisecond=False)
            except ValueError as error:
                raise _invalid(
                    f"BatchConfig.{name}", f'option "BatchConfig.{name}"', str(error)
                ) from error


@dataclass(frozen=True, slots=True)
class SdkConfig:
    """OpenTelemetry OTLP configuration.

    Explicit values take precedence over their OpenTelemetry environment variables.
    Durations in this Python API are expressed in seconds; OTEL duration environment
    variables continue to use milliseconds where required by the specification.
    """

    endpoint: str | None = None
    protocol: str | None = None
    service_name: str | None = None
    metric_interval: float | None = None
    export_timeout: float | None = None
    headers: Mapping[str, str] | None = None
    trusted_certificate: str | Path | None = None
    client_certificate: str | Path | None = None
    client_private_key: str | Path | None = None
    enabled: bool = True
    span_batch: BatchConfig = field(default_factory=BatchConfig)
    log_batch: BatchConfig = field(default_factory=lambda: BatchConfig(schedule_delay=1.0))
    histogram_aggregation: str | None = None
    capture_a2a_payloads: bool = True
    redact_sensitive_data: bool = False

    def resolve(self, environ: Mapping[str, str] | None = None) -> ResolvedSdkConfig:
        env = os.environ if environ is None else environ
        if not isinstance(self.enabled, bool):
            raise ValueError("enabled must be a boolean")
        if not isinstance(self.capture_a2a_payloads, bool):
            raise ValueError("capture_a2a_payloads must be a boolean")
        if not isinstance(self.redact_sensitive_data, bool):
            raise ValueError("redact_sensitive_data must be a boolean")
        if not isinstance(self.span_batch, BatchConfig) or not isinstance(self.log_batch, BatchConfig):
            raise ValueError("span_batch and log_batch must be BatchConfig instances")

        protocol_environment = env.get("OTEL_EXPORTER_OTLP_PROTOCOL")
        protocol_value = _select(self.protocol, protocol_environment, "grpc")
        if not isinstance(protocol_value, str):
            raise _invalid(
                "OTLP protocol",
                _origin("protocol", "OTEL_EXPORTER_OTLP_PROTOCOL", protocol_environment, self.protocol),
                f'expected "grpc" or "http/protobuf", got {_describe(protocol_value)}',
            )
        protocol = protocol_value.lower()
        if protocol not in {"grpc", "http/protobuf"}:
            raise _invalid(
                "OTLP protocol",
                _origin("protocol", "OTEL_EXPORTER_OTLP_PROTOCOL", protocol_environment, self.protocol),
                f'expected "grpc" or "http/protobuf", got {_describe(protocol_value)}',
            )

        default_endpoint = "http://localhost:4317" if protocol == "grpc" else "http://localhost:4318"
        endpoint_environment = env.get("OTEL_EXPORTER_OTLP_ENDPOINT")
        endpoint_origin = _origin("endpoint", "OTEL_EXPORTER_OTLP_ENDPOINT", endpoint_environment, self.endpoint)
        # The endpoint may carry a secret path, so it is never echoed.
        endpoint = _select(self.endpoint, endpoint_environment, default_endpoint)
        if not isinstance(endpoint, str):
            raise _invalid(
                "OTLP endpoint", endpoint_origin, "it must be an absolute http:// or https:// URL"
            )
        try:
            parsed_endpoint = urlsplit(endpoint)
            parsed_endpoint.port  # noqa: B018 - validates that the port is numeric
        except ValueError as error:
            raise _invalid(
                "OTLP endpoint", endpoint_origin, "it must be an absolute http:// or https:// URL"
            ) from error
        if (
            parsed_endpoint.scheme.lower() not in {"http", "https"}
            or not parsed_endpoint.hostname
        ):
            raise _invalid(
                "OTLP endpoint", endpoint_origin, "it must be an absolute http:// or https:// URL"
            )
        if parsed_endpoint.username is not None or parsed_endpoint.password is not None:
            raise _invalid(
                "OTLP endpoint", endpoint_origin, "user information is not allowed; pass credentials through headers"
            )
        if parsed_endpoint.query or parsed_endpoint.fragment:
            raise _invalid(
                "OTLP endpoint", endpoint_origin, "query strings and fragments are not supported"
            )
        endpoint = endpoint.rstrip("/")

        histogram_environment = env.get("OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION")
        histogram_value = _select(
            self.histogram_aggregation,
            histogram_environment,
            "explicit_bucket_histogram",
        )
        histogram_origin = _origin(
            "histogram_aggregation",
            "OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION",
            histogram_environment,
            self.histogram_aggregation,
        )
        histogram_expectation = "expected one of explicit_bucket_histogram or base2_exponential_bucket_histogram"
        if not isinstance(histogram_value, str):
            raise _invalid(
                "OTLP histogram aggregation",
                histogram_origin,
                f"{histogram_expectation}, got {_describe(histogram_value)}",
            )
        histogram_aggregation = histogram_value.lower()
        if histogram_aggregation not in _HISTOGRAM_AGGREGATIONS:
            raise _invalid(
                "OTLP histogram aggregation",
                histogram_origin,
                f"{histogram_expectation}, got {_describe(histogram_value)}",
            )

        if self.service_name is not None:
            if not isinstance(self.service_name, str) or not self.service_name.strip():
                raise _invalid(
                    "service name", 'option "service_name"', "it must not be empty or whitespace"
                )
            service_name = self.service_name
        else:
            service_name = _select(None, env.get("OTEL_SERVICE_NAME"), "unknown_service")
        if not isinstance(service_name, str):
            raise ValueError("Invalid OTEL_SERVICE_NAME: it must not be empty or whitespace")

        if self.metric_interval is not None:
            metric_interval = _setting_seconds(
                self.metric_interval,
                "metric export interval",
                "metric_interval",
                allow_zero=False,
                min_millisecond=True,
            )
        else:
            metric_interval = (
                _milliseconds(
                    env.get("OTEL_METRIC_EXPORT_INTERVAL"), 60_000, "OTEL_METRIC_EXPORT_INTERVAL"
                )
                / 1000.0
            )
            if not math.isfinite(metric_interval) or metric_interval < 0.001:
                raise ValueError("Invalid OTEL_METRIC_EXPORT_INTERVAL: it must be at least one millisecond")

        if self.export_timeout is not None:
            export_timeout = _setting_seconds(
                self.export_timeout,
                "export timeout",
                "export_timeout",
                allow_zero=True,
                min_millisecond=True,
            )
        else:
            export_timeout = (
                _milliseconds(
                    env.get("OTEL_EXPORTER_OTLP_TIMEOUT"), 10_000, "OTEL_EXPORTER_OTLP_TIMEOUT"
                )
                / 1000.0
            )
            if not math.isfinite(export_timeout) or export_timeout < 0:
                raise ValueError("Invalid OTEL_EXPORTER_OTLP_TIMEOUT: it must not be negative")

        headers_environment = env.get("OTEL_EXPORTER_OTLP_HEADERS")
        headers_origin = _origin("headers", "OTEL_EXPORTER_OTLP_HEADERS", headers_environment, self.headers)
        if self.headers is not None:
            if not isinstance(self.headers, Mapping):
                raise _invalid(
                    "OTLP request headers", headers_origin, "expected a mapping of header names to string values"
                )
            try:
                configured_headers = dict(self.headers)
            except (TypeError, ValueError) as error:
                raise _invalid(
                    "OTLP request headers", headers_origin, "expected a mapping of header names to string values"
                ) from error
        else:
            configured_headers = _parse_headers(headers_environment)
        normalized_headers = _normalize_headers(configured_headers, headers_origin)

        ca_path_value = self.trusted_certificate
        ca_environment = env.get("OTEL_EXPORTER_OTLP_CERTIFICATE")
        ca_origin = _origin("trusted_certificate", "OTEL_EXPORTER_OTLP_CERTIFICATE", ca_environment, ca_path_value)
        if ca_path_value is None:
            ca_path_value = ca_environment
            if isinstance(ca_path_value, str) and not ca_path_value.strip():
                ca_path_value = None
        try:
            ca_path = Path(ca_path_value) if ca_path_value is not None else None
        except TypeError as error:
            raise _invalid("OTLP trusted certificate", ca_origin, "the path is not valid") from error
        if ca_path is not None and parsed_endpoint.scheme.lower() != "https":
            raise _invalid(
                "OTLP trusted certificate", ca_origin, "a trusted certificate requires an https endpoint"
            )
        ca_data: bytes | None = None
        ca_needs_pem_file = False
        ca_label = f"Invalid OTLP trusted certificate ({ca_origin})"
        if ca_path is not None:
            ca_data, ca_needs_pem_file = _read_trusted_certificate(ca_path, ca_label)

        try:
            certificate_path = Path(self.client_certificate) if self.client_certificate is not None else None
            private_key_path = Path(self.client_private_key) if self.client_private_key is not None else None
        except TypeError as error:
            raise _invalid(
                "OTLP client certificate", 'option "client_certificate"', "the path is not valid"
            ) from error
        if (certificate_path is None) != (private_key_path is None):
            raise _invalid(
                "OTLP client certificate",
                'option "client_certificate"',
                "client_certificate and client_private_key must be configured together",
            )
        if certificate_path is not None:
            if parsed_endpoint.scheme.lower() != "https":
                raise _invalid(
                    "OTLP client certificate",
                    'option "client_certificate"',
                    "client TLS requires an https endpoint",
                )
            certificate_label = 'Invalid OTLP client certificate (option "client_certificate")'
            private_key_label = 'Invalid OTLP client private key (option "client_private_key")'
            certificate_data = _read_certificate(certificate_path, certificate_label)
            private_key_data = _read_file(private_key_path, private_key_label)
            try:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                context.load_cert_chain(str(certificate_path), str(private_key_path))
            except (OSError, ssl.SSLError, ValueError) as error:
                raise _invalid(
                    "OTLP client certificate",
                    'option "client_certificate"',
                    "the certificate and private key cannot be loaded together",
                ) from error
        else:
            certificate_data = None
            private_key_data = None

        temporary_certificate = None
        if ca_needs_pem_file and ca_data is not None:
            temporary_certificate = _write_temporary_certificate(ca_data, ca_label)

        sources = {
            "endpoint": _source(self.endpoint, env.get("OTEL_EXPORTER_OTLP_ENDPOINT")),
            "protocol": _source(self.protocol, env.get("OTEL_EXPORTER_OTLP_PROTOCOL")),
            "serviceName": _source(self.service_name, env.get("OTEL_SERVICE_NAME")),
            "metricInterval": _source(self.metric_interval, env.get("OTEL_METRIC_EXPORT_INTERVAL")),
            "histogramAggregation": _source(
                self.histogram_aggregation,
                env.get("OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION"),
            ),
            "exportTimeout": _source(self.export_timeout, env.get("OTEL_EXPORTER_OTLP_TIMEOUT")),
            "headers": _source(self.headers, env.get("OTEL_EXPORTER_OTLP_HEADERS")),
        }
        return ResolvedSdkConfig(
            endpoint=endpoint,
            protocol=protocol,
            service_name=service_name,
            metric_interval=metric_interval,
            export_timeout=export_timeout,
            headers=MappingProxyType(normalized_headers),
            trusted_certificate=ca_path,
            trusted_certificate_data=ca_data,
            temporary_certificate=temporary_certificate,
            client_certificate=certificate_path,
            client_certificate_data=certificate_data,
            client_private_key=private_key_path,
            client_private_key_data=private_key_data,
            enabled=self.enabled,
            span_batch=self.span_batch,
            log_batch=self.log_batch,
            histogram_aggregation=histogram_aggregation,
            capture_a2a_payloads=self.capture_a2a_payloads,
            redact_sensitive_data=self.redact_sensitive_data,
            sources=MappingProxyType(sources),
        )

    def diagnostic_summary(self, environ: Mapping[str, str] | None = None) -> Mapping[str, str]:
        """Return non-secret settings and their origins as an immutable snapshot."""

        return self.resolve(environ).diagnostic_summary()


@dataclass(frozen=True, slots=True)
class ResolvedSdkConfig:
    endpoint: str
    protocol: str
    service_name: str
    metric_interval: float
    export_timeout: float
    headers: Mapping[str, str]
    trusted_certificate: Path | None
    trusted_certificate_data: bytes | None
    client_certificate: Path | None
    client_certificate_data: bytes | None
    client_private_key: Path | None
    client_private_key_data: bytes | None
    enabled: bool
    span_batch: BatchConfig
    log_batch: BatchConfig
    histogram_aggregation: str = "explicit_bucket_histogram"
    capture_a2a_payloads: bool = True
    redact_sensitive_data: bool = False
    sources: Mapping[str, str] = field(default_factory=dict)
    temporary_certificate: Path | None = None

    @property
    def endpoint_source(self) -> str:
        return self.sources.get("endpoint", "default")

    @property
    def protocol_source(self) -> str:
        return self.sources.get("protocol", "default")

    @property
    def service_name_source(self) -> str:
        return self.sources.get("serviceName", "default")

    @property
    def metric_interval_source(self) -> str:
        return self.sources.get("metricInterval", "default")

    @property
    def histogram_aggregation_source(self) -> str:
        return self.sources.get("histogramAggregation", "default")

    @property
    def export_timeout_source(self) -> str:
        return self.sources.get("exportTimeout", "default")

    @property
    def headers_source(self) -> str:
        return self.sources.get("headers", "default")

    def diagnostic_summary(self) -> Mapping[str, str]:
        """Return non-secret settings and their origins as an immutable snapshot."""

        summary = {
            "endpointOrigin": _endpoint_origin(self.endpoint),
            "protocol": self.protocol,
            "serviceName": self.service_name,
            "metricInterval": _iso_duration(self.metric_interval),
            "exportTimeout": _iso_duration(self.export_timeout),
            "histogramAggregation": self.histogram_aggregation,
            "histogramAggregationSource": self.sources.get("histogramAggregation", "default"),
            "captureA2aPayloads": _boolean_text(self.capture_a2a_payloads),
            "redactSensitiveData": _boolean_text(self.redact_sensitive_data),
            "endpointSource": self.sources.get("endpoint", "default"),
            "protocolSource": self.sources.get("protocol", "default"),
            "serviceNameSource": self.sources.get("serviceName", "default"),
            "metricIntervalSource": self.sources.get("metricInterval", "default"),
            "exportTimeoutSource": self.sources.get("exportTimeout", "default"),
            "headersSource": self.sources.get("headers", "default"),
        }
        return MappingProxyType(summary)


def _select(explicit: str | None, environment: str | None, fallback: str) -> str:
    if explicit is not None:
        return explicit
    if environment is not None and environment.strip():
        return environment
    return fallback


def _source(explicit: object, environment: str | None) -> str:
    if explicit is not None:
        return "builder"
    if environment is None or environment.strip() == "":
        return "default"
    return "environment"


def _origin(option: str, variable: str, environment: object, explicit: object) -> str:
    """Name the option or environment variable that supplied a value."""

    if explicit is None and isinstance(environment, str) and environment.strip():
        return variable
    return f'option "{option}"'


def _invalid(label: str, origin: str, detail: str) -> ValueError:
    """Build ``Invalid <label> (<origin>): <detail>`` without echoing secret values."""

    return ValueError(f"Invalid {label} ({origin}): {detail}")


def _describe(value: object) -> str:
    """Render a non-secret configuration value for an error message."""

    if isinstance(value, str):
        flat = " ".join(_CONTROL_CHARACTERS.sub(" ", value).split())
        text = f"{flat[:64]}…" if len(flat) > 64 else flat
        return json.dumps(text)
    if value is None or isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, Mapping):
        return "a mapping"
    if isinstance(value, (list, tuple)):
        return "a sequence"
    return f"a {type(value).__name__}"


def _is_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_seconds(value: object, *, allow_zero: bool, min_millisecond: bool) -> float:
    """Return the value in seconds or raise ``ValueError`` with the reason why it was rejected."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"expected a number of seconds, got {_describe(value)}")
    try:
        seconds = float(value)
    except OverflowError as error:
        raise ValueError("is outside the supported range") from error
    if not math.isfinite(seconds) or seconds < 0 or (seconds == 0 and not allow_zero):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"must be finite and {qualifier}")
    if min_millisecond and 0 < seconds < 0.001:
        raise ValueError("must be at least one millisecond")
    return seconds


def _setting_seconds(value: object, label: str, option: str, *, allow_zero: bool, min_millisecond: bool) -> float:
    try:
        return _validate_seconds(value, allow_zero=allow_zero, min_millisecond=min_millisecond)
    except ValueError as error:
        raise _invalid(label, f'option "{option}"', str(error)) from error


def _milliseconds(raw: str | None, fallback: int, variable: str) -> int:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return fallback
    if not isinstance(raw, str) or not _INTEGER.fullmatch(raw):
        raise ValueError(
            f"Invalid {variable}: expected a whole number of milliseconds, got {_describe(raw)}"
        )
    value = int(raw)
    if value < -(2**63) or value > 2**63 - 1:
        raise ValueError(f"Invalid {variable}: is outside the supported range")
    return value


def _decode_percent(value: str, *, plus_as_space: bool) -> str:
    data = bytearray()
    index = 0
    length = len(value)
    while index < length:
        character = value[index]
        if character == "%":
            if index + 2 >= length or value[index + 1] not in _HEX or value[index + 2] not in _HEX:
                raise ValueError("invalid percent escape")
            data.append(int(value[index + 1 : index + 3], 16))
            index += 3
        elif character == "+" and plus_as_space:
            data.append(0x20)
            index += 1
        else:
            data.extend(character.encode("utf-8"))
            index += 1
    return data.decode("utf-8", errors="replace")


def _parse_headers(raw: str | None) -> dict[str, str]:
    if raw is None or not raw.strip():
        return {}
    headers: dict[str, str] = {}
    try:
        if not isinstance(raw, str):
            raise ValueError
        for pair in raw.split(","):
            separator = pair.find("=")
            if separator <= 0:
                raise ValueError
            name = pair[:separator]
            value = _decode_percent(pair[separator + 1 :], plus_as_space=True)
            if name in headers:
                raise ValueError
            headers[name] = value
    except (UnicodeError, ValueError) as error:
        raise ValueError(
            'Invalid OTEL_EXPORTER_OTLP_HEADERS: expected "key=value" pairs separated by commas, '
            "with each key appearing once"
        ) from error
    return headers


def _normalize_headers(headers: Mapping[str, str], origin: str) -> dict[str, str]:
    normalized: dict[str, str] = {}
    try:
        for name, value in headers.items():
            if not isinstance(name, str) or not isinstance(value, str):
                raise ValueError("expected a mapping of header names to string values")
            normalized_name = name.lower()
            if not _HEADER_NAME.fullmatch(normalized_name):
                raise ValueError("header names must match [a-z0-9][a-z0-9_.-]*")
            if any(ord(char) == 0x7F or ord(char) < 0x20 and char != "\t" for char in value):
                raise ValueError("header values must not contain control characters")
            if normalized_name in normalized:
                raise ValueError("each header may appear once")
            normalized[normalized_name] = value
    except AttributeError as error:
        raise _invalid("OTLP request headers", origin, "expected a mapping of header names to string values") from error
    except ValueError as error:
        raise _invalid("OTLP request headers", origin, str(error)) from error
    return normalized


def _read_file(path: Path | None, label: str) -> bytes:
    try:
        if path is None:
            raise OSError
        data = path.read_bytes()
        if not data:
            raise OSError
        return data
    except OSError as error:
        raise ValueError(f"{label}: cannot read the configured file") from error


def _read_certificate(path: Path, label: str) -> bytes:
    data = _read_file(path, label)
    try:
        ssl.create_default_context(cafile=str(path))
    except (OSError, ssl.SSLError, ValueError) as error:
        raise ValueError(f"{label}: the file is not a usable PEM certificate") from error
    return data


def _read_trusted_certificate(path: Path, label: str) -> tuple[bytes, bool]:
    """Return PEM bytes and whether a temporary PEM file is needed for HTTP."""

    data = _read_file(path, label)
    if b"-----BEGIN CERTIFICATE-----" in data:
        try:
            ssl.create_default_context(cafile=str(path))
        except (OSError, ssl.SSLError, ValueError) as error:
            raise ValueError(f"{label}: the file is not a usable PEM certificate") from error
        return data, False
    try:
        pem = ssl.DER_cert_to_PEM_cert(data).encode("ascii")
        ssl.create_default_context(cadata=pem.decode("ascii"))
    except (OSError, ssl.SSLError, ValueError) as error:
        raise ValueError(f"{label}: the file is not a usable PEM or DER certificate") from error
    return pem, True


def _write_temporary_certificate(data: bytes, label: str) -> Path:
    path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".pem", delete=False) as handle:
            path = Path(handle.name)
            handle.write(data)
    except OSError as error:
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise ValueError(f"{label}: a temporary PEM file could not be written") from error
    return path


def _endpoint_origin(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    return f"{parsed.scheme}://{parsed.netloc}"


def _boolean_text(value: bool) -> str:
    return "true" if value else "false"


def _iso_duration(seconds: float) -> str:
    total_nanoseconds = int(round(seconds * 1_000_000_000))
    if total_nanoseconds <= 0:
        return "PT0S"
    hours, remainder = divmod(total_nanoseconds, 3_600_000_000_000)
    minutes, remainder = divmod(remainder, 60_000_000_000)
    whole_seconds, nanoseconds = divmod(remainder, 1_000_000_000)
    result = "PT"
    if hours:
        result += f"{hours}H"
    if minutes:
        result += f"{minutes}M"
    if whole_seconds or nanoseconds or result == "PT":
        result += str(whole_seconds)
        if nanoseconds:
            result += "." + f"{nanoseconds:09d}".rstrip("0")
        result += "S"
    return result
