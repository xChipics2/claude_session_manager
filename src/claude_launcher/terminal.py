# SPDX-License-Identifier: GPL-3.0-or-later
"""Opening Claude in Windows Terminal tabs, and finding sessions that are already running."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import psutil

from claude_launcher.sessions import DEFAULT_CONFIG_DIR

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def registered_sessions(folder: Path) -> dict[str, int]:
    """Claude Code keeps a <pid>.json with the session ID for each running process. Files left behind
    by a crash are ignored: their PID is gone or belongs to another program."""
    found: dict[str, int] = {}
    for f in folder.glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            pid, sid = int(data["pid"]), str(data["sessionId"])
            if psutil.Process(pid).name().lower().startswith(("claude", "node")):
                found[sid.lower()] = pid
        except (OSError, ValueError, KeyError, TypeError, psutil.Error):
            continue
    return found


def running_sessions() -> dict[str, int]:
    """Sessions open in a running claude process -> PID: those Claude Code lists in ~/.claude/sessions,
    plus the IDs on the command line of claude processes."""
    found = registered_sessions(DEFAULT_CONFIG_DIR / "sessions")
    for p in psutil.process_iter(["name"]):
        name = (p.info.get("name") or "").lower()
        if not name.startswith("claude"):
            continue
        try:
            cmd = " ".join(p.cmdline())
        except psutil.Error:
            continue
        for sid in UUID_RE.findall(cmd):
            found[sid.lower()] = p.pid
    return found


def in_windows_terminal() -> bool:
    return bool(os.environ.get("WT_SESSION"))


def target_window(configured: str) -> str:
    """'0' is the current window when we run inside Windows Terminal."""
    if configured:
        return configured
    return "0" if in_windows_terminal() else "claude"


def ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def claude_command(args: list[str], config_dir: str | None = None, command: str = "") -> str:
    """config_dir chooses the account: "" = the normal ~/.claude, None = whatever the environment says.

    It is set in the command because a new tab gets Windows Terminal's environment, not ours."""
    env = ""
    if config_dir is not None:
        env = f"$env:CLAUDE_CONFIG_DIR = {ps_quote(config_dir) if config_dir else '$null'}; "
    return env + (command or "claude") + " " + " ".join(ps_quote(a) for a in args)


def run_auth(args: list[str], config_dir: str | None) -> subprocess.CompletedProcess[str]:
    """Run 'claude auth ...' out of sight. config_dir as in claude_command."""
    exe = shutil.which("claude")
    if not exe:
        raise FileNotFoundError("claude not found on the PATH")
    env = dict(os.environ)
    if config_dir is not None:
        env.pop("CLAUDE_CONFIG_DIR", None)
        if config_dir:
            env["CLAUDE_CONFIG_DIR"] = config_dir
    return subprocess.run(
        [exe, "auth", *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def auth_status(config_dir: str | None) -> tuple[bool, str]:
    """Whether an account is logged in, and as whom. Takes about a second."""
    if config_dir and not os.path.isdir(config_dir):
        return False, "not logged in"  # asking claude would create the folder
    try:
        data = json.loads(run_auth(["status", "--json"], config_dir).stdout)  # exit code 1: not logged in
        if not data["loggedIn"]:
            return False, "not logged in"
    except FileNotFoundError as e:
        return False, str(e)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return False, "status unknown"
    who = " · ".join(filter(None, (data.get("email"), data.get("orgName"))))
    return True, who or "logged in"


def auth_logout(config_dir: str | None) -> str:
    """Log an account out. Returns what went wrong, or ''."""
    try:
        out = run_auth(["logout"], config_dir)
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)
    return "" if out.returncode == 0 else (out.stderr or out.stdout).strip() or f"exit code {out.returncode}"


def open_tab(
    workdir: str, title: str, args: list[str], window: str, config_dir: str | None = None, command: str = ""
) -> None:
    title = title.replace(";", ",")  # ';' separates commands for wt.exe
    cmd = f"$Host.UI.RawUI.WindowTitle = {ps_quote(title)}; {claude_command(args, config_dir, command)}"
    encoded = base64.b64encode(cmd.encode("utf-16-le")).decode()
    profile = [] if command else ["-NoProfile"]  # a custom command may be defined in the profile
    shell = ["powershell.exe", "-NoExit", *profile, "-EncodedCommand", encoded]
    wt = shutil.which("wt")
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if wt:
        subprocess.Popen(
            [
                wt,
                "-w",
                target_window(window),
                "new-tab",
                "--title",
                title,
                "--suppressApplicationTitle",
                "-d",
                workdir,
                *shell,
            ],
            **quiet,
        )
    else:
        subprocess.Popen(shell, cwd=workdir, creationflags=subprocess.CREATE_NEW_CONSOLE)
