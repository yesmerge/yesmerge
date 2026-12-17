"""The two tables of the reviewer vendors: the decisions per vendor, and the origin functions per vendor."""

from typing import get_args

import pytest

from yesmerge.cli.vendor_origins import VENDOR_ORIGINS
from yesmerge.domain.vendors import VENDORS
from yesmerge.models.reviews import Vendor
from yesmerge.prompts import PACKAGE_PROMPTS


@pytest.mark.parametrize("table", [VENDORS, VENDOR_ORIGINS], ids=["decisions", "origins"])
def test_each_vendor_has_one_row(table: dict[Vendor, object]) -> None:
    assert set(table) == set(get_args(Vendor))


def test_the_substitute_of_a_vendor_is_another_vendor() -> None:
    assert all(rules.substitute != vendor for vendor, rules in VENDORS.items())


@pytest.mark.parametrize("vendor", get_args(Vendor))
def test_each_reviewer_prompt_file_of_a_vendor_exists(vendor: Vendor) -> None:
    rules = VENDORS[vendor]
    named = [rules.findings_paragraph, *([] if rules.sandbox_paragraph is None else [rules.sandbox_paragraph])]
    assert all((PACKAGE_PROMPTS / "reviewer" / name).is_file() for name in named)
