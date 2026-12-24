# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the
project uses [semantic versioning](https://semver.org/).

## [Unreleased]

### Added
- Open sessions are grouped at the top by what they are doing (waiting for you, working, finished), with
  the time since. The state comes from `~/.claude/sessions`, which is not a documented format: when it
  can't be read, a session is shown as just open.
- Keys 1-9, or Enter on an open session, switch to its tab.
- Filters in the search box: `:espera`, `:trabajando`, `:lista`, `:hoy` and `:<folder>`.
- The details show the end of the conversation and the changed files in git; `+` makes them wider.
- `z` undoes deleting or hiding, until the launcher is closed.
- Every action is in the command palette (Ctrl+P); the footer lists only the most used keys.
- Catppuccin theme, and a chart of the sessions last used on each of the past 14 days.

### Changed
- Tabs show Claude's own title, which says whether it is working, instead of a fixed one.

## [0.4.0] - 2026-12-18

### Added
- Automatic updates of the exe: at start, at most once a day, it looks for a new release and offers to
  install it. The download is verified, and the old version stays if anything fails. *Check for
  updates* in the settings panel looks at once; `check_updates = false` turns the check off.
- Rename an account in the settings panel, including the normal `~/.claude` one. Account names can now
  have spaces and other characters, e.g. `University lab`.
- Log out of an account from the settings panel.
- `update.cmd`: double-click it in a clone of the repo to pull, build and install the latest version.

### Fixed
- `--install` creates the desktop shortcut also when Windows Terminal isn't found; it then starts the
  launcher in a plain console window.

## [0.3.0] - 2026-12-18

### Added
- Settings panel (`s`): add and remove the folders shown as trees and the Claude accounts, choose the
  default account, see who each account is logged in as, and open the login for one. Changes apply at
  once. Comments in `config.toml` are kept, except those in the section of a removed account; the
  previous version is saved as `config.toml.bak`.

## [0.2.0] - 2026-12-15

### Added
- Several Claude accounts (`[accounts.<name>]` in `config.toml`), each with its own Claude Code
  folder: their sessions appear in one tree, marked with the account, and resume with its login.
  New sessions use the folder's `account` or `default_account`; Tab in the dialog switches.
  Remote Control can be set per account. Without `[accounts]` nothing changes.

## [0.1.3] - 2026-12-11

### Added
- Rename a session (`e` or F2), the same way Claude Code's `/rename` does.
- Delete a session (Delete key, after confirming): the transcript goes to a trash folder in the
  settings folder, from where it can be restored.
- Create a folder inside the selected one (`a`); it is selected, ready for a new session.

## [0.1.2] - 2026-12-01

### Added
- Expanding a folder lists all its subfolders, not only those with sessions or a git repo,
  and every existing folder has a "+ New session" entry. Folders without sessions are dimmed.

## [0.1.1] - 2026-11-27

### Fixed
- The desktop shortcut opened a plain terminal until Windows Terminal was restarted, because
  it went through the newly added profile. It now starts the launcher directly.

### Added
- The exe writes a crash to `error.log` in the settings folder and keeps the window open.

## [0.1.0] - 2026-11-27

First release.

### Added
- Tree of Claude Code sessions grouped by folder, with the git repos under the configured
  roots found automatically, plus groups for other locations and folders that no longer exist.
- Details pane: status, last activity, folder, worktree, branch, first and last prompt, and
  the exact command that will run.
- Open a session in a new Windows Terminal tab (Enter or double click), or start a new one in
  any folder, optionally named; every launch can enable Remote Control.
- Detection of sessions already open in a tab, so they are not resumed twice.
- Favourites, hidden items, search across titles, prompts, branches and folders.
- Move a session to another folder (for repos that were moved or renamed); the original
  transcript is kept as a backup.
- Command line: `--list`, `--favourites`, `--move`, `--dry-run`, `--install`, `--uninstall`.
- Windows Terminal profile and desktop shortcut (`--install`), and a one-file `.exe` build.

[0.4.0]: https://github.com/andry3vi/claude_session_manager/releases/tag/v0.4.0
[0.3.0]: https://github.com/andry3vi/claude_session_manager/releases/tag/v0.3.0
[0.2.0]: https://github.com/andry3vi/claude_session_manager/releases/tag/v0.2.0
[0.1.3]: https://github.com/andry3vi/claude_session_manager/releases/tag/v0.1.3
[0.1.2]: https://github.com/andry3vi/claude_session_manager/releases/tag/v0.1.2
[0.1.1]: https://github.com/andry3vi/claude_session_manager/releases/tag/v0.1.1
[0.1.0]: https://github.com/andry3vi/claude_session_manager/releases/tag/v0.1.0
