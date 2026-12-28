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
