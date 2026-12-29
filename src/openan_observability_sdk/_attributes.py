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

"""Attribute validation, conversion, payload policy, and redaction.

The rules mirror the Java ``AttributesConverter`` so that both SDKs accept the
same signal payloads and redact them in the same way.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from openan_observability_sdk._validation import (
    INVALID_ARGUMENT,
    INVALID_ATTRIBUTE,
    INVALID_EXTENSION,
    INVALID_TYPE,
    INVALID_VALUE,
    MISSING_REQUIRED_ATTRIBUTE,
    ValidationFailure,
)
from openan_observability_sdk.definitions import AttributeDefinition, SignalCatalog, SignalDefinition

A2A_PREFIX = "gen_ai.agent.a2a."
A2AT_PREFIX = "gen_ai.agent.a2at."
CLEAN_LIMIT = 2048
PAYLOAD_LIMIT = 16384
_URL = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_QUOTED_CREDENTIAL = re.compile(
    r"(?i)((?:token|password|passwd|secret|api[_-]?key|authorization)[\"']?\s*[:=]\s*)"
    r"(\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')"
)
_CREDENTIAL = re.compile(
    r"(?i)(bearer\s+)[^\s,;\"']+|"
    r"((?:token|password|passwd|secret|api[_-]?key|authorization)[\"']?\s*[:=]\s*"
    r"[\"']?(?:bearer\s+)?)[^\s,;\"']+"
)
SENSITIVE_KEY = re.compile(r"(?i)(?:^|[._-])(?:authorization|token|password|passwd|secret|api[_-]?key)(?:$|[._-])")


def clean(value: str, redact: bool = True, limit: int = CLEAN_LIMIT, preserve_quotes: bool = False) -> str:
    """Clean a string value and truncate it to the configured limit.

    When ``redact`` is false the value is only truncated, matching Java
    ``AttributesConverter.clean(value, redact)``. Payload cleaning preserves
    surrounding quotes so structured content stays valid.
    """

    if not redact:
        return value[:limit]
    masked = _QUOTED_CREDENTIAL.sub(r'\1"[REDACTED]"' if preserve_quotes else r"\1[REDACTED]", value)
    masked = _CREDENTIAL.sub(r"\1\2[REDACTED]", masked)
    masked = _URL.sub(lambda match: _clean_url(match.group(0)), masked)
    return masked[:limit]


def clean_payload(value: str, redact: bool = True) -> str:
    """Clean an A2A message payload, retaining room for structured content."""

    return clean(value, redact, PAYLOAD_LIMIT, True)


def _clean_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        if hostname is None:
            return "[REDACTED_URL]"
        host = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
        port = parsed.port
        netloc = f"{host}:{port}" if port is not None else host
        return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
    except (TypeError, ValueError):
        return "[REDACTED_URL]"


def short_name(name: str, catalog: SignalCatalog | None = None) -> str:
    """Return the YAML input name for an A2A-T prefixed OpenTelemetry name."""

    if name.startswith(A2AT_PREFIX):
        return name[len(A2AT_PREFIX) :]
    return name


def _attribute_key(raw_key: str, catalog: SignalCatalog) -> str:
    if raw_key.startswith(catalog.a2a.attribute_prefix):
        return raw_key[len(catalog.a2a.attribute_prefix) :]
    return short_name(raw_key, catalog)


def attribute_name(key: str, catalog: SignalCatalog) -> str:
    """Return the declared OpenTelemetry name, or the prefixed default name."""

    attribute = catalog.attributes.get(key)
    return attribute.name if attribute is not None else A2AT_PREFIX + key


def select_extension(
    attributes: Mapping[str, Any] | None, definitions: Mapping[str, SignalDefinition], catalog: SignalCatalog
) -> SignalDefinition | None:
    """Select an extension definition from ``extension.name`` without converting other fields."""

    if attributes is None:
        raise ValidationFailure(INVALID_ARGUMENT)
    if not isinstance(attributes, Mapping):
        raise ValidationFailure(INVALID_ARGUMENT)
    found = False
    extension_value: Any = None
    for raw_key, value in attributes.items():
        if isinstance(raw_key, str) and short_name(raw_key) == "extension.name":
            if found:
                raise ValidationFailure(INVALID_VALUE)
            found = True
            extension_value = value
    if not found:
        return None
    if not isinstance(extension_value, str):
        raise ValidationFailure(INVALID_VALUE, "extension.name")
    definition = definitions.get(extension_value.lower())
    if definition is None:
        raise ValidationFailure(INVALID_EXTENSION, "extension.name")
    return definition


def validate_attributes(
    attributes: Mapping[str, Any] | None,
    signal: str,
    definition: SignalDefinition | None,
    catalog: SignalCatalog,
    *,
    require_fields: bool = True,
    allowed: frozenset[str] | None = None,
    redact: bool = False,
) -> dict[str, Any]:
    """Validate and convert structured signal attributes to OpenTelemetry names."""

    if attributes is None:
        raise ValidationFailure(INVALID_ARGUMENT)
    if not isinstance(attributes, Mapping):
        raise ValidationFailure(INVALID_ARGUMENT)
    if definition is not None and allowed is None:
        allowed = definition.allowed

    converted: dict[str, Any] = {}
    seen: set[str] = set()
    short_values: dict[str, Any] = {}
    for raw_key, value in attributes.items():
        if not isinstance(raw_key, str):
            raise ValidationFailure(INVALID_ATTRIBUTE)
        key = _attribute_key(raw_key, catalog)
        attribute = catalog.attributes.get(key)
        if attribute is None:
            raise ValidationFailure(INVALID_ATTRIBUTE, key)
        if raw_key != key and raw_key != attribute.name:
            raise ValidationFailure(INVALID_ATTRIBUTE, key)
        if key in seen:
            raise ValidationFailure(INVALID_ATTRIBUTE, key)
        if signal not in attribute.signals:
            raise ValidationFailure(INVALID_ATTRIBUTE, key)
        if allowed is not None and key not in allowed:
            raise ValidationFailure(INVALID_ATTRIBUTE, key)
        try:
            converted_value = _convert_value(key, value, attribute, redact)
        except ValidationFailure as error:
            raise ValidationFailure(error.reason, key) from error
        seen.add(key)
        short_values[key] = converted_value
        converted[attribute.name] = converted_value

    if definition is not None:
        if require_fields:
            for key in definition.required:
                if key not in seen:
                    raise ValidationFailure(MISSING_REQUIRED_ATTRIBUTE, key)
        extension = short_values.get("extension.name")
        task_type = short_values.get("task.type")
        if extension is not None and extension != definition.extension:
            raise ValidationFailure(INVALID_VALUE, "extension.name")
        if task_type is not None and not task_type.strip():
            raise ValidationFailure(INVALID_VALUE, "task.type")
    return converted


def _convert_value(key: str, value: Any, definition: AttributeDefinition, redact: bool) -> Any:
    if definition.value_type == "boolean":
        if not isinstance(value, bool):
            raise ValidationFailure(INVALID_TYPE)
        return value
    if definition.value_type == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValidationFailure(INVALID_TYPE)
        if value < -(2**63) or value > 2**63 - 1:
            raise ValidationFailure(INVALID_VALUE)
        if key == "parts.number" and value < 0:
            raise ValidationFailure(INVALID_VALUE)
        return value
    if definition.value_type == "string_array":
        if not isinstance(value, (list, tuple)) or not value:
            raise ValidationFailure(INVALID_VALUE)
        if any(not isinstance(item, str) or not item.strip() for item in value):
            raise ValidationFailure(INVALID_VALUE)
        return [clean(item, redact) for item in value]
    if not isinstance(value, str):
        raise ValidationFailure(INVALID_TYPE)
    result = value
    if definition.values:
        result = value.lower()
        if result not in definition.values:
            raise ValidationFailure(INVALID_VALUE)
    if key == "gen_ai.system" and result != "a2a":
        raise ValidationFailure(INVALID_VALUE)
    if key == "operation.name" and not result.strip():
        raise ValidationFailure(INVALID_VALUE)
    if key in {"request", "response"}:
        return clean_payload(result, redact)
    return clean(result, redact)


def convert_general_log_attributes(attributes: Mapping[str, Any] | None, redact: bool = False) -> dict[str, Any]:
    """Convert arbitrary general-log attributes; sensitive keys are masked as a whole."""

    if attributes is None:
        return {}
    if not isinstance(attributes, Mapping):
        raise ValidationFailure(INVALID_ARGUMENT)

    converted: dict[str, Any] = {}
    for key, value in attributes.items():
        if not isinstance(key, str) or not key.strip() or value is None:
            raise ValidationFailure(INVALID_VALUE)
        if redact and SENSITIVE_KEY.search(key):
            converted[key] = "[REDACTED]"
        elif isinstance(value, str):
            converted[key] = clean(value, redact)
        elif isinstance(value, bool):
            converted[key] = value
        elif isinstance(value, int):
            if value < -(2**63) or value > 2**63 - 1:
                raise ValidationFailure(INVALID_VALUE)
            converted[key] = value
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise ValidationFailure(INVALID_VALUE)
            converted[key] = value
        elif isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
            converted[key] = [clean(item, redact) for item in value]
        else:
            raise ValidationFailure(INVALID_TYPE)
    return converted


def remove_a2a_payloads(attributes: dict[str, Any], capture: bool) -> dict[str, Any]:
    """Omit only A2A request/response attributes after the full input was validated."""

    if capture:
        return attributes
    result = dict(attributes)
    result.pop(A2A_PREFIX + "request", None)
    result.pop(A2A_PREFIX + "response", None)
    return result
