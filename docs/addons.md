# Write an add-on

**Experimental.** The interface on this page can still change in a later release.

An add-on is a Python package that adds tabs, routes and page slots to the dashboard, commands to
`yesmerge`, and steps to the end of each runner pass. YesMerge runs without any add-on.

An add-on runs with your full rights. It runs inside the dashboard, inside each runner pass and
inside each command line that names its command, as your own user. Install only an add-on whose code
you trust.

## The module `yesmerge.addons`

Import only from the module `yesmerge.addons`. It is the one module of YesMerge that promises
stability to an add-on, except where a docstring marks a name unstable. Every other module of
YesMerge can change in any release.

## The entry point

Name one entry point in the group `yesmerge.addons` of your package's `pyproject.toml`. The entry
point's name is your add-on's name. Its object is a function without arguments that returns an
`Addon`:

```toml
[project.entry-points."yesmerge.addons"]
hello = "yesmerge_hello:addon"
```

```python
from yesmerge.addons import Addon


def addon() -> Addon:
    return Addon(...)
```

YesMerge searches the group at the start of `yesmerge dashboard serve`, in each runner pass, in
`yesmerge doctor`, and in a command line whose first word names no command of YesMerge. No hook
searches.

## When an add-on fails to load

YesMerge goes on without an add-on that fails to load, and the add-on adds nothing. An add-on fails
to load in these cases:

- The load of the entry point or the call of its function raises.
- The function returns no `Addon`.
- A command of the add-on has the name of a command of YesMerge, or of an add-on before it in name
  order.
- The path of a route or of a tab of the add-on is taken, as the section *Routes* says.
- The `fill_parser` of a command of the add-on raises on a new parser of its own.

`yesmerge doctor` prints one line per add-on, with its version or with its load error. The dashboard
and the runner pass write the load error to the runner's error log,
`runner-errors-<year>-<month>.jsonl`. When the load, the call of the function or a `fill_parser`
raised, they write the exception's traceback to the same log too, in a line at the level `DEBUG`.

## Extension points

Each field of `Addon` is one extension point, and each field defaults to empty.

### Commands

`commands` holds one `AddonCommand` per command: its name, its help, and `fill_parser`, a function
that adds the command's arguments to its `argparse` parser. `fill_parser` sets the parser's default
`run` with `parser.set_defaults(run=...)`. `run` takes the parsed arguments and returns the exit
status.

### Routes

`routes` holds one `AddonRoute` per route: its path and its endpoint, a FastAPI endpoint function.
Each route answers GET only. The dashboard adds its own routes first, so its own routes catch a
request before an add-on's route does. So YesMerge fails an add-on whose path is taken:

- a path of a route of YesMerge, or of an add-on before it in name order;
- a path under the fixed part of a route of YesMerge, before its first parameter, such as a path
  under `/api/detail/`. The path is taken also where the parameter of YesMerge would not match it;
- a path under `/static/` or under `/addons/`.

### Tabs

`tabs` holds one `AddonTab` per tab: its label, its path, the hint of its link and its endpoint. The
tab bar lists the tabs of the add-ons in name order, before the Terms tab. The link of a tab carries
the chosen project as the query parameter `project`. The path of a tab is taken as the path of a
route is, as the section *Routes* says.

`count` is an optional function without arguments that returns a number, such as the count of unread
reports. The tab bar shows the number in red beside the label, and shows nothing for 0. Each page of
the dashboard calls the function, so read only what is quick to read. When the function raises, the
dashboard logs the error with its traceback, and shows no number.

The endpoint of a tab is a FastAPI endpoint function that answers GET only. It returns an
`AddonPage`: the title, the HTML of the header choices, such as a project list, the HTML of the page
body, the change count of the add-on's view, and `read_at`, the moment of the oldest data of the
body. The dashboard puts the page in its frame. The frame's header `#board-header` holds the limit
bars, the tabs, the header choices and the change count as `data-passes`. Its line "computed" shows
the older of `read_at` and the moment of the limit bars.

Keep the add-on's own view, so the page answers without a long wait. For the poll of an open page,
add a poll route, such as `/api/hello/passes`, that answers the change count. Call
`window.pollPageParts` of the dashboard's `poll.js` from the add-on's script with that route.

### Static files and scripts

`static_folder` is a folder that the dashboard serves at `/addons/<name>/static/`. `scripts` names
files of that folder, so an add-on with scripts needs a static folder. Each page of the dashboard
loads each script once, after its own scripts.

### Page slots

`page_slots` holds one renderer per page slot name. A renderer takes a `PageSlotContext` and returns
the HTML that the page shows in the page slot. The page slots are:

| Page slot | Place | Context |
|---|---|---|
| `tasks.rows` | the end of the Tasks list, or of the graph in the graph view | the chosen project and each row of the shown projects, before the filters of the list |
| `tasks.detail` | a row's detail pane, under what the row asks the human or its status | the row |
| `usage.below_chart` | under the chart of the Usage tab | the week offset, and the period of a day or of a drag on the chart, or no period for the whole week |
| `reviews.below_tiles` | under the five score tiles of the Reviews tab | the chosen project and the category |

When an add-on fills `tasks.rows`, each row of the Tasks list gets one empty cell
`td.addon-cell`, with the row's repository and branch in `data-repository` and `data-branch`. The
head of that column is one empty cell `th.addon-head`.

When a renderer raises, the dashboard logs the error with its traceback, and shows one line in place
of the page slot. The rest of the page still shows.

A browser runs no script of HTML that a page reads again from the server. So the dashboard sends
the event `yesmerge:parts-read` on `document` after each such read of a part that holds a page
slot. Draw your cells and panels at the page's load, at each such event, and after a resize of the
window. One read can send the event twice, so a listener must give the same result when it runs
twice.

### Pass steps

`pass_steps` holds one `PassStep` per step: its name and its function. Each runner pass runs the
steps of each add-on, in name order, after its own last steps, once per project. The function takes
a `PassContext`: the project's repository and primary checkout, the time, the dry run flag, the call
timeout, and whether the project has a `[health]` section. In a dry run, write nothing, and print
what the step would do. A failure of a step is printed and logged, and fails no other step.
