"""The fixture that installs one add-on for each test of the add-on's own tests. The plugin of an
add-on's tests, such as `installed_insights`, holds the fixture that `only_addon` returns. The core's
plugin `clean_environment` makes the search find no add-on, so the fixture gives the search back the
entry point of that add-on alone, from the environment where `uv sync --all-packages` installed it."""

from collections.abc import Callable, Iterator
from importlib.metadata import EntryPoint, entry_points

import pytest


def only_addon(name: str) -> Callable[..., Iterator[None]]:
    """An autouse fixture that makes the search for add-ons find the add-on whose entry point is
    `name`, and no other one, after `no_installed_addons` of `clean_environment` turned the search off."""

    def this_addon_entry_points(group: str) -> tuple[EntryPoint, ...]:
        return tuple(entry_point for entry_point in entry_points(group=group) if entry_point.name == name)

    @pytest.fixture(autouse=True)
    def installed_addon(no_installed_addons: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
        from yesmerge import addons  # noqa: PLC0415 -- the plugin imports no YesMerge module at its load

        monkeypatch.setattr(addons, "entry_points", this_addon_entry_points)
        addons.installed_addons.cache_clear()
        yield
        addons.installed_addons.cache_clear()

    return installed_addon
