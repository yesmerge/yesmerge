// The Tasks tab's own JavaScript, plain and with no framework. It polls `/api/passes` and reads the page
// body again without a reload when the count differs from the shown board's, opens the one detail pane
// in a row under a row of the list or beside the graph on a card of the graph, applies the filters, the
// chips, the Group by switch and the View switch in place, collapses or expands every section and band
// at once, draws the arrows of the graph, and drives the row actions, the status button and the bulk
// bar. `pollKeptView` of poll.js shows the banner over a stale board while a newer one builds. After each
// read of the list and of the detail pane, the page sends the event `yesmerge:parts-read` of poll.js.

(() => {
  "use strict";

  const pageHeader = document.getElementById("page-header");
  const pageList = document.getElementById("page-list");
  const detailPane = document.getElementById("detail-pane");
  const paneResizer = document.getElementById("pane-resizer");
  const contextMenu = document.getElementById("context-menu");
  const logPanel = document.getElementById("log-panel");
  const logPanelContent = document.getElementById("log-panel-content");
  const toast = document.getElementById("toast");
  const bulkBar = document.getElementById("bulk-bar");
  const approveDialog = document.getElementById("approve-dialog");
  const filtersForm = document.getElementById("filters-form");

  // The pane shows the last stretch of the worker's transcript; the "…" menu's own log
  // overlay still shows the full tail the endpoint returns.
  const TAIL_IN_PANE = 40;
  const TOAST_SECONDS = 8;
  // The server's title without its count of rows that need the human, such as "[test copy] YesMerge board"
  // on a dashboard that reads another database than the live one.
  const BASE_TITLE = document.title.replace(/^\(\d+\) /, "");
  // The search box applies this long after the last key, so the page does not read the list at each key.
  const SEARCH_DELAY_MS = 300;
  // The address pattern of `_BARE_ADDRESS` in `yesmerge/dashboard/brief.py`.
  const URL_PATTERN = /https?:\/\/[^\s<>"'`)\]]*[^\s<>"'`)\].,;:!?]/g;
  const PANE_WIDTH_KEY = "dev-dashboard-pane-width";
  const SELECTION_KEY = "dev-dashboard-task-selection";
  // The storage key of the human's collapse and expand choices, by the choice's stored name.
  const GROUP_CHOICES_KEY = "dev-dashboard-group-choices";
  const PANE_MIN_WIDTH = 280;
  const PANE_MAX_FRACTION = 0.7;
  // The value of each switch of the filter bar that leaves the address, since the page shows it by default.
  const SWITCH_DEFAULTS = { group_by: "plan", view: "list", done: "" };
  const SVG_NS = "http://www.w3.org/2000/svg";
  // The share of the window's height below which a row's bottom counts as low, so that the row moves to
  // the top of the window when its detail opens under it.
  const LOW_ROW_SHARE = 0.5;
  // The least horizontal reach of an arrow's curve, so an arrow between two close cards still bends.
  const ARROW_MIN_BEND = 24;
  // How far above an arrow's middle its words stand, in pixels.
  const ARROW_LABEL_RISE = 6;
  // How long the row or the heading that a click on a "depends on" number reached stays marked.
  const REACHED_MS = 2500;
  // The actions of a row, by their name in a row's `data-actions`: the words of the row menu's item, the
  // endpoint, and what the toast says once done, from the issues and the server's answer. Approve… and
  // Hold show the server's answer, which names each issue whose label or comment failed.
  const BULK_ACTIONS = {
    approve: { label: "Approve…", url: "/api/approve", done: (list, answer) => answer.status },
    start: { label: "Start now", url: "/api/backlog/start", done: (list) => `Starting a worker for ${list}. The status column shows the outcome.` },
    step: { label: "Mark my step done", url: "/api/backlog/done", done: (list) => `Closed ${list} as done.` },
    hold: { label: "Hold", url: "/api/backlog/hold", done: (list, answer) => answer.status },
    drop: { label: "Drop…", url: "/api/backlog/drop", done: (list) => `Dropped ${list}. The issues are closed on GitHub.` },
  };
  let workerLogOpen = false;

  // The row the detail pane is open on: {repository, branch}. Null when the pane is closed.
  let selected = null;

  // The server HTML of each pane part the page last applied, by its `data-part` name. Kept as
  // the server sent it: the page's own script changes the live parts, the worker log's text and
  // a <details> element's open state, so the live HTML never matches a new response.
  let appliedParts = new Map();

  // The checked rows, as `repository|branch` keys, which the browser's storage keeps across a reload.
  const checkedRows = new Set(readStoredList(SELECTION_KEY));

  function currentQuery() {
    return window.location.search;
  }

  function updateTabTitle() {
    const count = Number(document.getElementById("board-header")?.dataset.needsYou ?? "0");
    document.title = count > 0 ? `(${count}) ${BASE_TITLE}` : BASE_TITLE;
  }

  // The server writes every group's <details>, a section of the list or a band of the graph, and every
  // nested plan of the tree with its default state, at each reading of the list and at each load of
  // the page. The browser's storage keeps the human's own collapse or expand choices, and the shown
  // merged tasks of a plan's section, so that the choices survive both. Only a choice that differs
  // from the server's default, `data-open-default` or `data-merged-default`, is kept, so a group whose
  // default comes to match the choice takes its later defaults again.

  // Each choice that the list or the graph shows: its stored name, the shown value, the default that
  // the server wrote, and the function that shows a value. A band of the graph and a section of the
  // list can share a group key with different defaults, so the band's choice has a name of its own.
  // Only a section of the list can show its merged tasks.
  function choicePoints() {
    const points = [];
    pageList.querySelectorAll("details[data-group]").forEach((group) => {
      const key = group.dataset.group;
      const isBand = group.classList.contains("graph-band");
      points.push({
        name: `${isBand ? "band" : "open"}|${key}`,
        shown: () => group.open,
        written: group.dataset.openDefault === "true",
        show: (value) => { group.open = value; },
      });
      if (isBand) return;
      points.push({
        name: `merged|${key}`,
        shown: () => mergedShown(group),
        written: group.dataset.mergedDefault === "true",
        show: (value) => group.toggleAttribute("data-merged-shown", value),
      });
    });
    pageList.querySelectorAll("tr[data-tree-node]").forEach((row) => {
      points.push({
        name: `node|${row.dataset.treeNode}`,
        shown: () => treeNodeOpen(row),
        written: row.dataset.openDefault === "true",
        show: (value) => setTreeNodeOpen(row, value),
      });
    });
    return points;
  }

  // The choices that the page last wrote, which a browser that refuses storage reads in place of the
  // storage, until the page reloads.
  let choicesInMemory = {};

  function readStoredChoices() {
    try {
      const parsed = JSON.parse(window.localStorage.getItem(GROUP_CHOICES_KEY) ?? "{}");
      return parsed !== null && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
    } catch {
      return { ...choicesInMemory };
    }
  }

  function writeStoredChoices(choices) {
    choicesInMemory = choices;
    try {
      window.localStorage.setItem(GROUP_CHOICES_KEY, JSON.stringify(choices));
    } catch {
      // The page reads `choicesInMemory` instead.
    }
  }

  // Store each shown choice that differs from its default, and drop the stored choice of each other
  // shown group. A stored choice of a group that the page does not show, such as a group under a
  // filter, stays.
  function saveChoices() {
    const choices = readStoredChoices();
    for (const point of choicePoints()) {
      if (point.shown() !== point.written) choices[point.name] = point.shown();
      else delete choices[point.name];
    }
    writeStoredChoices(choices);
  }

  // Show each stored choice. A stored choice that now equals the server's default gets dropped.
  function restoreChoices() {
    const choices = readStoredChoices();
    let dropped = false;
    for (const point of choicePoints()) {
      if (!(point.name in choices)) continue;
      if (choices[point.name] === point.written) {
        delete choices[point.name];
        dropped = true;
      } else {
        point.show(choices[point.name]);
      }
    }
    if (dropped) writeStoredChoices(choices);
  }

  // A click on a section's <summary> opens or closes its <details>. The list element stays across a
  // new reading of the list, so this listener is bound once. A toggle event does not bubble.
  function bindGroupToggles() {
    pageList.addEventListener(
      "toggle",
      (event) => {
        if (event.target.matches?.("details[data-group]")) saveChoices();
      },
      true,
    );
  }

  function mergedShown(group) {
    return group.hasAttribute("data-merged-shown");
  }

  // The Show merged button sits in the section's <summary>, so its click must not also open or close
  // the section. Showing the merged tasks opens a collapsed section.
  function bindMergedToggles() {
    pageList.querySelectorAll(".merged-toggle").forEach((button) => {
      button.addEventListener("click", (event) => {
        event.preventDefault();
        const group = button.closest("details[data-group]");
        if (group.toggleAttribute("data-merged-shown")) group.open = true;
        saveChoices();
      });
    });
  }

  // In Group by Plan, a row that heads a nested plan carries `data-tree-node`, and each row below it
  // names it in `data-tree-ancestors`. Collapsing the row hides every row below it, at every level.
  function treeNodeOpen(row) {
    return !row.hasAttribute("data-collapsed");
  }

  function setTreeNodeOpen(row, open) {
    row.toggleAttribute("data-collapsed", !open);
    row.querySelector(".tree-toggle")?.setAttribute("aria-expanded", String(open));
  }

  function applyTree() {
    const collapsed = new Set(
      Array.from(pageList.querySelectorAll("tr[data-tree-node][data-collapsed]"), (row) => row.dataset.treeNode),
    );
    pageList.querySelectorAll("tr[data-tree-ancestors]").forEach((row) => {
      const hidden = row.dataset.treeAncestors.split(" ").some((node) => collapsed.has(node));
      row.classList.toggle("tree-hidden", hidden);
    });
    const detailRow = pageList.querySelector("tr.detail-row");
    detailRow?.classList.toggle("tree-hidden", detailRow.previousElementSibling.classList.contains("tree-hidden"));
  }

  // The caret toggles its row's nested plan without opening the row's detail pane. On a focused row,
  // the right arrow expands the nested plan and the left arrow collapses it.
  function bindTreeToggles() {
    pageList.querySelectorAll("tr[data-tree-node]").forEach((row) => {
      row.querySelector(".tree-toggle").addEventListener("click", (event) => {
        event.stopPropagation();
        setTreeNodeOpen(row, !treeNodeOpen(row));
        applyTree();
        saveChoices();
      });
      row.addEventListener("keydown", (event) => {
        if (event.target !== row || (event.key !== "ArrowRight" && event.key !== "ArrowLeft")) return;
        event.preventDefault();
        setTreeNodeOpen(row, event.key === "ArrowRight");
        applyTree();
        saveChoices();
      });
    });
    applyTree();
  }

  // Collapse all and Expand all close or open every section of the list, every nested plan of its tree
  // and every band of the graph. The buttons sit in the filter bar, which a new reading leaves alone, so
  // they are bound once.
  function bindOpenAll() {
    filtersForm.querySelectorAll("[data-open-all]").forEach((button) => {
      button.addEventListener("click", () => {
        const open = button.dataset.openAll === "true";
        pageList.querySelectorAll("details[data-group]").forEach((group) => { group.open = open; });
        pageList.querySelectorAll("tr[data-tree-node]").forEach((row) => setTreeNodeOpen(row, open));
        applyTree();
        saveChoices();
      });
    });
  }

  // Two polls can each start their own fetch before the first one resolves. Every
  // refetch claims the next generation and only the latest one applies its response.
  let latestRefetchGeneration = 0;

  async function refetchPageBody() {
    const generation = ++latestRefetchGeneration;
    const text = await fetch("/board/fragment" + currentQuery())
      .then((response) => (response.ok ? response.text() : null))
      .catch(() => null);
    if (generation !== latestRefetchGeneration) return;
    if (text === null) {
      dropRowAfterRefetch();
      return;
    }
    // The fragment holds the header and the list in one response, and each goes to its own
    // slot around the filters form and the bulk bar, which the refetch leaves alone.
    const fragment = document.createElement("template");
    fragment.innerHTML = text;
    // A new header would close the project list or the cap's input that the human has open. The old header keeps its
    // count of the board's changes, so the next poll reads the page again once neither is in use.
    if (!window.headerInUse()) {
      pageHeader.replaceChildren(...fragment.content.getElementById("fragment-header").childNodes);
    }
    const scrollsBefore = scrolledParts();
    // Store the choices only now, so a click whose toggle event has not fired yet is kept.
    saveChoices();
    pageList.replaceChildren(...fragment.content.getElementById("fragment-list").childNodes);
    restoreChoices();
    bindBodyEvents();
    updateTabTitle();
    markSelectedRow();
    placePane();
    restoreScrolls(scrollsBefore);
    goToRowAfterRefetch();
    window.sendPartsRead();
    if (selected) await openSelected();
  }

  // Each element of the pane that the human scrolled, with its place. A pane that moves to the row
  // under its new row forgets where each of its elements was scrolled to.
  function scrolledParts() {
    return Array.from(detailPane.querySelectorAll("*"))
      .filter((element) => element.scrollTop || element.scrollLeft)
      .map((element) => ({ element, top: element.scrollTop, left: element.scrollLeft }));
  }

  function restoreScrolls(scrolls) {
    for (const { element, top, left } of scrolls) {
      element.scrollTop = top;
      element.scrollLeft = left;
    }
  }

  // The row of the list that shows the branch of `target`. Null in the graph, or when a filter hides
  // the row.
  function rowOf(target) {
    return Array.from(pageList.querySelectorAll("tr.task-row")).find((row) => sameTarget(target, targetFromRow(row))) ?? null;
  }

  function selectedRow() {
    return rowOf(selected);
  }

  // Scroll to the row that a "depends on" number names, mark it for a moment and focus it, so that Enter
  // opens its detail. The sections and the nested plans that hide the row open first. A row that a filter
  // hides gets a toast that offers to clear the filters.
  function goToRow(target, label) {
    const row = rowOf(target);
    if (!row) {
      showToast(`The filters hide ${label}.`, { label: "Clear the filters", run: () => clearFiltersAndGoTo(target, label) });
      return;
    }
    const group = row.closest("details[data-group]");
    group.open = true;
    if (row.classList.contains("merged-row")) group.setAttribute("data-merged-shown", "");
    const ancestors = (row.dataset.treeAncestors ?? "").split(" ");
    pageList.querySelectorAll("tr[data-tree-node]").forEach((node) => {
      if (ancestors.includes(node.dataset.treeNode)) setTreeNodeOpen(node, true);
    });
    applyTree();
    saveChoices();
    row.focus({ preventScroll: true });
    row.scrollIntoView({ block: "center", behavior: "smooth" });
    markReached(row);
  }

  function markReached(element) {
    element.classList.add("reached");
    window.setTimeout(() => element.classList.remove("reached"), REACHED_MS);
  }

  // A "depends on" number that no row shows can be the parent issue of a plan, whose section the click
  // scrolls to. Without such a section, or with a key such as Command that opens a new tab, the click
  // follows the link to GitHub.
  function goToPlan(event, repository) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const heading = Array.from(pageList.querySelectorAll("summary.plan-heading"))
      .find((one) => one.dataset.repository === repository && `#${one.dataset.number}` === event.currentTarget.textContent);
    if (!heading) return;
    event.preventDefault();
    heading.parentElement.scrollIntoView({ block: "start", behavior: "smooth" });
    markReached(heading);
  }

  // The row to go to once the list without the filters shows, as {target, label}. A newer reading can
  // replace the reading that the click started, so `refetchPageBody` goes to the row after the reading
  // that it applies.
  let rowAfterRefetch = null;

  function clearFiltersAndGoTo(target, label) {
    toast.hidden = true;
    filtersForm.querySelectorAll("select, input[type=search]").forEach((field) => { field.value = ""; });
    rowAfterRefetch = { target, label };
    showAddress(document.getElementById("task-list").dataset.clearUrl);
  }

  // A failed reading ends the wait, so that a later reading does not scroll the page unasked.
  function dropRowAfterRefetch() {
    if (!rowAfterRefetch) return;
    const { target, label } = rowAfterRefetch;
    rowAfterRefetch = null;
    showToast("The list did not load.", { label: "Try again", run: () => clearFiltersAndGoTo(target, label) });
  }

  function goToRowAfterRefetch() {
    if (!rowAfterRefetch) return;
    const { target, label } = rowAfterRefetch;
    rowAfterRefetch = null;
    if (rowOf(target)) goToRow(target, label);
    else showToast(`The board no longer lists ${label}.`);
  }

  // The pane opens in a row under the selected row of the list, across the whole table. Without such
  // a row, such as on a card of the graph, the pane stands beside the list, after the bar that resizes
  // it. A new reading of the list drops the row under the selected row, so each reading places the
  // pane again.
  function placePane() {
    const row = selected ? selectedRow() : null;
    const placed = pageList.querySelector("tr.detail-row");
    if (row && placed && placed.previousElementSibling === row) return;
    placed?.remove();
    if (!row) {
      if (detailPane.previousElementSibling !== paneResizer) paneResizer.after(detailPane);
      return;
    }
    const detailRow = document.createElement("tr");
    detailRow.className = "detail-row";
    for (const name of ["merged-row", "tree-hidden"]) detailRow.classList.toggle(name, row.classList.contains(name));
    const cell = detailRow.insertCell();
    cell.colSpan = row.cells.length;
    cell.append(detailPane);
    row.after(detailRow);
  }

  // The count of the board's changes that the page body shows, which the server writes in the header.
  function shownPasses() {
    return Number(document.getElementById("board-header")?.dataset.passes);
  }

  // One poll of `/api/passes`, which `pollKeptView` of poll.js repeats. Resolves the server's answer, or
  // null when the poll failed.
  async function pollPasses() {
    try {
      const poll = await (await fetch("/api/passes")).json();
      // A Start now that still runs reads the page again at every poll, since the end of a launch
      // does not move the count of the board's computations.
      // While a build runs, the page polls four times a second, and a refetch at each of those polls
      // would only show the same Start now status again.
      const startInFlight = document.querySelector("[data-start-in-flight]") && !poll.updating;
      if (poll.passes !== shownPasses() || startInFlight) refetchPageBody();
      return poll;
    } catch {
      // The server is restarting or gone. The next poll tries again.
      return null;
    }
  }

  // A branch as a path of the address, each of its parts encoded.
  function pathOf(name) {
    return name.split("/").map(encodeURIComponent).join("/");
  }

  function detailUrl(target) {
    return `/api/detail/${pathOf(target.branch)}?repository=${encodeURIComponent(target.repository)}`;
  }

  function workerLogUrl(repository, branch) {
    return `/api/worker-log/${pathOf(branch)}?repository=${encodeURIComponent(repository)}`;
  }

  // A poll's refetch and a row click can each open the pane before the other's response arrives.
  // Only the latest request applies its response, so `appliedParts` never records an older pane.
  let latestDetailGeneration = 0;

  async function openSelected() {
    const target = selected;
    const generation = ++latestDetailGeneration;
    const response = await fetch(detailUrl(target));
    if (generation !== latestDetailGeneration || target !== selected) return;
    if (!response.ok) {
      closeDetail();
      return;
    }
    const html = await response.text();
    if (generation !== latestDetailGeneration || target !== selected) return;
    applyDetailParts(html);
    detailPane.hidden = false;
    // After the pane is visible, since a hidden pane has no width.
    window.sendPartsRead();
  }

  // A pass that changed nothing in the pane leaves every part in place, so the human keeps the
  // brief's scroll position and any selected text. A part leaves the document only when its own
  // HTML changed, since a browser forgets the scroll position of an element it detaches.
  function applyDetailParts(html) {
    const incoming = document.createElement("template");
    incoming.innerHTML = html;
    const current = new Map(partsOf(detailPane).map((part) => [part.dataset.part, part]));
    const applied = new Map();
    let previous = null;
    for (const fresh of partsOf(incoming.content)) {
      const name = fresh.dataset.part;
      const kept = current.get(name);
      current.delete(name);
      applied.set(name, fresh.outerHTML);
      if (kept && appliedParts.get(name) === fresh.outerHTML) {
        previous = kept;
        continue;
      }
      const briefScrollTop = sameRowBriefScrollTop(name, kept);
      insertPart(fresh, kept, previous);
      restoreBriefScroll(fresh, briefScrollTop);
      bindDetailEvents(fresh);
      previous = fresh;
    }
    current.forEach((stale) => stale.remove());
    appliedParts = applied;
  }

  // Read through `children`: a `:scope` selector matches nothing inside a template's fragment.
  function partsOf(parent) {
    return Array.from(parent.children).filter((child) => child.dataset.part);
  }

  // A changed brief of the same row keeps its scroll position. A new row's brief opens at the top.
  // Read before the old part leaves the document, which resets its scroll position.
  function sameRowBriefScrollTop(name, kept) {
    return appliedParts.has(name) ? kept?.querySelector(".brief-text")?.scrollTop : undefined;
  }

  function restoreBriefScroll(part, scrollTop) {
    const briefText = part.querySelector(".brief-text");
    if (briefText && scrollTop !== undefined) briefText.scrollTop = scrollTop;
  }

  function insertPart(fresh, replaced, previous) {
    if (replaced) replaced.replaceWith(fresh);
    else if (previous) previous.after(fresh);
    else detailPane.prepend(fresh);
  }

  async function select(target) {
    const newRow = !sameTarget(selected, target);
    // A click on the row whose detail is open under it closes the detail, as a click on an opened row
    // of the Usage tab does.
    if (!newRow && !detailPane.hidden && selectedRow()) {
      closeDetail();
      return;
    }
    // The worker's last lines start collapsed on a newly selected row. A row selected again or
    // read again keeps the human's own open or closed choice. The pane of the row before leaves at
    // once, so it never shows under the new row.
    if (newRow) {
      workerLogOpen = false;
      detailPane.replaceChildren();
    }
    selected = target;
    // Every part of a newly selected row counts as changed, and its brief opens at the top.
    appliedParts = new Map();
    markSelectedRow();
    placePane();
    await openSelected();
    revealDetail();
  }

  // A detail under a row in the lower part of the window opens mostly off screen, so its row moves to
  // the top of the window. A pane stacked under the list on a narrow window opens off screen too, and
  // "nearest" does nothing when the pane is already beside the list and in view.
  function revealDetail() {
    const row = selectedRow();
    if (!row) detailPane.scrollIntoView({ block: "nearest", behavior: "smooth" });
    else if (row.getBoundingClientRect().bottom > window.innerHeight * LOW_ROW_SHARE) row.scrollIntoView({ block: "start", behavior: "smooth" });
  }

  function closeDetail() {
    selected = null;
    detailPane.hidden = true;
    detailPane.innerHTML = "";
    appliedParts = new Map();
    markSelectedRow();
    placePane();
  }

  function sameTarget(a, b) {
    return Boolean(a && b && a.repository === b.repository && a.branch === b.branch);
  }

  function targetFromRow(row) {
    return { repository: row.dataset.repository, branch: row.dataset.branch };
  }

  function markSelectedRow() {
    document.querySelectorAll("tr.task-row, .graph-card[data-branch]").forEach((row) => {
      row.classList.toggle("selected", sameTarget(selected, targetFromRow(row)));
    });
  }

  function hideContextMenu() {
    contextMenu.hidden = true;
    contextMenu.innerHTML = "";
  }

  // The actions of a row's menu, each only where it applies to the row.
  function actionsFor(dataset) {
    const actions = [];
    if (dataset.sessionBranch) {
      actions.push({ label: dataset.openSession, run: () => openSession(dataset.repository, dataset.sessionBranch) });
    }
    if (dataset.yourStep) actions.push({ label: "Run in a Claude session", run: () => startStepSession(dataset) });
    if (dataset.prUrl) actions.push({ label: "Open PR on GitHub", run: () => openTab(dataset.prUrl) });
    else if (dataset.planUrl) actions.push({ label: "Open the plan on GitHub", run: () => openTab(dataset.planUrl) });
    if (dataset.issueUrl) actions.push({ label: `Open issue #${dataset.number} on GitHub`, run: () => openTab(dataset.issueUrl) });
    if (dataset.worktreePath) {
      actions.push({ label: "Reveal worktree in Finder", run: () => revealPath(dataset.worktreePath) });
      actions.push({
        label: `Open worktree in ${contextMenu.dataset.editorName}`,
        run: () => postJson("/api/open-in-editor", { path: dataset.worktreePath }),
      });
    }
    if (dataset.worker) actions.push({ label: "Show worker log", run: () => showLog(dataset.repository, dataset.worker) });
    const rowActions = (dataset.actions ?? "").split(" ").filter(Boolean);
    for (const name of rowActions) {
      actions.push({ label: BULK_ACTIONS[name].label, run: () => runRowAction(name, dataset.repository, Number(dataset.number)) });
    }
    return actions;
  }

  function showContextMenu(x, y, dataset) {
    const actions = actionsFor(dataset);
    if (actions.length === 0) return;
    contextMenu.innerHTML = "";
    for (const action of actions) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = action.label;
      button.addEventListener("click", () => {
        hideContextMenu();
        action.run();
      });
      contextMenu.appendChild(button);
    }
    // Shown first, then measured and pulled back inside the window: the "…" button sits in the
    // last column, so a menu placed at its own coordinates would run off the right edge.
    contextMenu.style.left = "0px";
    contextMenu.style.top = "0px";
    contextMenu.hidden = false;
    const margin = 8;
    const { width, height } = contextMenu.getBoundingClientRect();
    contextMenu.style.left = `${Math.max(margin, Math.min(x, window.innerWidth - width - margin))}px`;
    contextMenu.style.top = `${Math.max(margin, Math.min(y, window.innerHeight - height - margin))}px`;
  }

  function openTab(url) {
    window.open(url, "_blank", "noopener");
  }

  // `action`, when given, adds a button to the toast: its words and what a click runs.
  function showToast(message, action = null) {
    toast.innerHTML = "";
    const text = document.createElement("span");
    setLinkedText(text, message);
    toast.appendChild(text);
    if (action) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = action.label;
      button.addEventListener("click", action.run);
      toast.appendChild(button);
    }
    toast.hidden = false;
    window.clearTimeout(showToast.timer);
    showToast.timer = window.setTimeout(() => { toast.hidden = true; }, TOAST_SECONDS * 1000);
  }

  function post(url, payload) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  }

  function showFailure(body) {
    showToast(typeof body.detail === "string" ? body.detail : "the change did not save, try again");
  }

  // The server's answer, or null after a failure, which the toast names.
  async function postJson(url, payload) {
    const response = await post(url, payload);
    const answer = await response.json().catch(() => ({}));
    if (!response.ok) {
      showFailure(answer);
      return null;
    }
    return answer;
  }

  // The desktop app cannot resume a session while the session's background worker lives. So the
  // server stops a live worker first, and answers the address only once the worker has exited. The
  // server answers 409 for a worker in the middle of a turn, with a question. The stop runs only
  // after the human confirms that question. While another interactive session works in the branch's
  // worktree, the server answers 423, and the toast names that session.
  async function openSession(repository, branch, interrupt = false) {
    showToast("Opening the session…");
    // The toast stays until the answer arrives, however long the stop takes.
    window.clearTimeout(showToast.timer);
    const response = await post("/api/session/open", { repository, branch, interrupt });
    const body = await response.json().catch(() => ({}));
    if (response.status === 409 && !interrupt) {
      toast.hidden = true;
      if (window.confirm(body.detail)) await openSession(repository, branch, true);
      return;
    }
    if (!response.ok) {
      showFailure(body);
      return;
    }
    toast.hidden = true;
    window.location.assign(body.url);
  }

  // A status that waits for the human, on a row or on an ask of the detail pane, opens the row's session.
  // A step that only the human can do starts a new session on its issue. Every other row without a
  // session opens its PR or its issue on GitHub.
  function openStatus(element) {
    const { repository, sessionBranch, yourStep, statusUrl } = element.dataset;
    if (sessionBranch) openSession(repository, sessionBranch);
    else if (yourStep) startStepSession(element.dataset);
    else if (statusUrl) openTab(statusUrl);
  }

  // The server runs the first turn of a new session and then opens the session in the Claude app. When
  // the turn fails or takes too long, the app opens a session with the prompt in its message box. The
  // app then leaves the confirmation of the folder and the send of the prompt to the human, so the toast
  // names both. A click while a session of the step starts does nothing, so it starts no second session.
  const startingSteps = new Set();

  async function startStepSession({ repository, number }) {
    const step = `${repository}#${number}`;
    if (startingSteps.has(step)) return;
    startingSteps.add(step);
    showToast(`Claude reads #${number}. The session opens in the Claude app in about 10 seconds…`);
    // The toast stays until the answer arrives.
    window.clearTimeout(showToast.timer);
    try {
      const answer = await postJson("/api/session/step", { repository, number: Number(number) });
      if (!answer) return;
      const next = answer.status === "started" ? "Answer Claude there." : "Confirm the folder there, then press Enter to start.";
      showToast(`A Claude session for #${number} is open in the Claude app. ${next}`);
    } catch {
      showToast(`The dashboard gave no answer for #${number}. Click Your step again.`);
    } finally {
      startingSteps.delete(step);
    }
  }

  async function revealPath(path) {
    await postJson("/api/reveal", { path });
  }

  async function showLog(repository, branch) {
    const payload = await (await fetch(workerLogUrl(repository, branch))).json();
    logPanelContent.textContent = payload.error ? payload.error : payload.lines.join("\n");
    logPanel.hidden = false;
  }

  // Text with every http or https address turned into a link that opens in a new tab.
  function setLinkedText(element, text) {
    element.replaceChildren();
    let last = 0;
    for (const match of text.matchAll(URL_PATTERN)) {
      element.append(text.slice(last, match.index));
      const link = document.createElement("a");
      link.href = match[0];
      link.textContent = match[0];
      link.target = "_blank";
      link.rel = "noopener";
      element.append(link);
      last = match.index + match[0].length;
    }
    element.append(text.slice(last));
  }

  async function fillWorkerTail(element) {
    const { repository, branch } = element.dataset;
    try {
      const payload = await (await fetch(workerLogUrl(repository, branch))).json();
      setLinkedText(element, payload.error ? payload.error : payload.lines.slice(-TAIL_IN_PANE).join("\n"));
      element.scrollTop = element.scrollHeight;
    } catch {
      element.textContent = "could not read the transcript";
    }
  }

  // The worker's log is read only when the human opens it, and stays open across the
  // refetches that rebuild its part. `boundTo` fences a stale block's toggle: a <details> fires its
  // toggle event after the change, so a toggle just before the human selects another row must
  // not leak into the row that loads next.
  function bindWorkerLog(part) {
    const block = part.matches(".worker-block") ? part : part.querySelector(".worker-block");
    if (!block) return;
    const tail = block.querySelector(".worker-tail");
    const boundTo = selected;
    block.open = workerLogOpen;
    if (workerLogOpen) fillWorkerTail(tail);
    block.addEventListener("toggle", () => {
      if (!sameTarget(selected, boundTo)) return;
      workerLogOpen = block.open;
      if (block.open) fillWorkerTail(tail);
    });
  }

  function onClick(root, selector, handler) {
    root.querySelectorAll(selector).forEach((element) => {
      element.addEventListener("click", (event) => {
        event.stopPropagation();
        handler(element);
      });
    });
  }

  // Binds the controls inside one pane part. The part element itself is never a control.
  function bindDetailEvents(part) {
    onClick(part, ".detail-close", () => closeDetail());
    onClick(part, ".reveal-path-button", (button) => revealPath(button.dataset.path));
    onClick(part, ".open-session-button", (button) => openSession(button.dataset.repository, button.dataset.branch));
    onClick(part, ".step-session-button", (button) => startStepSession(button.dataset));
    onClick(part, ".status-button", (button) => openStatus(button));
    onClick(part, ".row-action", (button) => {
      const { action, repository, number } = button.dataset;
      runRowAction(action, repository, Number(number), part.querySelector(".drop-reason"));
    });
    bindWorkerLog(part);
  }

  // The pane's width follows a drag of the bar on its left edge, and the page remembers it.
  function bindPaneResizer() {
    const resizer = document.getElementById("pane-resizer");
    const saved = Number(readStoredWidth());
    if (saved) setPaneWidth(saved);
    resizer.addEventListener("pointerdown", (event) => {
      event.preventDefault();
      resizer.setPointerCapture(event.pointerId);
      document.body.classList.add("resizing");
    });
    resizer.addEventListener("pointermove", (event) => {
      if (!resizer.hasPointerCapture(event.pointerId)) return;
      setPaneWidth(detailPane.getBoundingClientRect().right - event.clientX);
    });
    resizer.addEventListener("pointerup", (event) => {
      resizer.releasePointerCapture(event.pointerId);
      document.body.classList.remove("resizing");
      try {
        window.localStorage.setItem(PANE_WIDTH_KEY, String(Math.round(detailPane.getBoundingClientRect().width)));
      } catch {
        // A browser that refuses storage keeps the width for this page only.
      }
    });
  }

  function setPaneWidth(width) {
    const widest = Math.max(PANE_MIN_WIDTH, window.innerWidth * PANE_MAX_FRACTION);
    const clamped = Math.min(widest, Math.max(PANE_MIN_WIDTH, width));
    document.documentElement.style.setProperty("--pane-width", `${Math.round(clamped)}px`);
  }

  function readStoredWidth() {
    try {
      return window.localStorage.getItem(PANE_WIDTH_KEY);
    } catch {
      return null;
    }
  }

  // The page's address with one filter changed. A filter at its default leaves the address.
  function addressWith(name, value) {
    const params = new URLSearchParams(window.location.search);
    if (value && SWITCH_DEFAULTS[name] !== value) params.set(name, value);
    else params.delete(name);
    const query = params.toString();
    return query ? `/board?${query}` : "/board";
  }

  // The page shows a new address in place: it keeps the detail pane, the selection and the scroll.
  function showAddress(address) {
    window.history.replaceState(null, "", address);
    refetchPageBody();
  }

  // The Plan and Tier lists apply as soon as they change, and the search box a moment after the last key.
  function bindFilters() {
    const apply = (field) => showAddress(addressWith(field.name, field.value.trim()));
    filtersForm.querySelectorAll("select").forEach((list) => list.addEventListener("change", () => apply(list)));
    const search = filtersForm.querySelector("input[type=search]");
    let timer = null;
    search.addEventListener("input", () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => apply(search), SEARCH_DELAY_MS);
    });
    filtersForm.addEventListener("submit", (event) => {
      event.preventDefault();
      window.clearTimeout(timer);
      apply(search);
    });
    bindParameterLinks(filtersForm);
  }

  // A chip, the Group by switch, the View switch and the switch of merged and closed tasks each set one
  // filter of the address. The switches sit outside the parts a new reading replaces, so each marks its
  // own pressed choice, and the View switch tells the filter bar which view shows.
  function bindParameterLinks(root) {
    // A header that a new reading kept, while its project list had the focus, is bound already.
    root.querySelectorAll("a[data-param]:not([data-bound])").forEach((link) => {
      link.dataset.bound = "1";
      link.addEventListener("click", (event) => {
        event.preventDefault();
        const { param, value } = link.dataset;
        if (param in SWITCH_DEFAULTS) {
          link.parentElement.querySelectorAll("a[data-param]").forEach((other) => {
            other.setAttribute("aria-pressed", String(other === link));
          });
        }
        if (param === "view") filtersForm.dataset.view = value;
        showAddress(addressWith(param, value));
      });
    });
  }

  function bindRow(row, onSelect) {
    row.addEventListener("click", (event) => {
      if (event.target.closest("button, a, input")) return;
      onSelect();
    });
    row.addEventListener("keydown", (event) => {
      if (event.target !== row) return;
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        onSelect();
      }
    });
    bindMenu(row);
  }

  // The right-click menu and the "…" button of an element that carries a row's data. A plan's heading
  // is the section's <summary>, so a click on its "…" button must not also open or close the section.
  function bindMenu(element) {
    element.addEventListener("contextmenu", (event) => {
      event.preventDefault();
      showContextMenu(event.clientX, event.clientY, element.dataset);
    });
    const menuButton = element.querySelector(".row-menu-button");
    menuButton?.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      const rect = menuButton.getBoundingClientRect();
      showContextMenu(rect.left, rect.bottom, element.dataset);
    });
  }

  function readStoredList(key) {
    try {
      const parsed = JSON.parse(window.localStorage.getItem(key) ?? "[]");
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }

  function saveSelection() {
    try {
      window.localStorage.setItem(SELECTION_KEY, JSON.stringify([...checkedRows]));
    } catch {
      // A browser that refuses storage keeps the selection until the page reloads.
    }
  }

  // The elements that a checkbox selects: the rows, and the headings of the plans of parent issues.
  const SELECTABLE = "tr.task-row, summary.plan-heading";

  // A row by its branch, and a plan's heading, which has no branch, by its parent issue.
  function rowKey(row) {
    return `${row.dataset.repository}|${row.dataset.branch ?? `#${row.dataset.number}`}`;
  }

  function checkedRowElements() {
    return Array.from(pageList.querySelectorAll(SELECTABLE)).filter((row) => checkedRows.has(rowKey(row)));
  }

  // The bulk bar counts the checked rows that each action applies to. A row that takes no bulk
  // action, such as a PR without a backlog issue, counts only in the note.
  function updateBulkBar() {
    const rows = checkedRowElements();
    bulkBar.hidden = rows.length === 0;
    bulkBar.querySelector(".bulk-count").textContent = `${rows.length} selected`;
    for (const name of Object.keys(BULK_ACTIONS)) {
      const count = rowsTaking(rows, name).length;
      const button = bulkBar.querySelector(`[data-bulk="${name}"]`);
      button.querySelector("span").textContent = String(count);
      button.disabled = count === 0;
    }
    const idle = rows.filter((row) => !row.dataset.actions).length;
    bulkBar.querySelector(".bulk-note").textContent = idle
      ? `${idle} selected row${idle === 1 ? "" : "s"} take${idle === 1 ? "s" : ""} no bulk action, such as a PR without a backlog issue`
      : "";
  }

  function rowsTaking(rows, name) {
    return rows.filter((row) => (row.dataset.actions ?? "").split(" ").includes(name));
  }

  // Each repository's issues go in one request. A done action unchecks its rows. A failed one keeps
  // them checked for a retry.
  async function runBulk(name) {
    const rows = rowsTaking(checkedRowElements(), name);
    const extra = {};
    if (name === "approve") {
      extra.items = await chosenItems([...new Set(rows.map((row) => `${row.dataset.repository}#${row.dataset.number}`))].join(", "));
      if (!extra.items) return;
    }
    if (name === "drop") {
      const reason = bulkBar.querySelector(".bulk-reason").value.trim();
      if (!reason) { showToast("Type a reason first."); return; }
      extra.reason = reason;
    }
    // A parent issue that is both a plan's heading and a row of the plan goes in the request once.
    const byRepository = new Map();
    for (const row of rows) {
      const numbers = byRepository.get(row.dataset.repository) ?? new Set();
      byRepository.set(row.dataset.repository, numbers.add(Number(row.dataset.number)));
    }
    for (const [repository, numbers] of byRepository) {
      if (await writeIssues(name, repository, [...numbers], extra)) {
        rows.filter((row) => row.dataset.repository === repository).forEach((row) => checkedRows.delete(rowKey(row)));
      }
    }
    saveSelection();
    await refetchPageBody();
  }

  // One action of a row's menu or of the detail pane. Drop reads its reason from the pane's Reason field,
  // or asks for the reason when the row menu has no field.
  async function runRowAction(name, repository, number, reasonField = null) {
    const extra = {};
    if (name === "approve") {
      extra.items = await chosenItems(`${repository}#${number}`);
      if (!extra.items) return;
    }
    if (name === "drop") {
      const reason = reasonField ? reasonField.value.trim() : window.prompt(`Why is issue #${number} dropped?`)?.trim();
      if (!reason) {
        if (reasonField) showToast("Type a reason first.");
        return;
      }
      extra.reason = reason;
    }
    await writeIssues(name, repository, [number], extra);
    await refetchPageBody();
  }

  async function writeIssues(name, repository, numbers, extra) {
    const action = BULK_ACTIONS[name];
    showToast("Working…");
    const answer = await postJson(action.url, { repository, numbers, ...extra });
    if (answer) showToast(action.done(numbers.map((number) => `#${number}`).join(", "), answer));
    return answer !== null;
  }

  // The items of the tier-human list that the human checks in the dialog of Approve…, which opens with the
  // server's default items checked, or null when the human cancels.
  function chosenItems(issues) {
    approveDialog.querySelector(".approve-issues").textContent =
      `Approve ${issues}. The yes covers each PR of these issues and of every issue below them, on the checked items of the tier-human list, except in a project whose [tiers] approve_every_pr of yesmerge.toml is true:`;
    const boxes = Array.from(approveDialog.querySelectorAll("input[type=checkbox]"));
    boxes.forEach((box) => { box.checked = box.defaultChecked; });
    approveDialog.returnValue = "";
    approveDialog.showModal();
    return new Promise((resolve) => {
      approveDialog.addEventListener("close", () => {
        const approved = approveDialog.returnValue === "approve";
        resolve(approved ? boxes.filter((box) => box.checked).map((box) => Number(box.value)) : null);
      }, { once: true });
    });
  }

  function bindBulkBar() {
    for (const name of Object.keys(BULK_ACTIONS)) {
      bulkBar.querySelector(`[data-bulk="${name}"]`).addEventListener("click", () => runBulk(name));
    }
    bulkBar.querySelector(".bulk-clear").addEventListener("click", () => {
      checkedRows.clear();
      saveSelection();
      pageList.querySelectorAll(".row-select").forEach((box) => { box.checked = false; });
      updateBulkBar();
    });
  }

  // The checkbox of a row or of a plan's heading, one of the elements of `SELECTABLE`.
  function bindSelectBox(element) {
    const box = element.querySelector(".row-select");
    box.checked = checkedRows.has(rowKey(element));
    box.addEventListener("change", () => {
      if (box.checked) checkedRows.add(rowKey(element));
      else checkedRows.delete(rowKey(element));
      saveSelection();
      updateBulkBar();
    });
  }

  function bindBodyEvents() {
    document.querySelectorAll("tr.task-row").forEach((row) => {
      bindRow(row, () => select(targetFromRow(row)));
      bindSelectBox(row);
      row.querySelector(".status-button")?.addEventListener("click", (event) => {
        event.stopPropagation();
        openStatus(row);
      });
      row.querySelectorAll("a.dep-chip").forEach((link) => {
        link.addEventListener("click", (event) => goToPlan(event, row.dataset.repository));
      });
      onClick(row, "button.dep-chip", (chip) => {
        goToRow({ repository: row.dataset.repository, branch: chip.dataset.branch }, chip.textContent);
      });
    });
    document.querySelectorAll(".graph-card[data-branch]").forEach((card) => {
      bindRow(card, () => select(targetFromRow(card)));
    });
    bindMergedToggles();
    document.querySelectorAll("summary.plan-heading").forEach((heading) => {
      bindSelectBox(heading);
      bindMenu(heading);
    });
    bindTreeToggles();
    watchGraph();
    // A worktree that no row names opens no detail pane. Its "…" button and right-click menu reveal it.
    document.querySelectorAll(".other-worktrees li[data-repository]").forEach((item) => {
      bindRow(item, () => {});
      const revealLink = item.querySelector(".reveal-link");
      if (revealLink) {
        revealLink.addEventListener("click", (event) => {
          event.stopPropagation();
          revealPath(revealLink.dataset.path);
        });
      }
    });
    bindParameterLinks(pageHeader);
    updateBulkBar();
  }

  // The arrows of the graph follow the cards, so the page draws them again whenever the graph changes
  // its size, such as when the detail pane opens beside it or the window narrows.
  const graphObserver = new ResizeObserver(() => drawGraphArrows());

  function watchGraph() {
    graphObserver.disconnect();
    const graph = document.getElementById("task-graph");
    if (graph) graphObserver.observe(graph);
  }

  // Each arrow leaves the right edge of the card that a row waits on and enters the left edge of the
  // row's card, with its words, such as "same file" on a hold, above its middle. The <svg> covers the
  // whole graph, so an arrow may join two bands. A card of a collapsed band draws no arrow. An arrow with
  // a lane skips a column of its band, so it runs in its lane under the band's cards, as `laneRoute` says.
  // The bold arrows of the critical path draw last, so that no thin arrow covers a bold arrowhead.
  function drawGraphArrows() {
    const graph = document.getElementById("task-graph");
    if (!graph) return;
    const svg = graph.querySelector("svg.graph-arrows");
    svg.setAttribute("width", String(graph.scrollWidth));
    svg.setAttribute("height", String(graph.scrollHeight));
    svg.querySelectorAll(".graph-edge, .graph-edge-label").forEach((drawn) => drawn.remove());
    const origin = graph.getBoundingClientRect();
    const laneGap = parseFloat(getComputedStyle(graph).getPropertyValue("--graph-lane-gap"));
    const cards = new Map(Array.from(graph.querySelectorAll(".graph-card")).map((card) => [card.dataset.node, card]));
    const edges = JSON.parse(graph.dataset.edges);
    edges.sort((first, second) => (first.kind === "critical") - (second.kind === "critical"));
    for (const edge of edges) {
      const source = cards.get(edge.source);
      const target = cards.get(edge.target);
      if (!source?.checkVisibility() || !target?.checkVisibility()) continue;
      const from = source.getBoundingClientRect();
      const to = target.getBoundingClientRect();
      const ends = {
        x1: from.right - origin.left,
        y1: from.top + from.height / 2 - origin.top,
        x2: to.left - origin.left,
        y2: to.top + to.height / 2 - origin.top,
      };
      const route = edge.lane === null
        ? curveRoute(ends)
        : laneRoute(ends, { source, target, lane: edge.lane }, { origin, laneGap });
      const path = document.createElementNS(SVG_NS, "path");
      path.setAttribute("d", route.path);
      path.setAttribute("class", `graph-edge edge-${edge.kind}`);
      path.setAttribute("marker-end", edge.kind === "critical" ? "url(#graph-arrowhead-critical)" : "url(#graph-arrowhead)");
      svg.appendChild(path);
      if (edge.label) {
        const words = document.createElementNS(SVG_NS, "text");
        words.setAttribute("class", "graph-edge-label");
        words.setAttribute("x", String(route.middle.x));
        words.setAttribute("y", String(route.middle.y - ARROW_LABEL_RISE));
        words.textContent = edge.label;
        svg.appendChild(words);
      }
    }
  }

  // The curve of an arrow between two neighbouring columns, or between two bands. The curve's two control
  // points mirror each other, so its middle is the middle of its two ends.
  function curveRoute({ x1, y1, x2, y2 }) {
    const bend = Math.max(ARROW_MIN_BEND, Math.abs(x2 - x1) / 2);
    return {
      path: `M${x1},${y1} C${x1 + bend},${y1} ${x2 - bend},${y2} ${x2},${y2}`,
      middle: { x: (x1 + x2) / 2, y: (y1 + y2) / 2 },
    };
  }

  // The route of an arrow in its lane under the cards of its band: right out of the card that it leaves,
  // down in the gap after that card's column, along the lane, up in the gap before the column of the card
  // that it enters, and right into that card. Lane i stands i + 1 lane gaps under the band's lowest card.
  // A band of n lanes cuts each gap into 2n + 1 equal steps. Lane i goes down at step i + 1 and up at step
  // 2n - i, so no two lanes of the band share a run down, along or up. Arrows of one card still share
  // the short run at that card. The arrow's words stand over the middle of its lane.
  function laneRoute({ x1, y1, x2, y2 }, { source, target, lane }, { origin, laneGap }) {
    const box = source.closest(".graph-columns");
    const lanes = Number(getComputedStyle(box).getPropertyValue("--lanes"));
    const sourceColumn = source.closest(".graph-column");
    const targetColumn = target.closest(".graph-column");
    const gapStep = (left, right) => (right.getBoundingClientRect().left - left.getBoundingClientRect().right) / (2 * lanes + 1);
    const down = sourceColumn.getBoundingClientRect().right + gapStep(sourceColumn, sourceColumn.nextElementSibling) * (lane + 1) - origin.left;
    const before = targetColumn.previousElementSibling;
    const up = before.getBoundingClientRect().right + gapStep(before, targetColumn) * (2 * lanes - lane) - origin.left;
    const lowest = Math.max(...Array.from(box.querySelectorAll(".graph-card"), (card) => card.getBoundingClientRect().bottom));
    const y = lowest + laneGap * (lane + 1) - origin.top;
    return { path: `M${x1},${y1} H${down} V${y} H${up} V${y2} H${x2}`, middle: { x: (down + up) / 2, y } };
  }

  document.addEventListener("click", (event) => {
    if (!contextMenu.contains(event.target)) hideContextMenu();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!contextMenu.hidden) hideContextMenu();
    else if (!logPanel.hidden) logPanel.hidden = true;
    else if (!detailPane.hidden) closeDetail();
  });
  const logPanelClose = document.getElementById("log-panel-close");
  if (logPanelClose) logPanelClose.addEventListener("click", () => { logPanel.hidden = true; });
  restoreChoices();
  bindBodyEvents();
  bindGroupToggles();
  bindFilters();
  bindOpenAll();
  bindBulkBar();
  bindPaneResizer();
  updateTabTitle();
  window.pollKeptView(pollPasses, refetchPageBody);
})();
