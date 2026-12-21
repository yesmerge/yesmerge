import codecs
from pathlib import Path

import pytest

from yesmerge.config.files import dotenv_text_with, dotenv_value, dotenv_values
from yesmerge.models import YesMergeError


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


@pytest.mark.parametrize(
    ("mark", "encoding"),
    [
        (b"", "utf-8"),
        (codecs.BOM_UTF8, "utf-8"),
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
    ],
    ids=["utf-8", "utf-8-with-a-mark", "utf-16-little-endian", "utf-16-big-endian"],
)
def test_dotenv_values_reads_each_encoding_of_windows_powershell(tmp_path: Path, mark: bytes, encoding: str) -> None:
    path = tmp_path / ".env"
    path.write_bytes(mark + "TOKEN=t0k\r\nNAME=é\r\n".encode(encoding))
    assert dotenv_values(path) == {"TOKEN": "t0k", "NAME": "é"}


@pytest.mark.parametrize(
    "content",
    [
        "NAME=é\r\n".encode("cp1252"),
        codecs.BOM_UTF16_LE + b"T\x00O",
        b"NAME=v\r\n" + "TOKEN=t0k\r\n".encode("utf-16-le"),
        "TOKEN=t0k\r\n".encode("utf-32"),
    ],
    ids=["an-ansi-file", "half-a-utf-16-character", "a-utf-16-line-added-to-utf-8", "utf-32"],
)
def test_dotenv_values_refuses_a_file_of_another_or_a_mixed_encoding(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / ".env"
    path.write_bytes(content)
    with pytest.raises(YesMergeError) as refusal:
        dotenv_values(path)
    assert str(refusal.value) == (
        f"{path} is neither UTF-8 nor UTF-16 with a byte order mark; write the file again as UTF-8"
    )


@pytest.mark.parametrize(
    ("text", "values", "written"),
    [
        ("", {"TOKEN": "t1"}, "TOKEN=t1\n"),
        ("OTHER=1", {"TOKEN": "t1"}, "OTHER=1\nTOKEN=t1\n"),
        ("# a comment\nexport TOKEN=t0\nOTHER=1\n", {"TOKEN": "t1"}, "# a comment\nOTHER=1\nTOKEN=t1\n"),
        ("TOKEN=a\nTOKEN_FILE=b\n", {"TOKEN": "t1"}, "TOKEN_FILE=b\nTOKEN=t1\n"),
        ("TOKEN=a\nURL=u\n", {"TOKEN": None, "URL": "v"}, "URL=v\n"),
        ("TOKEN=a\n", {"TOKEN": None}, ""),
    ],
)
def test_dotenv_text_with_keeps_every_other_line_and_ends_with_the_lines_of_the_values(
    text: str, values: dict[str, str | None], written: str
) -> None:
    """A None value removes the name's lines and adds no line."""
    assert dotenv_text_with(text, values) == written
