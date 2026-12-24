# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from claude_launcher import terminal, update
from claude_launcher.config import Config, State
from claude_launcher.model import Model
from claude_launcher.sessions import SessionIndex, project_dir_for

ID1 = "11111111-1111-4111-8111-111111111111"
ID2 = "22222222-2222-4222-8222-222222222222"
ID3 = "33333333-3333-4333-8333-333333333333"
ID4 = "44444444-4444-4444-8444-444444444444"


def dump(obj: dict) -> str:
    return json.dumps(obj, separators=(",", ":"))  # compact, like Claude Code writes it


def write_session(
    projects: Path,
    cwd: str,
    sid: str,
    *,
    title: str | None = None,
    ai_title: str | None = None,
    prompts: tuple[str, ...] = ("hello",),
    remote: bool = False,
    branch: str = "main",
    mtime: float | None = None,
) -> Path:
    d = project_dir_for(cwd, projects)
    d.mkdir(parents=True, exist_ok=True)
    common = {"cwd": cwd, "sessionId": sid, "gitBranch": branch, "entrypoint": "sdk-cli" if remote else "cli"}
    lines = [
        {"type": "mode", "mode": "default", "sessionId": sid},
        {"type": "user", "message": {"role": "user", "content": "<command-name>/clear</command-name>"}, **common},
        {"type": "user", "message": {"role": "user", "content": "caveat"}, "isMeta": True, **common},
    ]
    for p in prompts:
        lines.append({"type": "user", "message": {"role": "user", "content": p}, **common})
        lines.append({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text"}]}, **common})
    if prompts:
        lines.append({"type": "last-prompt", "lastPrompt": prompts[-1], "sessionId": sid})
    if title:
        lines.append({"type": "custom-title", "customTitle": title, "sessionId": sid})
    if ai_title:
        lines.append({"type": "ai-title", "aiTitle": ai_title, "sessionId": sid})
    if remote:
        lines.append({"type": "bridge-session", "sessionId": sid})
    f = d / f"{sid}.jsonl"
    f.write_text("\n".join(dump(line) for line in lines) + "\n", encoding="utf-8")
    if mtime:
        os.utime(f, (mtime, mtime))
    return f


@dataclass
class Workspace:
    tmp: Path
    root: Path
    projects: Path

    def path(self, *parts: str) -> str:
        return str(self.root.joinpath(*parts))

    def session(self, cwd: str, sid: str, **kw) -> Path:
        return write_session(self.projects, cwd, sid, **kw)

    def index(self, projects_dirs: dict[str, Path] | None = None) -> SessionIndex:
        ix = SessionIndex(self.tmp / "cache" / "index.json", projects_dirs or {"": self.projects})
        ix.refresh()
        return ix

    def model(self, **cfg) -> Model:
        config = Config(roots=[str(self.root)], name_prefix="pc", **cfg)
        return Model(config, State(self.tmp / "state.json"), self.index())


@pytest.fixture
def short_tmp() -> Iterator[Path]:
    """Project folder names encode the whole path: keep it short for Windows' path limit."""
    d = Path(tempfile.mkdtemp(prefix="cl"))
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def ws(short_tmp: Path) -> Workspace:
    """roots: repos/alpha (git), repos/group/beta (git), repos/group/gamma (plain folder)."""
    tmp_path = short_tmp
    root = tmp_path / "repos"
    for p in ("alpha/.git", "group/beta/.git", "group/gamma"):
        (root / p).mkdir(parents=True)
    projects = tmp_path / "projects"
    projects.mkdir()
    return Workspace(tmp_path, root, projects)


@pytest.fixture(autouse=True)
def no_real_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never look at the claude processes running on the test machine, nor contact GitHub."""
    monkeypatch.setattr(terminal, "running_sessions", lambda: {})
    monkeypatch.setattr(terminal, "session_states", lambda: {})
    monkeypatch.setattr(terminal, "auth_status", lambda config_dir: (False, "not logged in"))
    monkeypatch.setattr(terminal, "auth_logout", lambda config_dir: "not in tests")

    def no_network(url: str, timeout: float = 0) -> bytes:
        raise OSError("no network in tests")

    monkeypatch.setattr(update, "fetch", no_network)
    monkeypatch.setattr(update, "final_url", no_network)
