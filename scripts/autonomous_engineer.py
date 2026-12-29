"""Run one bounded repository engineering task through Quanta's LLM gateway."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from quanta.llm import ChatMessage, LLMGateway, LLMUnavailable

try:
    from scripts.patch_guard import validate_patch
except ModuleNotFoundError:
    # Direct script execution places scripts/ on sys.path, not the repo root.
    from patch_guard import validate_patch

ROOT = Path.cwd()
# Keep input plus reserved output under an 8,000 tokens-per-minute free tier.
MAX_PROMPT_CHARS = 14_000
MAX_OUTPUT_TOKENS = 3_000


def read(path: str) -> str:
    file = ROOT / path
    return file.read_text(encoding="utf-8") if file.is_file() else ""


def next_task(backlog: str) -> tuple[str, str]:
    """Return the first unchecked item and the lines around it, for diff context."""
    lines = backlog.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("- [ ] "):
            return line, "\n".join(lines[max(0, index - 3) : index + 4])
    return "", ""


def relevant_files(task: str, tracked: list[str]) -> list[str]:
    """Pick sources named by the task, then the tests that import them."""
    words = set(re.findall(r"[a-z0-9]+", task.lower()))
    words |= {word.rstrip("s") for word in words} | {word[1:] for word in words if word == "qbus"}
    sources = [
        name
        for name in tracked
        if name.startswith("src/quanta/")
        and not name.startswith("src/quanta/llm/")
        and not name.endswith("__init__.py")
        and words & set(Path(name).stem.split("_"))
    ]
    modules = [name[4:-3].replace("/", ".") for name in sources]
    stems = [Path(name).stem for name in sources]
    tests = [
        name
        for name in tracked
        if name.startswith("tests/")
        and (
            any(stem in Path(name).stem for stem in stems)
            or any(module in read(name) for module in modules)
        )
    ]
    return sources + tests


def build_prompt(tracked: list[str]) -> str | None:
    """Build a size-bounded prompt for one task, using only whole files."""
    task, excerpt = next_task(read("AUTONOMOUS_BACKLOG.md"))
    if not task:
        return None
    constraints = read(".github/codex/AUTONOMOUS_ENGINEER.md").partition(
        "## Engineering constraints"
    )[2].partition("## Completion criteria")[0]
    prompt = (
        "You are Quanta OS's autonomous senior engineer. Complete only the TASK below. "
        "Return ONLY a unified git diff that applies cleanly. No markdown fences or "
        "explanations. Edit only files shown in full below, or create new tests. Include "
        "regression tests and update backlog/progress. Keep it compatible with Python 3.11, "
        "Ruff, strict mypy and pytest. If the task cannot be done safely, return exactly "
        "NO_SAFE_CHANGE.\n\nCONSTRAINTS:" + constraints
        + "TASK:\n" + task
        + "\n\nBACKLOG EXCERPT:\n" + excerpt
        + "\n\nPROGRESS (start of file):\n"
        + "".join(read("AUTONOMOUS_PROGRESS.md").partition("## Run log\n")[:2])
        + "\nFILES:\n"
    )
    for name in relevant_files(task, tracked):
        block = f"\n--- FILE: {name} ---\n{read(name)}"
        if len(prompt) + len(block) <= MAX_PROMPT_CHARS:
            prompt += block
        else:
            print(f"Omitted from context (size budget): {name}", file=sys.stderr)
    return prompt



def normalize_patch(output: str) -> str:
    """Extract a unified diff when a model wraps it in prose or Markdown fences."""
    text = output.strip()
    start = text.find("diff --git ")
    if start >= 0:
        text = text[start:]
    lines = text.splitlines()
    if lines and lines[-1].strip() == chr(96) * 3:
        lines = lines[:-1]
    return "\\n".join(lines).strip()


def main() -> int:
    tracked = subprocess.run(
        ["git", "ls-files", "src", "tests"], check=True, capture_output=True, text=True
    ).stdout.splitlines()
    prompt = build_prompt(tracked)
    if prompt is None:
        print("No unchecked backlog item.")
        return 0
    try:
        response = LLMGateway().chat(
            [ChatMessage("system", "Output only a valid unified diff or NO_SAFE_CHANGE."),
             ChatMessage("user", prompt)],
            temperature=0.1,
            max_tokens=MAX_OUTPUT_TOKENS,
        )
    except LLMUnavailable as exc:
        print(f"Autonomous provider pool unavailable: {exc}", file=sys.stderr)
        return 2
    patch = normalize_patch(response.content)
    print(f"Selected provider: {response.provider}; model: {response.model}")
    if patch == "NO_SAFE_CHANGE":
        print("Agent found no safe bounded change.")
        return 0
    if patch.startswith("```"):
        lines = patch.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        patch = "\n".join(lines).strip()
    if len(patch) > 120_000 or not patch.startswith("diff --git "):
        print("Model output was not a unified diff; requesting one bounded format correction.", file=sys.stderr)
        try:
            correction = LLMGateway().chat(
                [
                    ChatMessage(
                        "system",
                        "Convert the supplied response into ONLY an applicable unified git diff for the original task. No explanation or Markdown fences. If no safe patch can be made, return exactly NO_SAFE_CHANGE.",
                    ),
                    ChatMessage("user", "ORIGINAL TASK AND CONTEXT:\\n" + prompt + "\\n\\nPREVIOUS MODEL RESPONSE:\\n" + response.content),
                ],
                temperature=0.0,
                max_tokens=MAX_OUTPUT_TOKENS,
            )
        except LLMUnavailable as exc:
            print(f"Diff correction provider pool unavailable: {exc}", file=sys.stderr)
            return 3
        print(f"Correction provider: {correction.provider}; model: {correction.model}")
        patch = normalize_patch(correction.content)
        if patch == "NO_SAFE_CHANGE":
            print("Agent declined to produce a safe patch.")
            return 0
        if len(patch) > 120_000 or not patch.startswith("diff --git "):
            print("Rejected model output after one format correction.", file=sys.stderr)
            return 3
    rejection = validate_patch(patch)
    if rejection:
        print(f"Rejected model patch: {rejection}", file=sys.stderr)
        return 3
    patch_path = ROOT / ".autonomous-change.patch"
    patch_path.write_text(patch + "\n", encoding="utf-8")
    try:
        subprocess.run(["git", "apply", "--check", str(patch_path)], check=True)
        subprocess.run(["git", "apply", str(patch_path)], check=True)
    except subprocess.CalledProcessError:
        print("Model output was not an applicable diff; no changes applied.", file=sys.stderr)
        return 3
    finally:
        patch_path.unlink(missing_ok=True)
    print("Candidate patch applied. Quality gates must pass before commit.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
