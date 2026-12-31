from __future__ import annotations

import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .models import Conversation, TrackedEntry


@dataclass(slots=True)
class LaunchTarget:
    conversation_id: str
    title: str
    cwd: str | None
    is_running: bool = False


def resolve_cwd(conv: Conversation, entry: TrackedEntry | None = None) -> str | None:
    """Resolve the best existing working directory for a conversation."""
    candidates: list[str] = []
    if entry and entry.custom_cwd:
        candidates.append(entry.custom_cwd)
    candidates.extend(conv.workspace_paths)

    for raw in candidates:
        p = Path(raw).expanduser()
        if p.is_dir():
            return str(p)
    return None


def build_resume_shell_command(target: LaunchTarget) -> str:
    """Build a safe shell command to cd into cwd and resume the agy conversation."""
    cmd = f"agy --resume {shlex.quote(target.conversation_id)}"
    if target.cwd:
        return f"cd {shlex.quote(target.cwd)} && {cmd}"
    return cmd


def _escape_applescript(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")


def build_iterm2_applescript(
    targets: list[LaunchTarget],
    delay_seconds: float = 0.6,
) -> str:
    """Generate an AppleScript that opens one iTerm2 window with one tab per target."""
    if not targets:
        return ""

    lines = [
        'tell application "iTerm2"',
        "    activate",
        "    set newWin to (create window with default profile)",
        "    tell newWin",
    ]

    for idx, target in enumerate(targets):
        tab_title = _escape_applescript(target.title[:48] or target.conversation_id[:8])
        shell_cmd = _escape_applescript(build_resume_shell_command(target))
        if idx == 0:
            lines.extend(
                [
                    "        tell current session",
                    f'            set name to "{tab_title}"',
                    f'            write text "{shell_cmd}"',
                    "        end tell",
                ]
            )
        else:
            if delay_seconds > 0:
                lines.append(f"        delay {delay_seconds:.2f}")
            lines.extend(
                [
                    "        set newTab to (create tab with default profile)",
                    "        tell current session of newTab",
                    f'            set name to "{tab_title}"',
                    f'            write text "{shell_cmd}"',
                    "        end tell",
                ]
            )

    lines.extend(["    end tell", "end tell"])
    return "\n".join(lines)


def open_workspace_in_iterm2(
    targets: list[LaunchTarget],
    *,
    skip_running: bool = True,
    delay_seconds: float = 0.6,
) -> tuple[int, int, str]:
    """Open targets in a new iTerm2 window (one tab each).

    Returns (opened_count, skipped_running_count, error_message).
    """
    skipped = 0
    to_open: list[LaunchTarget] = []
    for t in targets:
        if skip_running and t.is_running:
            skipped += 1
        else:
            to_open.append(t)

    if not to_open:
        return 0, skipped, ""

    script = build_iterm2_applescript(to_open, delay_seconds=delay_seconds)
    proc = subprocess.run(
        ["osascript", "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "Errore sconosciuto osascript").strip()
        return 0, skipped, err
    return len(to_open), skipped, ""


def run_resume_in_current_terminal(target: LaunchTarget) -> int:
    """Run `agy --resume <id>` in the current terminal and return its exit code."""
    cwd = target.cwd if target.cwd and Path(target.cwd).is_dir() else None
    proc = subprocess.run(["agy", "--resume", target.conversation_id], cwd=cwd, check=False)
    return proc.returncode
