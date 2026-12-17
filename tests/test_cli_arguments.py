"""A command whose arguments its model refuses prints one line and exits 1, without a traceback."""

import pytest
from pydantic import BaseModel, create_model

from yesmerge import cli
from yesmerge.cli import backlog, parser
from yesmerge.models.evidence import CheckResult


@pytest.mark.parametrize(
    ("module", "model", "argv"),
    [
        (parser, CheckResult, ["evidence", "record", "7", "precommit", "--passed", "--detail", "clean"]),
        (
            backlog,
            backlog.BacklogItem,
            ["backlog", "file", "--title", "t", "--why", "w", "--where", "x", "--source", "s", "--from-pr", "7"],
        ),
    ],
)
def test_a_refused_argument_model_prints_one_line(  # noqa: PLR0913
    module: object,
    model: type[BaseModel],
    argv: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The parsers type every option, so a model that needs one more option stands in for a refused value.
    refusing_model = create_model(model.__name__, __base__=model, refused_option=(int, ...))
    monkeypatch.setattr(module, model.__name__, refusing_model)

    assert cli.main(argv) == 1

    assert capsys.readouterr().err == "yesmerge: the arguments are refused: refused_option: Field required\n"


def test_the_version_option_prints_what_the_version_command_prints(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["version"]) == 0
    printed_by_the_command = capsys.readouterr().out

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["--version"])

    assert exit_info.value.code == 0
    assert capsys.readouterr().out == printed_by_the_command
