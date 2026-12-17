// The script of the sample add-on: it marks each add-on cell of the Tasks rows, at the page's load and at
// each event `yesmerge:parts-read`. A second run gives the same result.
(() => {
  "use strict";

  function markCells() {
    document.querySelectorAll("td.addon-cell").forEach((cell) => {
      cell.textContent = `${cell.dataset.repository} ${cell.dataset.branch}`;
    });
  }

  document.addEventListener("yesmerge:parts-read", markCells);
  window.addEventListener("resize", markCells);
  markCells();
})();
