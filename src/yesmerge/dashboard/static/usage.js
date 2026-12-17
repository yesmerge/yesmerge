// The Usage tab: over the chart's plot, a line, a dot on each vendor's line and a readout follow the
// pointer. The readout names the moment under the pointer, the percentage of each line at that moment and
// the newest Claude reading before it. The chart of one day draws one panel per vendor, and the vertical line crosses them all.
// On the chart of one day, the ← and → keys follow the links to the day before and the day after.
// A drag across the plot selects a period: the page writes its `from` and `to` in the page's address
// and reads the panel of the period. A click without a drag, the Esc key or the clear link of the
// selected period clears the selection. A failed read keeps the panel and the address as they were,
// and names the failure under the chart.
// The page polls `/api/usage/passes` through `pollPageParts` of poll.js, and reads the header and the
// panel again without a reload when the count of the view's changes differs from the shown view's.
(() => {
  "use strict";

  // The space in pixels between the pointer and the readout.
  const READOUT_GAP = 12;
  // The part of the page beside the header that a newer view replaces.
  const PANEL_ID = "usage-panel";
  const MINUTE = 60 * 1000;
  // A drag of the pointer shorter than this, in pixels of the screen, is a click.
  const LEAST_DRAG_PIXELS = 4;
  // The ends of a selected period round to this step on the chart of a week, and on the chart of a day.
  const WEEK_ROUNDING = 30 * MINUTE;
  const DAY_ROUNDING = 5 * MINUTE;
  // The queries of the page's address that hold the selected period.
  const PERIOD_QUERIES = ["from", "to"];
  const SVG_NAMESPACE = "http://www.w3.org/2000/svg";
  // The read of the page at its address, which `pollPageParts` returns.
  let readNow = async () => null;
  // The drag across the plot, from its pointer down to its pointer up, or null.
  let drag = null;

  // The percentage at `moment` on the straight line between the points around it, or null outside the points.
  function percentAt(points, moment) {
    for (let index = 1; index < points.length; index++) {
      const [beforeAt, before] = points[index - 1];
      const [afterAt, after] = points[index];
      if (beforeAt <= moment && moment <= afterAt) {
        if (afterAt === beforeAt) return after;
        return before + ((after - before) * (moment - beforeAt)) / (afterAt - beforeAt);
      }
    }
    return null;
  }

  // The newest of `readings` at or before `moment`, or undefined before the first reading.
  function readingBefore(readings, moment) {
    return readings.findLast(([at]) => at <= moment);
  }

  // The moment as day/month and hour:minute in the browser's time zone. The dashboard listens only on
  // 127.0.0.1, so the browser runs on the dashboard's machine and shares the time zone of the chart's dates.
  function momentText(moment) {
    const local = new Date(moment);
    const twoDigits = (number) => String(number).padStart(2, "0");
    return `${local.getDate()}/${local.getMonth() + 1} ${twoDigits(local.getHours())}:${twoDigits(local.getMinutes())}`;
  }

  const periodSelected = () => PERIOD_QUERIES.some((name) => new URL(window.location.href).searchParams.has(name));

  // Show `period`, its start and its end in milliseconds, or the chart's whole span for null: write the
  // period in the page's address, and read the page there. A failed read restores the address, calls
  // `restore`, which puts the band of the drag back, and names the failure under the chart.
  async function showPeriod(period, restore = () => {}) {
    const before = window.location.href;
    const address = new URL(before);
    PERIOD_QUERIES.forEach((name, end) => {
      if (period) address.searchParams.set(name, new Date(period[end]).toISOString());
      else address.searchParams.delete(name);
    });
    window.history.replaceState(null, "", address);
    const failure = await readNow();
    if (!failure) return;
    window.history.replaceState(null, "", before);
    restore();
    const line = document.getElementById("period-failure");
    if (!line) return;
    line.textContent = `The panel of the period did not load: ${failure}. The panel shows the period before.`;
    line.hidden = false;
  }

  // Bind the readout and the drag to the chart that the page shows now. A page without a sample has no chart.
  function bindChart() {
    const svg = document.querySelector(".usage-chart > svg[data-readout]");
    if (!svg) return;
    const figure = svg.parentElement;
    const readoutData = JSON.parse(svg.dataset.readout);
    const line = svg.querySelector(".hover-line");
    // One dot per line of the readout, in the same order, the Claude line first.
    const dots = svg.querySelectorAll(".hover-dot");
    const readoutBox = figure.querySelector(".chart-readout");
    const svgPoint = (event) => new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.getScreenCTM().inverse());
    const insidePlot = (point) => point.x >= readoutData.left && point.x <= readoutData.right && point.y >= readoutData.top && point.y <= readoutData.bottom;
    const momentAt = (x) => readoutData.start + ((readoutData.end - readoutData.start) * (x - readoutData.left)) / (readoutData.right - readoutData.left);
    const plotX = (x) => Math.min(Math.max(x, readoutData.left), readoutData.right);

    // The percentage of the Claude line at `moment`, or of its projection, and the words for it.
    function claudeReading(moment) {
      const points = readoutData.lines[0].points;
      const estimate = percentAt(points, moment);
      const reading = readingBefore(readoutData.readings, moment);
      if (estimate !== null && reading) {
        const [readAt, read] = reading;
        return { percent: estimate, words: `Claude about ${estimate.toFixed(1)}%, last reading ${read}% at ${momentText(readAt)}` };
      }
      const projected = percentAt(readoutData.projection, moment);
      if (projected !== null) return { percent: projected, words: `Claude projected ${projected.toFixed(1)}%` };
      return { percent: null, words: `Claude ${moment < points[0][0] ? "before the first sample" : "after the newest sample"}` };
    }

    // The same for another vendor's line, without words where the line has no percentage.
    function vendorReading({ name, points }, moment) {
      const percent = percentAt(points, moment);
      return { percent, words: percent === null ? "" : `${name} about ${percent.toFixed(1)}%` };
    }

    // Move `dot` up or down to its line at `percent`, or hide it where the panel of the line does not show that percentage.
    function placeDot(dot, { top, bottom, low, high }, percent) {
      const shown = percent !== null && percent >= low && percent <= high;
      dot.style.visibility = shown ? "visible" : "hidden";
      if (shown) dot.setAttribute("cy", top + ((bottom - top) * (high - percent)) / (high - low));
    }

    function hide() {
      figure.classList.remove("hovering");
    }

    function show(event) {
      const point = svgPoint(event);
      if (!insidePlot(point)) {
        hide();
        return;
      }
      const moment = momentAt(point.x);
      const [, ...others] = readoutData.lines;
      const readings = [claudeReading(moment), ...others.map((other) => vendorReading(other, moment))];
      line.setAttribute("x1", point.x);
      line.setAttribute("x2", point.x);
      dots.forEach((dot, index) => {
        dot.setAttribute("cx", point.x);
        placeDot(dot, readoutData.lines[index], readings[index].percent);
      });
      readoutBox.textContent = [momentText(moment), ...readings.map(({ words }) => words).filter(Boolean)].join("\n");
      figure.classList.add("hovering");
      const box = figure.getBoundingClientRect();
      const left = event.clientX - box.left + READOUT_GAP;
      const flipped = left + readoutBox.offsetWidth > box.width;
      readoutBox.style.left = `${flipped ? left - readoutBox.offsetWidth - 2 * READOUT_GAP : left}px`;
      readoutBox.style.top = `${event.clientY - box.top + READOUT_GAP}px`;
    }

    // The band of the selected period, which the page drew, or a new band in the group of the reset's line,
    // which the plot clips to its span, across every panel.
    function bandOf() {
      const drawn = svg.querySelector(".period-band");
      if (drawn) return drawn;
      const band = document.createElementNS(SVG_NAMESPACE, "rect");
      band.setAttribute("class", "period-band");
      band.setAttribute("y", readoutData.top);
      band.setAttribute("height", readoutData.bottom - readoutData.top);
      svg.querySelector(".reset").after(band);
      return band;
    }

    svg.addEventListener("pointerdown", (event) => {
      const point = svgPoint(event);
      if (event.button !== 0 || !insidePlot(point)) return;
      const band = bandOf();
      const kept = ["x", "width"].map((name) => [name, band.getAttribute(name)]);
      // Put the band back as the page drew it, or remove a band that the drag added.
      const restore = () => kept.forEach(([name, value]) => (value === null ? band.remove() : band.setAttribute(name, value)));
      drag = { x: point.x, clientX: event.clientX, band, restore };
      svg.setPointerCapture(event.pointerId);
    });
    svg.addEventListener("pointermove", (event) => {
      if (!drag) return;
      const x = plotX(svgPoint(event).x);
      drag.band.setAttribute("x", Math.min(x, plotX(drag.x)));
      drag.band.setAttribute("width", Math.abs(x - plotX(drag.x)));
    });
    svg.addEventListener("pointerup", (event) => {
      if (!drag) return;
      const { x, clientX, restore } = drag;
      drag = null;
      if (Math.abs(event.clientX - clientX) < LEAST_DRAG_PIXELS) {
        restore();
        if (periodSelected()) showPeriod(null);
        return;
      }
      // Only the chart of one day holds the steps to the days beside it, also on a day of 23 or 25 hours.
      const rounding = figure.querySelector(".day-steps") ? DAY_ROUNDING : WEEK_ROUNDING;
      const [first, last] = [x, svgPoint(event).x].map(plotX).sort((one, other) => one - other);
      const start = Math.round(momentAt(first) / rounding) * rounding;
      showPeriod([start, Math.max(Math.round(momentAt(last) / rounding) * rounding, start + rounding)], restore);
    });
    svg.addEventListener("pointercancel", () => {
      if (!drag) return;
      drag.restore();
      drag = null;
    });
    svg.addEventListener("pointermove", show);
    svg.addEventListener("pointerleave", hide);
  }

  // A new panel would remove the readout under the pointer, or the band of a drag.
  function chartInUse() {
    return drag !== null || Boolean(document.querySelector(".usage-chart.hovering"));
  }

  // The clear link of the selected period, and the Esc key, show the chart's whole span again.
  function clearPeriod(event) {
    if (!periodSelected()) return;
    event.preventDefault();
    showPeriod(null);
  }

  // Follow the step link whose `data-key` names the pressed key, unless the key types into a field or a modifier changes it.
  function stepDay(event) {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.target.closest("input, select, textarea")) return;
    const step = document.querySelector(`.day-steps a[data-key="${event.key}"]`);
    if (step) window.location.assign(step.href);
  }

  bindChart();
  document.addEventListener("keydown", stepDay);
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") clearPeriod(event); });
  document.addEventListener("click", (event) => { if (event.target.closest("[data-clear-period]")) clearPeriod(event); });
  readNow = window.pollPageParts({ endpoint: "/api/usage/passes", partIds: [PANEL_ID], afterRead: bindChart, tabInUse: chartInUse });
})();
