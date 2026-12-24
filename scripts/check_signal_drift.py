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

"""Verify that bundled signal definitions are byte-identical to Java resources."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BUNDLED_DIR = REPO_ROOT / "src" / "openan_observability_sdk" / "config"


def yaml_files(directory: Path) -> list[str]:
    return sorted(entry.name for entry in directory.iterdir() if entry.is_file() and entry.name.endswith(".yaml"))


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) > 1:
        print("[signals] Usage: python scripts/check_signal_drift.py [path-to-observability-sdk-java]", file=sys.stderr)
        return 2
    argument = args[0] if args else os.environ.get("JAVA_SDK_ROOT")
    java_root = Path(argument).expanduser().resolve() if argument else (REPO_ROOT.parent / "observability-sdk-java")
    java_dir = java_root / "observability-sdk" / "src" / "main" / "resources" / "observability" / "zh"
    if not BUNDLED_DIR.is_dir() or not java_dir.is_dir():
        print(f"[signals] Missing YAML directory: bundled={BUNDLED_DIR}, Java={java_dir}", file=sys.stderr)
        print(
            "[signals] Usage: python scripts/check_signal_drift.py [path-to-observability-sdk-java]",
            file=sys.stderr,
        )
        return 1
    bundled_names = yaml_files(BUNDLED_DIR)
    java_names = yaml_files(java_dir)
    errors: list[str] = []
    for name in java_names:
        if name not in bundled_names:
            errors.append(f'missing bundled YAML "{name}" (present in Java {java_dir})')
    for name in bundled_names:
        if name not in java_names:
            errors.append(f'unexpected bundled YAML "{name}" (not present in Java {java_dir})')
    matched = 0
    for name in sorted(set(bundled_names) & set(java_names)):
        bundled = (BUNDLED_DIR / name).read_bytes()
        java = (java_dir / name).read_bytes()
        if bundled != java:
            errors.append(
                f'YAML content differs for "{name}": bundled sha256={digest(bundled)} ({len(bundled)} bytes), '
                f"Java sha256={digest(java)} ({len(java)} bytes)"
            )
        else:
            matched += 1
            print(f"[signals] {name}: byte-identical to Java resource")
    if errors:
        for error in errors:
            print(f"[signals] {error}", file=sys.stderr)
        print(f"[signals] Signal definitions are out of sync with Java ({java_root}).", file=sys.stderr)
        return 1
    print(f"[signals] Verified {matched} YAML file(s) against {java_dir}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
