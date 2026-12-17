// The Reviews tab: the page polls `/api/reviews/passes` through `pollPageParts` of poll.js, and reads the
// header, the tiles and the panels again without a reload when the count of the view's changes differs
// from the shown view's.
(() => {
  "use strict";

  window.pollPageParts({ endpoint: "/api/reviews/passes", partIds: ["page-list"], afterRead: () => {} });
})();
