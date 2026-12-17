import pytest

from yesmerge.store.slot_locks import held_lock


def test_held_lock_refuses_an_empty_list_of_lock_files() -> None:
    with pytest.raises(ValueError, match="at least one lock file"), held_lock([], 1.0):
        pass
