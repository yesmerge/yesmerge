// The poll of a kept view, which the Tasks, Usage, History and Reviews tabs share: a short request every few
// seconds, and none while the tab is hidden. An open stream per page would hold one of the browser's
// six connections to this host for as long as the page stays open, and a seventh page load would wait
// for one of them to close. While the shown view is stale and a newer one builds, the page shows the
// banner `#updating-banner`. While the shown view is at least `FADE_AFTER_SECONDS` old, the page fades
// the parts of the view.
window.pollKeptView = (() => {
  "use strict";

  // The header of each tab, whose `data-passes` holds the count of the shown view's changes.
  const HEADER_ID = "board-header";
  const POLL_SECONDS = 3;
  // While a newer view builds, the page asks this often, so the new view shows soon after the build ends.
  const UPDATING_POLL_SECONDS = 0.25;
  const SECONDS_PER_MINUTE = 60;
  const MINUTES_PER_HOUR = 60;
  const MINUTES_SHOWN_AS_MINUTES = 120;
  // The class of the body that fades the shown view, as dashboard.css says.
  const STALE_CLASS = "view-stale";
  // A view at least this old fades, on every tab, whether or not a newer one builds.
  const FADE_AFTER_SECONDS = 5 * SECONDS_PER_MINUTE;
  const MILLISECONDS_PER_SECOND = 1000;

  function ageText(seconds) {
    const minutes = Math.floor(seconds / SECONDS_PER_MINUTE);
    if (minutes < MINUTES_SHOWN_AS_MINUTES) return `${minutes} min`;
    return `${Math.floor(minutes / MINUTES_PER_HOUR)} h`;
  }

  // Show the banner while the poll's `answer` says that the shown view is stale and a newer one builds,
  // with the shown view's age. A null answer, from a failed poll, hides the banner. The banner's
  // `data-noun` names the view, such as "board".
  function showUpdating(answer) {
    const banner = document.getElementById("updating-banner");
    const stale = Boolean(answer?.updating && answer.stale);
    banner.hidden = !stale;
    if (stale) {
      const noun = banner.dataset.noun;
      banner.querySelector(".updating-text").textContent =
        `Updating the ${noun}. The ${noun} below was computed ${ageText(answer.age_seconds)} ago.`;
    }
  }

  // Run `pollOnce` now and after each run, sooner while the answer it resolves says that a newer view
  // builds. `pollOnce` resolves the server's `KeptPoll`, or null when the poll failed. When the hidden
  // tab shows again, run `onShown` first.
  return (pollOnce, onShown = () => {}) => {
    let pollTimer = null;
    // The time of the browser's clock at which the build of the shown view ended. Until an answer
    // speaks of the shown view, the time at which the page loaded, since the view was built before.
    // A failed poll keeps it, so the view fades while the server is gone too.
    let builtAt = performance.timeOrigin;

    // Fade the shown view once it is `FADE_AFTER_SECONDS` old. Only an answer about the shown view, whose
    // count of changes equals the count of the header `#board-header`, moves the build time. The page
    // can keep an older view than the server's, such as while the human uses the Usage chart.
    function showAge(answer) {
      const shownPasses = Number(document.getElementById(HEADER_ID)?.dataset.passes);
      if (answer?.passes === shownPasses) builtAt = Date.now() - answer.age_seconds * MILLISECONDS_PER_SECOND;
      const old = Date.now() - builtAt >= FADE_AFTER_SECONDS * MILLISECONDS_PER_SECOND;
      document.body.classList.toggle(STALE_CLASS, old);
    }

    async function poll() {
      pollTimer = null;
      if (document.hidden) return;
      const answer = await pollOnce();
      showUpdating(answer);
      showAge(answer);
      schedulePoll(answer?.updating ? UPDATING_POLL_SECONDS : POLL_SECONDS);
    }

    function schedulePoll(seconds) {
      if (pollTimer === null && !document.hidden) pollTimer = window.setTimeout(poll, seconds * 1000);
    }

    document.addEventListener("visibilitychange", () => {
      if (document.hidden) return;
      window.clearTimeout(pollTimer);
      pollTimer = null;
      onShown();
      poll();
    });
    poll();
  };
})();

// The poll of the Usage, History and Reviews tabs. Each tab polls `endpoint` with the page's query
// through `pollKeptView`, and reads the page again when the count of the view's changes differs from
// the count that the header `#board-header` holds. The page then replaces each part of `partIds`, calls
// `afterRead`, and sends the event `yesmerge:parts-read` on `document`, so that an add-on's script draws
// in the new parts. While the human uses the page, the page keeps the shown parts and the shown count,
// so a later poll reads the page again. `tabInUse` names a use of the tab's own parts. The poll returns
// a function that reads the page at its address at once, also while the human uses the page, such as
// after the tab changed the page's address. That function resolves null after the read, or the failure's
// text when the read failed and the page kept its parts.
// Send the event `yesmerge:parts-read` on `document`, after each insertion of server HTML into a part of
// the page that holds a page slot of the add-ons. A browser runs no script of the inserted HTML, so an
// add-on's script listens for the event and draws again.
window.sendPartsRead = () => document.dispatchEvent(new Event("yesmerge:parts-read"));

window.pollPageParts = (() => {
  "use strict";

  const HEADER_ID = "board-header";

  // A new header would close the choice list that the human has open, and new parts would remove the
  // element of the hint bubble that hint.js shows.
  function headerOrHintInUse() {
    return Boolean(
      document.activeElement?.matches("select[data-navigate]") ||
        document.getElementById("hint-bubble")?.hidden === false,
    );
  }

  return ({ endpoint, partIds, afterRead, tabInUse = () => false }) => {
    const inUse = () => headerOrHintInUse() || tabInUse();
    // Two polls can each start their own read before the first one resolves. Every read claims the
    // next generation, and only the latest one replaces the page's parts.
    let latestReadGeneration = 0;

    // Read the page again, and replace its parts unless a later read started, or unless the human uses
    // the page and `always` is false. Resolve the failure's text, or null.
    async function readPageAgain(always) {
      const generation = ++latestReadGeneration;
      let response;
      try {
        response = await fetch(window.location.href);
      } catch (error) {
        return generation === latestReadGeneration ? error.message : null;
      }
      if (generation !== latestReadGeneration) return null;
      if (!response.ok) return `the page answered ${response.status}`;
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      if (generation !== latestReadGeneration || (!always && inUse())) return null;
      for (const id of [HEADER_ID, ...partIds]) document.getElementById(id).replaceWith(page.getElementById(id));
      afterRead();
      window.sendPartsRead();
      return null;
    }

    async function pollPasses() {
      try {
        const response = await fetch(endpoint + window.location.search);
        // A 404 says that the week picker no longer offers the page's week. Only a reload of the page helps.
        if (!response.ok) throw new Error(`${endpoint} answered ${response.status}`);
        const answer = await response.json();
        const shownPasses = Number(document.getElementById(HEADER_ID).dataset.passes);
        if (answer.passes !== shownPasses && !inUse()) await readPageAgain(false);
        return answer;
      } catch (error) {
        // The server is restarting or gone, or refuses the week. The next poll tries again.
        console.warn(error);
        return null;
      }
    }

    window.pollKeptView(pollPasses);
    return () => readPageAgain(true);
  };
})();
