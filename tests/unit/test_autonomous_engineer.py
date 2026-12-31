import subprocess

import pytest

from scripts import autonomous_engineer as engineer


def tracked_files() -> list[str]:
    command = ["git", "ls-files", "src", "tests"]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.splitlines()


def test_next_task_skips_completed_items() -> None:
    task, excerpt = engineer.next_task("- [x] done\n- [ ] open\n- [ ] later")
    assert task == "- [ ] open"
    assert "- [x] done" in excerpt


def test_relevant_files_include_matching_tests() -> None:
    names = engineer.relevant_files("- [ ] Audit remote worker timeouts", tracked_files())
    assert "src/quanta/hal/drivers/remote_worker.py" in names
    assert "tests/unit/test_remote_worker_security.py" in names


def test_prompt_is_bounded_and_keeps_files_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    task = "- [ ] Audit remote worker timeouts"
    monkeypatch.setattr(engineer, "next_task", lambda backlog: (task, task))
    prompt = engineer.build_prompt(tracked_files())
    assert prompt is not None
    assert len(prompt) <= engineer.MAX_PROMPT_CHARS
    source = engineer.read("src/quanta/hal/drivers/remote_worker.py")
    assert source in prompt


def test_normalize_patch_extracts_diff_from_fenced_response() -> None:
    output = "Here is the patch:\\n```diff\\ndiff --git a/README.md b/README.md\\n--- a/README.md\\n+++ b/README.md\\n@@ -1 +1 @@\\n-old\\n+new\\n```"
    patch = engineer.normalize_patch(output)
    assert patch.startswith("diff --git a/README.md")
    assert not patch.endswith("```")


def test_normalize_patch_leaves_non_diff_response_for_retry() -> None:
    assert engineer.normalize_patch("I cannot safely complete this task.") == (
        "I cannot safely complete this task."
    )


def test_normalize_patch_strips_fence_and_trailing_explanation() -> None:
    output = (
        "Patch follows:\n```diff\ndiff --git a/README.md b/README.md\n"
        "--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-old\n+new\n"
        "```\nThis patch fixes the issue."
    )
    patch = engineer.normalize_patch(output)
    assert patch.startswith("diff --git a/README.md")
    assert "+new" in patch
    assert "This patch fixes" not in patch


def test_main_skips_candidate_when_model_returns_no_safe_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engineer, "build_prompt", lambda tracked: "bounded task prompt")
    monkeypatch.setattr(
        engineer.LLMGateway,
        "chat",
        lambda *args, **kwargs: type(
            "Response", (), {"content": "NO_SAFE_CHANGE", "provider": "test", "model": "mock"}
        )(),
    )
    monkeypatch.setattr(
        engineer.subprocess,
        "run",
        lambda *args, **kwargs: type("Completed", (), {"stdout": "src/quanta/core/bus.py\n"})(),
    )

    assert engineer.main() == 0


def test_repair_candidate_requires_quality_gate_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engineer, "read", lambda path: "")
    assert engineer.repair_candidate([]) == 2
