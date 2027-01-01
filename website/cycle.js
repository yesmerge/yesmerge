// The wheel of the cycle: a click on a stage shows the panel of the stage in place of the others.
// Without this script, every panel stands on the page, and each stage is a link to its panel.
const wheel = document.querySelector(".wheel svg");
const tabs = [...wheel.querySelectorAll(".stage")];
const FIRST_STAGE = "stage-plan";

const panelOf = (tab) => document.getElementById(tab.getAttribute("href").slice(1));

function show(selected) {
  for (const tab of tabs) {
    const active = tab === selected;
    tab.setAttribute("aria-selected", String(active));
    tab.setAttribute("tabindex", active ? "0" : "-1");
    panelOf(tab).hidden = !active;
  }
}

// The address follows the visitor's choice, so that a copied link opens the same stage.
function select(tab) {
  history.replaceState(null, "", tab.getAttribute("href"));
  show(tab);
}

function step(event) {
  const move = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
  const position = tabs.indexOf(event.currentTarget);
  if (event.key === " ") {
    event.preventDefault();
    select(event.currentTarget);
  } else if (move) {
    event.preventDefault();
    const next = tabs[(position + move + tabs.length) % tabs.length];
    select(next);
    next.focus();
  }
}

// An address such as yesmerge.dev/#stage-merge opens the page at that stage.
function showAddressed() {
  const addressed = tabs.find((tab) => tab.getAttribute("href") === location.hash);
  if (addressed) {
    show(addressed);
    wheel.scrollIntoView({ block: "center" });
  }
}

wheel.setAttribute("role", "tablist");
for (const tab of tabs) {
  const panel = panelOf(tab);
  tab.setAttribute("role", "tab");
  tab.setAttribute("aria-controls", panel.id);
  panel.setAttribute("role", "tabpanel");
  tab.addEventListener("keydown", step);
  tab.addEventListener("click", (event) => {
    event.preventDefault();
    select(tab);
  });
}
show(tabs.find((tab) => panelOf(tab).id === FIRST_STAGE));
showAddressed();
window.addEventListener("hashchange", showAddressed);
