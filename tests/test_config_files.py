from pathlib import Path

import pytest

from yesmerge.config.files import dotenv_value, dotenv_values


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("abc", "abc"),
        ("  abc  ", "abc"),
        ('"abc"', "abc"),
        ("'abc'", "abc"),
        ("\"abc'", "\"abc'"),
        ('abc"', 'abc"'),
        ('"it\'s"', "it's"),
        ('"a # b"', "a # b"),
        ("https://x # prod", "https://x"),
        ("https://x\t# prod", "https://x"),
        (" # fill in later", ""),
        ('"abc" # note', "abc"),
        ("https://x#anchor", "https://x#anchor"),
        ('"', '"'),
        ("", ""),
    ],
)
def test_dotenv_value_removes_one_matching_pair_of_quotes_or_an_inline_comment(raw: str, expected: str) -> None:
    assert dotenv_value(raw) == expected


def test_dotenv_values_reads_names_exports_and_skips_comments(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("# a comment\nexport TOKEN='t0k'\nURL=https://hooks.example/x # prod\nNOEQUALS\n SPACED = \"v\" \n")
    assert dotenv_values(path) == {"TOKEN": "t0k", "URL": "https://hooks.example/x", "SPACED": "v"}
