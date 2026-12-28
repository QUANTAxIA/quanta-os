"""Run one bounded repository engineering task through Quanta's LLM gateway."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from quanta.llm import ChatMessage, LLMGateway, LLMUnavailable

ROOT = Path.cwd()
MAX_CONTEXT = 28_000


def read(path: str, limit: int = 8_000) -> str:
    file = ROOT / path
    if not file.is_file():
        return ""
    return file.read_text(encoding="utf-8")[:limit]


def main() -> int:
    backlog = read("AUTONOMOUS_BACKLOG.md")
    progress = read("AUTONOMOUS_PROGRESS.md", 4_000)
    charter = read(".github/codex/AUTONOMOUS_ENGINEER.md", 5_000)
    tracked = subprocess.run(
        ["git", "ls-files", "src", "tests"], check=True, capture_output=True, text=True
    ).stdout.splitlines()
    context_parts: list[str] = []
    remaining = MAX_CONTEXT
    for name in tracked:
        content = read(name, min(3_000, remaining))
        if content:
            context_parts.append(f"\n--- FILE: {name} ---\n{content}")
            remaining -= len(content)
        if remaining <= 0:
            break
    prompt = (
        "You are Quanta OS's autonomous senior engineer. Select the highest-priority "
        "unchecked backlog item that can be safely completed in one iteration. "
        "Return ONLY a unified git diff that applies cleanly to the current repository. "
        "No markdown fences, explanations, or invented file context. Include regression "
        "tests and update backlog/progress if appropriate. Keep changes bounded, secure, "
        "and compatible with Python 3.11, Ruff, strict mypy, and pytest. Never weaken "
        "quality gates, remove tests, add secrets, claim real hardware behavior for mocks, "
        "or change CI permissions. If no safe task can be completed, return exactly "
        "NO_SAFE_CHANGE.\n\nENGINEERING CHARTER:\n"
        + charter
        + "\nBACKLOG:\n"
        + backlog
        + "\nPROGRESS:\n"
        + progress
        + "\nREPOSITORY CONTEXT:\n"
        + "".join(context_parts)
    )
    try:
        response = LLMGateway().chat(
            [ChatMessage("system", "Output only a valid unified diff or NO_SAFE_CHANGE."),
             ChatMessage("user", prompt)],
            temperature=0.1,
            max_tokens=7000,
        )
    except LLMUnavailable as exc:
        print(f"Autonomous provider pool unavailable: {exc}", file=sys.stderr)
        return 2
    patch = response.content.strip()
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
        print("Rejected oversized or non-diff model output.", file=sys.stderr)
        return 3
    changed_paths = re.findall(r"^\\+\\+\\+ b/(.+)$", patch, flags=re.MULTILINE)
    allowed_roots = ("src/", "tests/", "docs/")
    allowed_files = {"README.md", "AUTONOMOUS_BACKLOG.md", "AUTONOMOUS_PROGRESS.md"}
    if not changed_paths or any(
        path.startswith("/") or ".." in Path(path).parts
        or not (path.startswith(allowed_roots) or path in allowed_files)
        for path in changed_paths
    ):
        print("Rejected patch touching protected or out-of-scope paths.", file=sys.stderr)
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
