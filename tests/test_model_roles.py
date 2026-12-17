"""`yesmerge model`, which prints the model id of a role of the development cycle."""

from typing import get_args

import pytest

from yesmerge.cli import main
from yesmerge.domain.model_roles import MODEL_OF_ROLE, ModelRole


def test_every_role_has_one_immutable_model_id() -> None:
    assert set(MODEL_OF_ROLE) == set(get_args(ModelRole))
    assert all(model not in {"opus", "sonnet", "haiku"} for model in MODEL_OF_ROLE.values())


@pytest.mark.parametrize("role", get_args(ModelRole))
def test_the_command_prints_the_model_id_of_a_role(role: ModelRole, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["model", role]) == 0
    assert capsys.readouterr().out == f"{MODEL_OF_ROLE[role]}\n"
