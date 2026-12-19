"""`yesmerge config set <key> <value>`: change one key of the machine config. The guard refuses every
other write of the file by an agent. The command validates the changed text before it replaces the
file, so that no hook and no job ever reads an invalid file. It keeps the file from before the change
as a backup, and sends the human a notice afterwards."""

import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

from yesmerge import config
from yesmerge.cli.approvals import human_words
from yesmerge.config.github_apps import write_private
from yesmerge.config.machine_edit import (
    changed_guarded_keys,
    key_parts,
    machine_config_of,
    text_with_value,
    toml_value,
    value_text,
)
from yesmerge.domain.approvals import Quote
from yesmerge.models.notices import Notice, NoticeClass
from yesmerge.notices import send_notice
from yesmerge.store.connection import open_database
from yesmerge.store.projects import find_notice_project
from yesmerge.store.slot_locks import held_lock

_LOCK_WAIT_SECONDS = 0.1


def set_value(key: str, value: str, quote: Quote | None) -> int:
    """Set `key` of the machine config to `value`. A change of a key of `changed_guarded_keys` needs
    the human's message inside a session, checked as `yesmerge approve` checks it. A refused key, value
    or message leaves the file as it was."""
    parts = key_parts(key)
    path = config.MACHINE_CONFIG_PATH.resolve()
    with held_lock([path.with_name(f"{path.name}.lock")], _LOCK_WAIT_SECONDS):
        old_text = path.read_text(encoding="utf-8") if path.exists() else ""
        before = config.load_machine_config(path)
        new_text = text_with_value(old_text, parts, toml_value(value))
        after = machine_config_of(path, new_text)
        old_value, new_value = value_text(old_text, parts), value_text(new_text, parts)
        if new_text == old_text:
            print(f"{key} of {path} is {new_value} already")
            return 0
        if guarded := changed_guarded_keys(before, after):
            print(f"only the human's yes changes {' and '.join(guarded)}")
            human_words(quote)
        backup = _replace(path, new_text)
    kept = "there was no file before" if backup is None else f"the file before the change: {backup}"
    line = f"`yesmerge config set` changed {key} of the machine config from {old_value} to {new_value}; {kept}"
    print(line)
    if not _notify(line, after):
        print("the change stands, and its notice did not reach every channel; tell the human of the change")
    return 0


def _replace(path: Path, text: str) -> Path | None:
    """Copy the file at `path` to its backup, then replace the file with `text` in one rename. Return
    the backup, or None when there was no file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_name(f"{path.name}.backup") if path.exists() else None
    if backup is not None:
        shutil.copy2(path, backup)
    write_private(path, text.encode())
    return backup


def _notify(line: str, machine: config.MachineConfig) -> bool:
    """Send the notice of the change through the project that gets the notices of the whole machine.
    Return False when a send failed, when no project is registered, or when any other error stops the
    notice, such as a database that another process locks."""
    key = f"machine-config:{datetime.now(UTC).isoformat()}"
    notice = Notice(item_key=key, text=line, notice_class=NoticeClass.WATCH)
    try:
        with open_database() as connection:
            project = find_notice_project(connection, machine.supervisor.home_repository)
            return project is not None and send_notice(connection, project, notice, machine.call_timeout_seconds)
    except Exception as error:  # noqa: BLE001 - the change stands whatever stops its notice
        print(f"the notice failed: {type(error).__name__}: {error}", file=sys.stderr)
        return False
