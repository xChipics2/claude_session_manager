# SPDX-License-Identifier: GPL-3.0-or-later
"""Settings (config.toml, edited by hand or in the settings panel) and state (state.json, changed from the app).

Both live in the data folder: %APPDATA%\\claude-launcher on Windows,
~/.config/claude-launcher elsewhere, or $CLAUDE_LAUNCHER_HOME if set.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import tomlkit
from tomlkit import TOMLDocument
from tomlkit.items import String

from claude_launcher.sessions import DEFAULT_CONFIG_DIR, norm, under


def data_dir() -> Path:
    env = os.environ.get("CLAUDE_LAUNCHER_HOME")
    if env:
        return Path(env)
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / "claude-launcher"


def toml_str(s: str) -> str:
    return f"'{s}'" if "'" not in s and "\n" not in s else json.dumps(s)


def toml_list(items: list[str]) -> str:
    return "[" + ", ".join(toml_str(i) for i in items) + "]"


CONFIG_TEMPLATE = """\
# Claude launcher settings. Press s in the launcher to change the folders and accounts;
# the rest is edited here. Favourites and hidden items live in state.json.

# Folders shown as trees. Git repos inside them are found automatically.
roots = {roots}
# Folder names never shown or searched.
skip = ['_archive', '_clutter', '.vscode', '.venv', 'node_modules', '__pycache__']
# How deep to look for git repos below each root.
scan_depth = 3

# Remote Control: every session gets --remote-control "<name_prefix> - <title>".
remote_control = true
# Empty = this computer's name.
name_prefix = ''

# Extra arguments for every claude launch, e.g. ['--model', 'opus'].
claude_args = []
# PowerShell command that starts Claude, e.g. a function of your profile: 'Start-Claude -Account work'.
# It gets the arguments (--resume <id> ...). If set, the PowerShell profile is loaded. '' = plain claude.
claude_command = ''

# Look for a new version when the launcher starts (at most once a day).
check_updates = true

# Windows Terminal window for new tabs: '' = the window the launcher runs in.
window = ''

# Several Claude accounts, each with its own Claude Code folder (see the README).
# default_account must stay above the first [section].
#   default_account = 'personal'
#   [accounts.personal]              # no config_dir: the normal ~/.claude
#   [accounts.work]
#   config_dir = '~/.claude-work'
#   remote_control = false           # optional, overrides the setting above

# Per-folder extras. Key: path relative to the first root (or absolute).
#   [folders.'experiments\\my_repo']
#   claude_args = ['--add-dir', 'other_repo']
#   account = 'work'                 # for new sessions here and in its subfolders
"""


IMPLICIT_ACCOUNT = "personal"  # what the settings panel calls ~/.claude when no accounts are configured


@dataclass(frozen=True)
class Account:
    """A Claude login. Claude Code keeps the login, settings and sessions of each one in its own folder."""

    name: str
    config_dir: str = ""  # "" = the normal ~/.claude
    remote_control: bool | None = None  # None = the general setting

    @property
    def projects_dir(self) -> Path:
        return (Path(self.config_dir) if self.config_dir else DEFAULT_CONFIG_DIR) / "projects"


@dataclass
class Config:
    roots: list[str]
    skip: list[str] = field(default_factory=list)
    scan_depth: int = 3
    remote_control: bool = True
    name_prefix: str = ""
    claude_args: list[str] = field(default_factory=list)
    claude_command: str = ""
    window: str = ""
    check_updates: bool = True
    folders: dict[str, dict] = field(default_factory=dict)  # norm(abs path) -> settings
    accounts: dict[str, Account] = field(default_factory=dict)  # empty = one account, ~/.claude
    default_account: str = ""

    def projects_dirs(self) -> dict[str, Path]:
        """Account name -> where its sessions are."""
        return {a.name: a.projects_dir for a in (self.accounts or {"": Account("")}).values()}

    def folder_account(self, folder: str) -> str:
        """The account for new sessions in folder: set on it or its nearest parent, else the default."""
        n = norm(folder)
        matches = [k for k, v in self.folders.items() if v.get("account") and under(n, k)]
        return self.folders[max(matches, key=len)]["account"] if matches else self.default_account

    def config_dir(self, account: str) -> str | None:
        """CLAUDE_CONFIG_DIR for an account: "" = must be unset, None = no accounts configured, leave it alone."""
        return self.accounts[account].config_dir if self.accounts else None

    def folder_args(self, folder: str) -> list[str]:
        return list(self.folders.get(norm(folder), {}).get("claude_args", []))

    def resolve(self, path: str) -> str:
        """A path from the user: absolute, or relative to the first root."""
        path = os.path.expanduser(path.strip().strip('"'))
        return os.path.normpath(path if os.path.isabs(path) else os.path.join(self.roots[0], path))


def ensure_config(path: Path, default_root: str) -> bool:
    """Write a default config.toml if there is none. Returns True if one was created."""
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(CONFIG_TEMPLATE.format(roots=toml_list([default_root])), encoding="utf-8")
    return True


def load_accounts(data: dict) -> tuple[dict[str, Account], str]:
    accounts: dict[str, Account] = {}
    used: dict[str, str] = {}  # folder -> account
    for name, val in (data.get("accounts") or {}).items():
        # Also the name of its trash folder, so it must be a valid folder name
        if not name or name != name.strip() or name.endswith(".") or re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
            raise ValueError(f"config.toml: account name '{name}' is empty, ends with '.' or has one of <>:\"/\\|?*")
        d = os.path.expanduser(val.get("config_dir", ""))
        if d and not os.path.isabs(d):
            raise ValueError(f"config.toml: config_dir of account '{name}' must be absolute or start with '~'.")
        # ~/.claude must stay "": with CLAUDE_CONFIG_DIR set to it, Claude Code would read
        # ~/.claude/.claude.json instead of ~/.claude.json
        d = "" if not d or norm(d) == norm(str(DEFAULT_CONFIG_DIR)) else os.path.normpath(d)
        if norm(d) in used:
            raise ValueError(f"config.toml: accounts '{used[norm(d)]}' and '{name}' use the same folder.")
        used[norm(d)] = name
        accounts[name] = Account(name, d, val.get("remote_control"))
    default = data.get("default_account") or next(iter(accounts), "")
    names = [default] + [v["account"] for v in (data.get("folders") or {}).values() if v.get("account")]
    for name in filter(None, names):
        if name not in accounts:
            raise ValueError(f"config.toml: account '{name}' has no [accounts.{name}] section.")
    return accounts, default


def load_config(path: Path) -> Config:
    return parse_config(path.read_text(encoding="utf-8"))


def parse_config(text: str) -> Config:
    data = tomllib.loads(text)
    roots = [os.path.normpath(os.path.expanduser(r)) for r in data.get("roots", [])] or [os.getcwd()]
    folders = {}
    for key, val in (data.get("folders") or {}).items():
        p = key if os.path.isabs(key) else os.path.join(roots[0], key)
        folders[norm(p)] = val
    accounts, default_account = load_accounts(data)
    return Config(
        roots=roots,
        skip=list(data.get("skip", [])),
        scan_depth=int(data.get("scan_depth", 3)),
        remote_control=bool(data.get("remote_control", True)),
        name_prefix=data.get("name_prefix") or socket.gethostname().lower(),
        claude_args=list(data.get("claude_args", [])),
        claude_command=data.get("claude_command", "").strip(),
        window=data.get("window", ""),
        check_updates=bool(data.get("check_updates", True)),
        folders=folders,
        accounts=accounts,
        default_account=default_account,
    )


# Changes from the settings panel ------------------------------------------
def edit_config(path: Path, change: Callable[[TOMLDocument], None]) -> Config:
    """Apply a change to config.toml, keeping its comments and layout. Nothing is written if the
    result isn't valid (ValueError). The previous version is kept as config.toml.bak."""
    old = path.read_text(encoding="utf-8")
    doc = tomlkit.parse(old)
    change(doc)
    text = tomlkit.dumps(doc)
    cfg = parse_config(text)
    path.with_name(path.name + ".bak").write_text(old, encoding="utf-8")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return cfg


def _string(s: str) -> String:
    return tomlkit.string(s, literal="'" not in s)  # literal: no doubled backslashes


def _root_path(root: str) -> str:
    return os.path.normpath(os.path.expanduser(root))


def add_root(doc: TOMLDocument, path: str) -> None:
    if any(norm(_root_path(r)) == norm(path) for r in doc.get("roots", [])):
        raise ValueError(f"Already in the list: {path}")
    if "roots" not in doc:
        doc["roots"] = tomlkit.array()
    doc["roots"].append(_string(path))


def remove_root(doc: TOMLDocument, path: str) -> None:
    roots = doc.get("roots", [])
    if len(roots) < 2:
        raise ValueError("At least one folder is needed: add another one first.")
    i = next((i for i, r in enumerate(roots) if norm(_root_path(r)) == norm(path)), None)
    if i is None:
        raise ValueError(f"Not in config.toml: {path}")
    if i == 0:  # [folders] keys are relative to the first root: keep them pointing at the same folders
        folders = doc.get("folders", {})
        for key in [k for k in folders if not os.path.isabs(k)]:
            settings = folders[key]
            del folders[key]
            folders[os.path.normpath(os.path.join(_root_path(roots[0]), key))] = settings
    del roots[i]


def add_account(doc: TOMLDocument, name: str, config_dir: str) -> None:
    if not doc.get("accounts"):
        # Until now there was only ~/.claude: list it too, or its sessions would disappear
        doc["accounts"] = tomlkit.table(is_super_table=True)
        doc["accounts"][IMPLICIT_ACCOUNT] = tomlkit.table()
        doc["default_account"] = _string(IMPLICIT_ACCOUNT)
    if name.lower() in (a.lower() for a in doc["accounts"]):
        raise ValueError(f"There is already an account '{name}'.")
    table = tomlkit.table()
    table["config_dir"] = _string(config_dir)
    doc["accounts"][name] = table


def rename_account(doc: TOMLDocument, old: str, new: str) -> None:
    """Change what an account is called here. Its folder and login stay the same."""
    if not doc.get("accounts"):  # ~/.claude, not listed yet
        doc["accounts"] = tomlkit.table(is_super_table=True)
        doc["accounts"][new] = tomlkit.table()
        return
    names = list(doc["accounts"])
    if old not in names:
        raise ValueError(f"Not in config.toml: {old}")
    if new.lower() in (n.lower() for n in names if n != old):
        raise ValueError(f"There is already an account '{new}'.")
    default = doc.get("default_account") or names[0]
    # Put it and the ones after it back in the same order
    tables = [(new if n == old else n, doc["accounts"][n]) for n in names[names.index(old) :]]
    for n in names[names.index(old) :]:
        del doc["accounts"][n]
    if "accounts" not in doc:
        doc["accounts"] = tomlkit.table(is_super_table=True)
    for n, table in tables:
        doc["accounts"][n] = table
    for settings in doc.get("folders", {}).values():
        if settings.get("account") == old:
            settings["account"] = _string(new)
    doc["default_account"] = _string(new if default == old else default)


def remove_account(doc: TOMLDocument, name: str) -> None:
    """Take an account off the list (its folder and login stay). Folders set to it go back to the default."""
    accounts = doc.get("accounts", {})
    if len(accounts) < 2:
        raise ValueError("At least one account is needed.")
    if name not in accounts:
        raise ValueError(f"Not in config.toml: {name}")
    del accounts[name]
    for settings in doc.get("folders", {}).values():
        if settings.get("account") == name:
            del settings["account"]
    if doc.get("default_account") == name:
        doc["default_account"] = _string(next(iter(doc["accounts"])))


def set_default_account(doc: TOMLDocument, name: str) -> None:
    if doc.get("accounts"):
        doc["default_account"] = _string(name)


class State:
    """Favourites, hidden items, expanded tree nodes and the last update check."""

    def __init__(self, path: Path) -> None:
        self.path = path
        d: dict = {}
        with contextlib.suppress(OSError, ValueError):  # missing or broken: start empty
            d = json.loads(path.read_text(encoding="utf-8"))
        self.fav_folders: set[str] = set(d.get("favourite_folders", []))
        self.fav_sessions: set[str] = set(d.get("favourite_sessions", []))
        self.hidden_folders: set[str] = set(d.get("hidden_folders", []))
        self.hidden_sessions: set[str] = set(d.get("hidden_sessions", []))
        self.expanded: set[str] = set(d.get("expanded", ["g:fav"]))
        self.update_checked: float = d.get("update_checked", 0)
        self.skipped_version: str = d.get("skipped_version", "")

    def save(self) -> None:
        d = {
            "favourite_folders": sorted(self.fav_folders),
            "favourite_sessions": sorted(self.fav_sessions),
            "hidden_folders": sorted(self.hidden_folders),
            "hidden_sessions": sorted(self.hidden_sessions),
            "expanded": sorted(self.expanded),
            "update_checked": self.update_checked,
            "skipped_version": self.skipped_version,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    @staticmethod
    def toggle(s: set[str], key: str) -> bool:
        """Add or remove key; returns True if it is now in the set."""
        if key in s:
            s.discard(key)
            return False
        s.add(key)
        return True
