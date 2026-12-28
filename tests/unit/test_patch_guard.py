"""Tests for autonomous model-patch scope enforcement."""

from scripts.patch_guard import validate_patch


def patch(path: str, body: str = "+safe change") -> str:
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n{body}\n"
    )


def test_accepts_in_scope_source_and_test_changes() -> None:
    assert validate_patch(patch("src/quanta/runtime.py")) is None
    assert validate_patch(patch("tests/unit/test_runtime.py")) is None


def test_rejects_llm_gateway_and_workflow_changes() -> None:
    assert "protected" in validate_patch(patch("src/quanta/llm/gateway.py"))
    assert "out-of-scope" in validate_patch(patch(".github/workflows/ci.yml"))


def test_rejects_path_traversal_and_renames() -> None:
    assert validate_patch(patch("src/quanta/../../secret.py")) == "unsafe path"
    rename = "diff --git a/src/quanta/a.py b/src/quanta/b.py\n--- a/src/quanta/a.py\n+++ b/src/quanta/b.py\n"
    assert validate_patch(rename) == "renames and cross-path diffs are forbidden"


def test_rejects_deletion_and_binary_patches() -> None:
    deletion = "diff --git a/src/quanta/a.py b/src/quanta/a.py\n--- a/src/quanta/a.py\n+++ /dev/null\n"
    assert "file count mismatch" in validate_patch(deletion)
    binary = patch("src/quanta/a.py") + "GIT binary patch\n"
    assert validate_patch(binary) == "binary patches are forbidden"
