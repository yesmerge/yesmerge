"""The locked rewrite of a dotenv file that holds secrets, such as `worker.env` or `notices.env`: a
lock file beside the file makes a second run wait until the first run wrote the file, and the file
gets the mode 600, which lets only the human read it on POSIX."""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from yesmerge.config.files import dotenv_text_or_empty, dotenv_text_values, dotenv_text_with
from yesmerge.config.github_apps import write_private
from yesmerge.store.slot_locks import held_lock

#: How long a second run waits before it looks again at the lock of the first run.
_LOCK_WAIT_SECONDS = 0.1


@dataclass
class DotenvRewrite:
    """The text of the file before the rewrite, and the change of each name that the caller sets: a
    new value, or None to remove the name."""

    old_text: str
    changes: dict[str, str | None] = field(default_factory=dict)

    @property
    def old_values(self) -> dict[str, str]:
        """The values that the file set before the rewrite."""
        return dotenv_text_values(self.old_text)


@contextmanager
def private_dotenv_rewrite(path: Path) -> Generator[DotenvRewrite]:
    """Hold the lock of `path`, and yield the rewrite with the file's text. A file that cannot be read
    refuses before the `with` block of the caller runs. When that block ends without an exception, read
    the file again, and write it with the changes of the rewrite, with every other line kept. So a line
    that the human saves in an editor during the block, such as during a browser sign-in, stays. An
    exception leaves the file as it was."""
    with held_lock([path.with_name(f"{path.name}.lock")], _LOCK_WAIT_SECONDS):
        rewrite = DotenvRewrite(dotenv_text_or_empty(path))
        yield rewrite
        write_private(path, dotenv_text_with(dotenv_text_or_empty(path), rewrite.changes).encode())
