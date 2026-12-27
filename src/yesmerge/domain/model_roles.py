"""The model and the effort of each role of the development cycle, the one place that maps a role to its
model id.

A model upgrade changes one line here and adds the new model's price row to
`yesmerge.domain.model_prices.MODEL_PRICES`. The upgrade keeps the old model's price row, because
recorded runs name the old id. `tests/test_pricing.py` fails when a role's model has no price row.

`yesmerge model <role>` prints a role's model, so a review skill or a project's command reads it from
here. Every id is immutable, never an alias such as `opus`, because an alias that moves would mix
two model versions in one review record."""

from typing import Literal

ModelRole = Literal["claude-strong", "claude-strongest", "codex-fast", "codex-strong", "gemini-fast", "gemini-strong"]

#: The roles `gemini-fast` and `gemini-strong` pin a Gemini model, because `agy` also serves Claude models. An
#: `agy` model id names its effort too. `agy models` listed no Gemini 4 Carbon model on 2026-11-22, so the role
#: `gemini-strong` names Gemini 4 Neon. On 2026-11-22, a measurement replayed round 1 of three earlier PRs
#: with Neon and with Gemini 4 Argon. Neon named every defect that Argon named. Neon also named the escape
#: that one of the three PRs brought. One Neon run took about 1.45 points of the week of "Gemini Models", so
#: that week holds about 69 Neon runs. One Argon run took about 6.9 points of the Argon week, which holds about
#: 14 Argon runs. The role `gemini-fast` names Gemini Helium, the successor of Gemini 4 Hydrogen. On 2026-12-20,
#: a measurement replayed round 1 of three merged PRs with both models. Helium named every accepted defect that
#: Hydrogen named, and two more, of the scores 7 and 8. The three Helium runs cost $1.62 at list price, and the
#: three Hydrogen runs $2.53. One Helium run took 0.25 to 0.41 points of the same week of "Gemini Models". It
#: is a range, because two readings of one moment differ by up to 0.5 points. So that week holds at least 240
#: Helium runs. The role `claude-strong` names Claude Opus 5.6, the model that Anthropic's models overview tells
#: new work to start on from 2026-12-21. On 2026-12-27, a measurement replayed round 1 of three merged PRs with
#: Opus 5.6 and with Opus 5.5, both at `high`. Opus 5.6 named every accepted defect that Opus 5.5 named, and one
#: more, of the score 7. The three Opus 5.6 runs cost $4.37 at list price, and the three Opus 5.5 runs $3.53.
#: One Opus 5.6 run cost at most 1.7 times the Opus 5.5 run on the same PR. The replay measured only the review,
#: so no measurement covers the worker, which runs on this role too.

MODEL_OF_ROLE: dict[ModelRole, str] = {
    "claude-strong": "claude-opus-5-6",
    "claude-strongest": "claude-fable-5-2",
    "codex-fast": "gpt-6.1-terra",
    "codex-strong": "gpt-6.2-sol",
    "gemini-fast": "gemini-helium-high",
    "gemini-strong": "gemini-4-neon-high",
}

#: The reasoning effort of each role when no round sets another, such as `LATER_ROUND_CLAUDE_EFFORT` of
#: a later round. Each role pins its effort, so that the human's own settings of the CLI decide neither
#: the depth of a run nor what its record shows. Decision D26 of the project review of 2026-10-30 starts
#: the Codex reviewer run at `high`. Anthropic's guidance on effort, read 2026-11-06, recommends `high`
#: for hard coding work, so each Claude role runs at `high` too.
EFFORT_OF_ROLE: dict[ModelRole, str] = {
    "claude-strong": "high",
    "claude-strongest": "high",
    "codex-fast": "high",
    "codex-strong": "high",
    "gemini-fast": "high",
    "gemini-strong": "high",
}

#: The role whose model a runner's worker starts on, unless `[runner] worker_model` names a command.
#: The worker runs at the effort of this role, also on the model that the command prints.
WORKER_ROLE: ModelRole = "claude-strong"
