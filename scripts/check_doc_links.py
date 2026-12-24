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

"""Check local Markdown links without network access.

Only file and directory targets are validated; fragments and external URLs are
ignored. Fenced code blocks, inline code, HTML comments, and <pre> blocks are
excluded from link extraction.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parents[1]
SCAN_ROOTS = ("README.md", "README.zh-CN.md", "CONTRIBUTING.md", "doc", "a2a", "examples")
SKIP_DIRS = {".git", ".cache", ".venv", "build", "coverage", "dist", "node_modules"}
SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)
FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
PRE_OPEN_RE = re.compile(r"<pre\b", re.IGNORECASE)
PRE_CLOSE_RE = re.compile(r"</pre\s*>", re.IGNORECASE)
REFERENCE_RE = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*(?:<([^>]+)>|(\S+))")
HTML_LINK_RE = re.compile(
    r"""<(?:a\b[^>]*?\bhref|img\b[^>]*?\bsrc)\s*=\s*(?:"([^"]+)"|'([^']+)')""",
    re.IGNORECASE,
)


def collect_markdown(target: Path, files: set[Path]) -> None:
    if not target.exists():
        return
    if target.is_file():
        if target.suffix.lower() == ".md":
            files.add(target)
        return
    for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
        dirnames[:] = sorted(
            name for name in dirnames if name not in SKIP_DIRS and not (Path(dirpath) / name).is_symlink()
        )
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            if not path.is_symlink() and path.suffix.lower() == ".md":
                files.add(path)


def markdown_targets(line: str) -> list[str]:
    targets: list[str] = []
    cursor = 0
    while True:
        start = line.find("](", cursor)
        if start == -1:
            break
        index = start + 2
        while index < len(line) and line[index].isspace():
            index += 1
        if index < len(line) and line[index] == "<":
            end = line.find(">", index + 1)
            if end == -1:
                cursor = start + 2
                continue
            target = line[index + 1 : end]
            index = end + 1
        else:
            begin = index
            depth = 0
            while index < len(line):
                char = line[index]
                if char == "\\" and index + 1 < len(line):
                    index += 2
                    continue
                if char == "(":
                    depth += 1
                elif char == ")":
                    if depth == 0:
                        break
                    depth -= 1
                elif char.isspace() and depth == 0:
                    break
                index += 1
            target = line[begin:index]
        while index < len(line) and line[index].isspace():
            index += 1
        if index < len(line) and line[index] in "\"'":
            quote = line[index]
            end = line.find(quote, index + 1)
            if end == -1:
                cursor = start + 2
                continue
            index = end + 1
            while index < len(line) and line[index].isspace():
                index += 1
        if index < len(line) and line[index] == ")":
            targets.append(target)
            cursor = index + 1
        else:
            cursor = start + 2
    return targets


def extract_targets(line: str) -> list[str]:
    targets = markdown_targets(line)
    reference = REFERENCE_RE.match(line)
    if reference:
        targets.append(reference.group(1) or reference.group(2))
    for match in HTML_LINK_RE.finditer(line):
        targets.append(match.group(1) or match.group(2))
    return targets


def scan_file(path: Path, errors: list[str]) -> int:
    checked = 0
    raw = path.read_text(encoding="utf-8")
    raw = re.sub(r"<!--[\s\S]*?-->", lambda match: re.sub(r"[^\n]", " ", match.group(0)), raw)
    fence_char: str | None = None
    fence_length = 0
    in_pre = False
    for line_number, line in enumerate(raw.splitlines(), start=1):
        fence = FENCE_RE.match(line)
        if fence_char is not None:
            if fence and fence.group(1)[0] == fence_char and len(fence.group(1)) >= fence_length:
                fence_char = None
                fence_length = 0
            continue
        if fence:
            fence_char = fence.group(1)[0]
            fence_length = len(fence.group(1))
            continue
        if in_pre:
            close = PRE_CLOSE_RE.search(line)
            if not close:
                continue
            line = line[close.end() :]
            in_pre = False
        while True:
            opened = PRE_OPEN_RE.search(line)
            if not opened:
                break
            close = PRE_CLOSE_RE.search(line, opened.start())
            if close:
                line = line[: opened.start()] + " " * (close.end() - opened.start()) + line[close.end() :]
            else:
                line = line[: opened.start()]
                in_pre = True
                break
        line = re.sub(r"(`+)(.*?)\1", "", line)
        for target in extract_targets(line):
            if not target or target.startswith("#") or SCHEME_RE.match(target) or target.startswith("//"):
                continue
            checked += 1
            location = f"{path.relative_to(REPO_ROOT).as_posix()}:{line_number}"
            path_part = re.sub(r"[?#].*$", "", target)
            if not path_part:
                continue
            decoded = unquote(path_part)
            if decoded.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", decoded):
                errors.append(f'{location}: local link must be relative, got "{target}"')
                continue
            resolved = (path.parent / decoded).resolve()
            if resolved != REPO_ROOT and REPO_ROOT not in resolved.parents:
                errors.append(f'{location}: link escapes the repository: "{target}"')
            elif not resolved.exists():
                errors.append(f'{location}: missing local link target "{target}"')
    return checked


def main() -> int:
    files: set[Path] = set()
    for root in SCAN_ROOTS:
        collect_markdown(REPO_ROOT / root, files)
    sorted_files = sorted(files)
    errors: list[str] = []
    checked = 0
    for path in sorted_files:
        checked += scan_file(path, errors)
    if errors:
        for error in errors:
            print(f"[docs] {error}", file=sys.stderr)
        print(
            f"[docs] Found {len(errors)} broken local link(s) across {len(sorted_files)} Markdown file(s).",
            file=sys.stderr,
        )
        return 1
    print(f"[docs] Checked {checked} local link(s) across {len(sorted_files)} Markdown file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
