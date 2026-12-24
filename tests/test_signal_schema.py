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

"""Negative schema tests for the bundled signal definitions.

Each test starts from the real bundled YAML documents, applies one targeted
mutation, writes the three files to a temporary directory and runs the real
``load_catalog`` loader against them. No sibling repository or network access
is required.
"""

from __future__ import annotations

import copy
import tempfile
import unittest
from importlib.resources import files
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml

from openan_observability_sdk.definitions import SignalCatalog, load_catalog

_RESOURCE_NAMES = ("a2at.yaml", "agent.yaml", "workflow.yaml")
_BUNDLED_TEXT = {
    name: files("openan_observability_sdk").joinpath("config", name).read_text(encoding="utf-8")
    for name in _RESOURCE_NAMES
}


def _documents() -> dict[str, dict[str, Any]]:
    return {name: yaml.safe_load(text) for name, text in _BUNDLED_TEXT.items()}


def _load_texts(texts: dict[str, str]) -> SignalCatalog:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        config = root / "config"
        config.mkdir()
        for name, text in texts.items():
            (config / name).write_text(text, encoding="utf-8")
        with patch("openan_observability_sdk.definitions.files", return_value=root):
            return load_catalog()


def _load(documents: dict[str, dict[str, Any]]) -> SignalCatalog:
    texts = {
        name: yaml.safe_dump(document, allow_unicode=True, sort_keys=False)
        for name, document in documents.items()
    }
    return _load_texts(texts)


class SignalSchemaNegativeTest(unittest.TestCase):
    def assertRejected(self, documents: dict[str, dict[str, Any]], message: str) -> None:
        with self.assertRaises(RuntimeError) as caught:
            _load(documents)
        self.assertEqual(message, str(caught.exception))

    def test_unmodified_bundled_documents_load_through_fixture(self) -> None:
        catalog = _load(_documents())
        self.assertEqual(
            {"a2at": "1.0.0", "agent": "1.0.0", "workflow": "1.0.0"},
            dict(catalog.versions),
        )
        self.assertEqual("SendMessage", catalog.a2a.message)
        self.assertEqual("message", catalog.message_log)
        # Identical attribute definitions repeated across agent.yaml and
        # workflow.yaml are valid by design.
        self.assertEqual("string", catalog.attributes["workflow.step.name"].value_type)
        self.assertEqual("string", catalog.attributes["workflow.step.id"].value_type)

    def test_duplicate_signal_configuration_is_rejected(self) -> None:
        documents = _documents()
        documents["workflow.yaml"]["signal"] = "agent"
        self.assertRejected(documents, "Duplicate signal configuration: agent")

    def test_duplicate_metric_definition_is_rejected(self) -> None:
        documents = _documents()
        documents["agent.yaml"]["metrics"]["task.count"] = copy.deepcopy(
            documents["a2at.yaml"]["metrics"]["task.count"]
        )
        self.assertRejected(documents, "Duplicate metric: task.count")

    def test_duplicate_extension_definition_is_rejected(self) -> None:
        documents = _documents()
        documents["workflow.yaml"]["extensions"]["task-t"] = copy.deepcopy(
            documents["a2at.yaml"]["extensions"]["task-t"]
        )
        self.assertRejected(documents, "Duplicate extension: task-t")

    def test_duplicate_named_trace_definition_is_rejected(self) -> None:
        documents = _documents()
        documents["agent.yaml"]["traces"]["workflow"] = copy.deepcopy(
            documents["workflow.yaml"]["traces"]["workflow"]
        )
        self.assertRejected(documents, "Duplicate named signal: workflow")

    def test_duplicate_named_log_definition_is_rejected(self) -> None:
        documents = _documents()
        documents["workflow.yaml"]["logs"]["agent.lcm"] = copy.deepcopy(
            documents["agent.yaml"]["logs"]["agent.lcm"]
        )
        self.assertRejected(documents, "Duplicate named signal: agent.lcm")

    def test_conflicting_attribute_definition_is_rejected(self) -> None:
        documents = _documents()
        # workflow.step.name is declared identically by agent.yaml and
        # workflow.yaml; changing only agent.yaml makes the definitions conflict.
        documents["agent.yaml"]["attributes"]["workflow.step.name"]["type"] = "integer"
        self.assertRejected(
            documents, "Conflicting attribute definition: workflow.step.name"
        )

    def test_duplicate_message_log_is_rejected(self) -> None:
        documents = _documents()
        documents["a2at.yaml"]["logs"]["second-message"] = {"name": "SecondMessage"}
        self.assertRejected(documents, "Duplicate message log at a2at.yaml.logs")

    def test_missing_message_log_is_rejected(self) -> None:
        documents = _documents()
        documents["a2at.yaml"]["logs"] = {}
        self.assertRejected(documents, "Missing message log configuration")

    def test_duplicate_a2a_protocol_configuration_is_rejected(self) -> None:
        documents = _documents()
        # Keep only the a2a mapping in agent.yaml so the "only the a2a mapping"
        # rule passes and the cross-file duplicate check is reached.
        documents["agent.yaml"]["traces"] = {
            "a2a": copy.deepcopy(documents["a2at.yaml"]["traces"]["a2a"])
        }
        self.assertRejected(documents, "Duplicate A2A protocol configuration")

    def test_a2a_trace_mapping_must_not_mix_named_traces(self) -> None:
        documents = _documents()
        documents["a2at.yaml"]["traces"]["extra"] = {
            "name": "Extra",
            "attributes": {"allowed": [], "required": []},
        }
        self.assertRejected(
            documents, "Expected only the a2a mapping at a2at.yaml.traces"
        )

    def test_missing_a2a_protocol_is_rejected(self) -> None:
        documents = _documents()
        documents["a2at.yaml"]["traces"] = {}
        self.assertRejected(documents, "Missing A2A protocol configuration")

    def test_missing_special_trace_is_rejected(self) -> None:
        documents = _documents()
        special = documents["a2at.yaml"]["traces"]["a2a"]["special_traces"]
        del special["subscribe_end"]
        self.assertRejected(
            documents,
            "Expected string at a2at.yaml.traces.a2a.special_traces.subscribe_end",
        )

    def test_special_trace_missing_from_trace_names_is_rejected(self) -> None:
        documents = _documents()
        trace_names = documents["a2at.yaml"]["traces"]["a2a"]["trace_names"]
        trace_names.remove("SendMessage")
        self.assertRejected(
            documents, "A2A special traces must be listed at a2at.yaml.traces.a2a"
        )

    def test_client_only_trace_missing_from_trace_names_is_rejected(self) -> None:
        documents = _documents()
        documents["a2at.yaml"]["traces"]["a2a"]["client_only_traces"].append("NotListed")
        self.assertRejected(
            documents, "A2A special traces must be listed at a2at.yaml.traces.a2a"
        )

    def test_server_only_trace_missing_from_trace_names_is_rejected(self) -> None:
        documents = _documents()
        documents["a2at.yaml"]["traces"]["a2a"]["server_only_traces"] = ["NotListed"]
        self.assertRejected(
            documents, "A2A special traces must be listed at a2at.yaml.traces.a2a"
        )

    def test_overlapping_client_and_server_only_traces_are_rejected(self) -> None:
        documents = _documents()
        a2a = documents["a2at.yaml"]["traces"]["a2a"]
        a2a["client_only_traces"] = ["SendMessage"]
        a2a["server_only_traces"] = ["SendMessage"]
        self.assertRejected(
            documents, "A2A special traces must be listed at a2at.yaml.traces.a2a"
        )

    def test_listed_server_only_trace_is_accepted_when_disjoint(self) -> None:
        documents = _documents()
        documents["a2at.yaml"]["traces"]["a2a"]["server_only_traces"] = ["SendMessage"]
        catalog = _load(documents)
        self.assertEqual(frozenset({"SendMessage"}), catalog.a2a.server_only_traces)
        self.assertNotIn("SendMessage", catalog.a2a.client_only_traces)

    def test_duplicate_trace_name_is_rejected(self) -> None:
        documents = _documents()
        trace_names = documents["a2at.yaml"]["traces"]["a2a"]["trace_names"]
        trace_names.append(trace_names[0])
        self.assertRejected(
            documents, "Duplicate value at a2at.yaml.traces.a2a.trace_names"
        )

    def test_unsupported_metric_type_is_rejected(self) -> None:
        documents = _documents()
        documents["agent.yaml"]["metrics"]["substep.count"]["type"] = "gauge"
        self.assertRejected(
            documents, "Unsupported metric type at agent.yaml.metrics.substep.count.type"
        )

    def test_unsupported_metric_value_type_is_rejected(self) -> None:
        documents = _documents()
        documents["agent.yaml"]["metrics"]["substep.count"]["value_type"] = "double"
        self.assertRejected(
            documents,
            "Unsupported metric value type at agent.yaml.metrics.substep.count.value_type",
        )

    def test_unsupported_metric_protocol_is_rejected(self) -> None:
        documents = _documents()
        documents["agent.yaml"]["metrics"]["substep.count"]["protocol"] = "http"
        self.assertRejected(
            documents,
            "Unsupported metric protocol at agent.yaml.metrics.substep.count.protocol",
        )

    def test_missing_metric_attributes_is_rejected(self) -> None:
        documents = _documents()
        del documents["agent.yaml"]["metrics"]["substep.count"]["attributes"]
        self.assertRejected(
            documents, "Expected mapping at agent.yaml.metrics.substep.count.attributes"
        )

    def test_missing_metric_otel_name_is_rejected(self) -> None:
        documents = _documents()
        del documents["agent.yaml"]["metrics"]["substep.count"]["otel_name"]
        self.assertRejected(
            documents, "Expected string at agent.yaml.metrics.substep.count.otel_name"
        )

    def test_unsupported_attribute_type_is_rejected(self) -> None:
        documents = _documents()
        documents["agent.yaml"]["attributes"]["gen_ai.agent.name"]["type"] = "ordinal"
        self.assertRejected(
            documents,
            "Unsupported attribute type at agent.yaml.attributes.gen_ai.agent.name.type",
        )

    def test_attribute_values_are_limited_to_extension_name(self) -> None:
        documents = _documents()
        documents["agent.yaml"]["attributes"]["gen_ai.request.model"]["values"] = ["model-a"]
        self.assertRejected(
            documents,
            "Only extension.name may declare values at agent.yaml.attributes.gen_ai.request.model",
        )

    def test_invalid_attribute_signals_are_rejected(self) -> None:
        documents = _documents()
        documents["agent.yaml"]["attributes"]["agent.role"]["signals"] = "SMLX"
        self.assertRejected(
            documents,
            "Invalid attribute signals at agent.yaml.attributes.agent.role.signals",
        )

    def test_duplicate_allowed_attribute_value_is_rejected(self) -> None:
        documents = _documents()
        allowed = documents["agent.yaml"]["metrics"]["substep.count"]["attributes"][
            "allowed"
        ]
        allowed.append(allowed[0])
        self.assertRejected(
            documents,
            "Duplicate value at agent.yaml.metrics.substep.count.attributes.allowed",
        )

    def test_named_trace_with_both_name_and_name_prefix_is_rejected(self) -> None:
        documents = _documents()
        documents["agent.yaml"]["traces"]["substep"]["name"] = "substep"
        self.assertRejected(
            documents,
            "Provide exactly one name or name_prefix at agent.yaml.traces.substep",
        )

    def test_named_trace_with_neither_name_nor_name_prefix_is_rejected(self) -> None:
        documents = _documents()
        del documents["agent.yaml"]["traces"]["substep"]["name_prefix"]
        self.assertRejected(
            documents,
            "Provide exactly one name or name_prefix at agent.yaml.traces.substep",
        )

    def test_non_string_signal_name_is_rejected(self) -> None:
        documents = _documents()
        documents["agent.yaml"]["signal"] = 7
        self.assertRejected(documents, "Expected string at agent.yaml.signal")

    def test_missing_signal_name_is_rejected(self) -> None:
        documents = _documents()
        del documents["workflow.yaml"]["signal"]
        self.assertRejected(documents, "Expected string at workflow.yaml.signal")

    def test_non_mapping_document_is_rejected(self) -> None:
        texts = dict(_BUNDLED_TEXT)
        texts["a2at.yaml"] = "- not-a-mapping\n"
        with self.assertRaises(RuntimeError) as caught:
            _load_texts(texts)
        self.assertEqual("Expected mapping at a2at.yaml", str(caught.exception))

    def test_duplicate_yaml_mapping_key_is_rejected_by_loader(self) -> None:
        texts = dict(_BUNDLED_TEXT)
        texts["a2at.yaml"] = texts["a2at.yaml"].replace(
            "signal: a2at", "signal: a2at\nsignal: a2at", 1
        )
        with self.assertRaises(RuntimeError) as caught:
            _load_texts(texts)
        self.assertEqual("Invalid signal configuration: a2at.yaml", str(caught.exception))

    def test_malformed_yaml_is_rejected_by_loader(self) -> None:
        texts = dict(_BUNDLED_TEXT)
        texts["a2at.yaml"] = texts["a2at.yaml"].replace("signal: a2at", "signal: [a2at", 1)
        with self.assertRaises(RuntimeError) as caught:
            _load_texts(texts)
        self.assertEqual("Invalid signal configuration: a2at.yaml", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
