"""Conservative path and structure checks for model-generated unified diffs."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

_ALLOWED_ROOTS = ("src/quanta/", "tests/unit/", "tests/integration/", "docs/")
_ALLOWED_FILES = {"README.md", "AUTONOMOUS_BACKLOG.md", "AUTONOMOUS_PROGRESS.md"}


def validate_patch(patch: str) -> str | None:
    """Return a rejection reason, or None for an in-scope ordinary text patch."""
    if not patch.startswith("diff --git "):
        return "not a unified git diff"
    headers = re.findall(r"^diff --git a/(.+) b/(.+)$", patch, re.MULTILINE)
    targets = re.findall(r"^\+\+\+ b/(.+)$", patch, re.MULTILINE)
    if not headers or len(headers) != len(targets):
        return "malformed diff headers or file count mismatch"
    if any(source != target for source, target in headers):
        return "renames and cross-path diffs are forbidden"
    for path in targets:
        parsed = PurePosixPath(path)
        if parsed.is_absolute() or ".." in parsed.parts or "\\" in path:
            return "unsafe path"
        if path.startswith("src/quanta/llm/"):
            return "LLM provider and gateway code is protected"
        if not (path.startswith(_ALLOWED_ROOTS) or path in _ALLOWED_FILES):
            return f"protected or out-of-scope path: {path}"
    if re.search(r"^new file mode 120000$|^deleted file mode |^old mode |^new mode ", patch, re.MULTILINE):
        return "symlinks, deletions, and file-mode changes are forbidden"
    if "GIT binary patch" in patch:
        return "binary patches are forbidden"
    return None
