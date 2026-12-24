# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import base64
import os

from claude_launcher import terminal
from claude_launcher.config import State, ensure_config, load_config
from claude_launcher.sessions import norm


def test_default_config_is_created_and_loads(tmp_path):
    cfg_file = tmp_path / "config.toml"
    assert ensure_config(cfg_file, r"C:\work") is True
    assert ensure_config(cfg_file, r"C:\other") is False  # never overwritten
    cfg = load_config(cfg_file)
    assert cfg.roots == [os.path.normpath(r"C:\work")]
    assert cfg.remote_control
    assert cfg.name_prefix  # falls back to the computer name


def test_folder_settings_are_relative_to_the_first_root(tmp_path):
    root = tmp_path / "root"
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        f"roots = ['{root}']\nname_prefix = 'x'\n[folders.'sub/repo']\nclaude_args = ['--add-dir', 'y']\n",
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    assert cfg.folder_args(str(root / "sub" / "repo")) == ["--add-dir", "y"]
    assert cfg.folder_args(str(root / "other")) == []
    assert cfg.resolve("sub") == str(root / "sub")
    assert cfg.resolve(str(tmp_path)) == str(tmp_path)


def test_state_round_trip(tmp_path):
    st = State(tmp_path / "s" / "state.json")
    assert st.toggle(st.fav_sessions, "a") is True
    assert st.toggle(st.fav_sessions, "a") is False
    st.toggle(st.fav_folders, norm(r"C:\x"))
    st.hidden_sessions.add("h")
    st.save()
    again = State(tmp_path / "s" / "state.json")
    assert again.fav_folders == {norm(r"C:\x")}
    assert again.hidden_sessions == {"h"}
    assert again.fav_sessions == set()


def test_claude_command_quotes_for_powershell():
    assert terminal.claude_command(["--resume", "id", "-n", "it's"]) == "claude '--resume' 'id' '-n' 'it''s'"


def test_target_window(monkeypatch):
    assert terminal.target_window("named") == "named"
    monkeypatch.setenv("WT_SESSION", "x")
    assert terminal.target_window("") == "0"
    monkeypatch.delenv("WT_SESSION")
    assert terminal.target_window("") == "claude"


def test_open_tab_runs_windows_terminal(monkeypatch):
    calls = []
    monkeypatch.setattr(terminal.shutil, "which", lambda name: r"C:\wt.exe")
    monkeypatch.setattr(terminal.subprocess, "Popen", lambda args, **kw: calls.append(args))
    monkeypatch.setenv("WT_SESSION", "x")
    terminal.open_tab(r"C:\work", "a;b", ["--resume", "id"], "")
    (args,) = calls
    assert args[:7] == [r"C:\wt.exe", "-w", "0", "new-tab", "--title", "a,b", "-d"]
    assert args[7] == r"C:\work"
    script = base64.b64decode(args[-1]).decode("utf-16-le")
    assert script.endswith("claude '--resume' 'id'")


def test_shortcut_without_windows_terminal(monkeypatch):
    from claude_launcher import install

    monkeypatch.setattr(install.shutil, "which", lambda name: None)
    monkeypatch.setattr(install, "launcher_command", lambda: [r"C:\x\claude-launcher.exe"])
    assert install.shortcut_target(r"C:\work") == (r"C:\x\claude-launcher.exe", "")
    monkeypatch.setattr(install.shutil, "which", lambda name: r"C:\wt.exe")
    assert install.shortcut_target(r"C:\work") == (r"C:\wt.exe", install.shortcut_arguments(r"C:\work"))


def test_shortcut_starts_the_launcher_without_the_profile():
    from claude_launcher import install

    args = install.new_window_args(r"C:\work")
    assert args[:3] == ["-w", "new", "new-tab"]
    assert "-p" not in args  # a new profile is unknown until Windows Terminal restarts
    assert args[args.index("-d") + 1] == r"C:\work"
    assert args[-2:] == ["-m", "claude_launcher"]
    assert install.shortcut_arguments(r"C:\my work").count(r'"C:\my work"') == 1
