"""Write the three output styles of the Claude Code plugin into `plugin/output-styles/`, from the
standards of this checkout. A link cannot join three standards into one file, so the plugin holds
generated files, and `tests/test_plugin.py` fails while a file differs from the standards.

Run `uv run python scripts/write_plugin_styles.py` after each change of a standard, and commit the
three files."""

import sys
from pathlib import Path

from yesmerge.cli.standards import output_styles_in, write_files

#: The folder of the plugin's output styles in this checkout.
PLUGIN_STYLES = Path(__file__).parents[1] / "plugin" / "output-styles"


def main() -> int:
    write_files(output_styles_in(PLUGIN_STYLES))
    return 0


if __name__ == "__main__":
    sys.exit(main())
