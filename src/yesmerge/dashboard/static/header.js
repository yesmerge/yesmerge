// The header of every tab: a choice in the tab's choice list, of the projects or of the weeks, opens the
// address of the choice. The board reads its header again without a reload, so the page listens on the
// document and not on the list.
(() => {
  "use strict";

  document.addEventListener("change", (event) => {
    const list = event.target.closest("select[data-navigate]");
    if (list) window.location.assign(list.value);
  });
})();
