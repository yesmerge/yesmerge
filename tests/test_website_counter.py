"""Each page of `website/` counts its visits with GoatCounter, and tells its visitors what it counts."""

from pathlib import Path

import pytest

WEBSITE = Path(__file__).parents[1] / "website"
PAGES = sorted(page.relative_to(WEBSITE).as_posix() for page in WEBSITE.rglob("*.html"))
#: The browser runs only the version of the script whose hash stands here, so a changed file at gc.zgo.at runs on no page.
COUNTER = (
    '<script data-goatcounter="https://yesmerge.goatcounter.com/count" async src="https://gc.zgo.at/count.v5.js"'
    ' crossorigin="anonymous"'
    ' integrity="sha384-atnOLvQb9t+jTSipvd75X2yginT4PjVbqDdlJAmxMm+wYElFmeR6EmLP5bYeoRVQ"></script>'
)
NOTICE = (
    'This site counts its visits with <a href="https://www.goatcounter.com/help/privacy">GoatCounter</a>,'
    " without cookies: the page, the site that led here, the browser, the system, the screen width and the country or region."
)


@pytest.mark.parametrize("page", PAGES)
@pytest.mark.parametrize("part", [COUNTER, NOTICE], ids=["counter", "notice"])
def test_each_page_holds_the_counter_and_its_notice(page: str, part: str) -> None:
    text = " ".join((WEBSITE / page).read_text(encoding="utf-8").split())
    assert text.count(part) == 1
