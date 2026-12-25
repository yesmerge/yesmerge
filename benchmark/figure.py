"""The figure of the cost by task: the mean list price of each roadmap task with its repair steps,
against the task's number, one line per arm, as a static SVG image.

The colors are the first four categorical slots of the light palette of the `dataviz` skill, whose
adjacent pairs that skill validated. Each arm keeps its slot, so a figure without an arm paints the
others as before. The legend and a label at the end of each line carry the arm's name."""

from collections.abc import Mapping, Sequence
from html import escape

WIDTH, HEIGHT = 720, 400
#: The space between the plot and the edges: left, right, top, bottom.
LEFT, RIGHT, TOP, BOTTOM = 64, 110, 60, 48
#: The baseline of the legend's row, and the width of one entry of it.
LEGEND_Y, LEGEND_ENTRY = 42, 120
SURFACE = "#ffffff"
TEXT_PRIMARY = "#191919"
TEXT_SECONDARY = "#666666"
GRID = "#e5e5e5"
ARM_COLORS = {"bare": "#257de0", "bare-review": "#f47230", "skills": "#00b894", "yesmerge": "#f2a600"}
OTHER_ARM_COLOR = "#666666"
Y_TICKS = 4
#: The axis numbers task 1, the last task and every task whose number this step divides.
X_TICK_STEP = 5
FONT = 'font-family="sans-serif" font-size="12"'
#: The baseline of the title, the gap between a label and what it labels, the shift that centres a
#: label's line on a point, and the baseline of the task numbers below the plot.
TITLE_Y, LABEL_GAP, CENTRE_SHIFT, TASK_NUMBER_Y = 20, 8, 4, 18
#: The width of a line, the side and the corner radius of a legend's swatch, and the indent of the
#: legend's name after its swatch.
LINE_WIDTH, SWATCH, SWATCH_RADIUS, LEGEND_INDENT = 2, 10, 2, 16


def cost_by_task_figure(costs: Mapping[str, Sequence[float]]) -> str:
    """The SVG image of `costs`: the mean list price of each roadmap task, by arm."""
    tasks = max((len(values) for values in costs.values()), default=0)
    top = max((value for values in costs.values() for value in values), default=0.0) or 1.0
    plot_width, plot_height = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM

    def x(index: int) -> float:
        return LEFT + plot_width * (index / max(tasks - 1, 1))

    def y(value: float) -> float:
        return TOP + plot_height * (1 - value / top)

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">',
        f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{SURFACE}"/>',
        f'<text x="{LEFT}" y="{TITLE_Y}" {FONT} fill="{TEXT_PRIMARY}">List price of each roadmap task with its repair steps, mean over the blocks</text>',
    ]
    for tick in range(Y_TICKS + 1):
        value = top * tick / Y_TICKS
        parts.append(
            f'<line x1="{LEFT}" x2="{LEFT + plot_width}" y1="{y(value):.1f}" y2="{y(value):.1f}" stroke="{GRID}"/>'
        )
        parts.append(
            f'<text x="{LEFT - LABEL_GAP}" y="{y(value) + CENTRE_SHIFT:.1f}" {FONT} fill="{TEXT_SECONDARY}" text-anchor="end">${value:.2f}</text>'
        )
    parts.extend(
        f'<text x="{x(index):.1f}" y="{TOP + plot_height + TASK_NUMBER_Y}" {FONT} fill="{TEXT_SECONDARY}" text-anchor="middle">{index + 1}</text>'
        for index in range(tasks)
        if index + 1 in (1, tasks) or (index + 1) % X_TICK_STEP == 0
    )
    parts.append(
        f'<text x="{LEFT + plot_width / 2}" y="{HEIGHT - LABEL_GAP}" {FONT} fill="{TEXT_SECONDARY}" text-anchor="middle">roadmap task</text>'
    )
    for row, (arm, values) in enumerate(costs.items()):
        color = ARM_COLORS.get(arm, OTHER_ARM_COLOR)
        points = " ".join(f"{x(index):.1f},{y(value):.1f}" for index, value in enumerate(values))
        parts.append(
            f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="{LINE_WIDTH}" stroke-linejoin="round"/>'
        )
        if values:
            end = f'x="{x(len(values) - 1) + LABEL_GAP:.1f}" y="{y(values[-1]) + CENTRE_SHIFT:.1f}"'
            parts.append(f'<text {end} {FONT} fill="{TEXT_PRIMARY}">{escape(arm)}</text>')
        legend_x = LEFT + LEGEND_ENTRY * row
        parts.append(
            f'<rect x="{legend_x}" y="{LEGEND_Y - SWATCH}" width="{SWATCH}" height="{SWATCH}" rx="{SWATCH_RADIUS}" fill="{color}"/>'
        )
        parts.append(
            f'<text x="{legend_x + LEGEND_INDENT}" y="{LEGEND_Y}" {FONT} fill="{TEXT_PRIMARY}">{escape(arm)}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"
