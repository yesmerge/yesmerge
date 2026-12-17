// The one hint bubble of every tab. Any element with a `data-hint` attribute shows its hint in the
// bubble, after a short delay of hover or of keyboard focus. The bubble sits under the element, or over
// the element when the window has no room under it, and stays inside the window. An empty `data-hint`
// shows no bubble. The page listens on
// the document, so the elements that the board reads again without a reload show their hints too.
(() => {
  "use strict";

  // The wait in milliseconds before the bubble shows. A move from one hint to the next shows at once.
  const HINT_DELAY_MS = 300;
  // The space in pixels between the element and the bubble, which the bubble's arrow points across.
  const ELEMENT_GAP = 8;
  // The least space in pixels between the bubble and the edge of the window.
  const WINDOW_MARGIN = 8;
  // The arrow's distance in pixels from the left of the element, and its least distance from the bubble's ends.
  const ARROW_INSET = 16;
  // An element with a hint. An empty `data-hint` holds no hint.
  const HINTED = '[data-hint]:not([data-hint=""])';

  const bubble = document.createElement("div");
  bubble.id = "hint-bubble";
  bubble.className = "hint-bubble";
  bubble.setAttribute("role", "tooltip");
  bubble.hidden = true;
  document.body.append(bubble);

  let hintedElement = null;
  // The newest point of the pointer over the hinted element, or null for a hint of the keyboard focus.
  let hintPointer = null;
  let timer = 0;

  // The box to place the bubble against, and whether the bubble goes over the box first. A shape of
  // the usage chart may span the whole plot, so the bubble of a chart shape shows over the pointer,
  // where the readout of `usage.js` under the pointer stays in view.
  function anchorOf(element, pointer) {
    if (pointer && element instanceof SVGElement) {
      return { box: { left: pointer.x, right: pointer.x, top: pointer.y, bottom: pointer.y }, overFirst: true };
    }
    return { box: element.getBoundingClientRect(), overFirst: false };
  }

  function place({ box, overFirst }) {
    const width = bubble.offsetWidth;
    const height = bubble.offsetHeight;
    const fitsBelow = box.bottom + ELEMENT_GAP + height + WINDOW_MARGIN <= window.innerHeight;
    const fitsOver = box.top - ELEMENT_GAP - height >= WINDOW_MARGIN;
    const below = overFirst ? !fitsOver : fitsBelow;
    const top = below ? box.bottom + ELEMENT_GAP : box.top - ELEMENT_GAP - height;
    const left = Math.max(WINDOW_MARGIN, Math.min(box.left, window.innerWidth - width - WINDOW_MARGIN));
    const pointAt = Math.min(box.left + ARROW_INSET, (box.left + box.right) / 2);
    const arrowMiddle = Math.max(ARROW_INSET, Math.min(pointAt - left, width - ARROW_INSET));
    bubble.classList.toggle("below", below);
    bubble.classList.toggle("above", !below);
    bubble.style.top = `${Math.max(WINDOW_MARGIN, top)}px`;
    bubble.style.left = `${left}px`;
    bubble.style.setProperty("--arrow-middle", `${arrowMiddle}px`);
  }

  // A screen reader reads the bubble as the description of the element, unless the element names its
  // own description, as a limit bar does.
  function describe(element) {
    if (element.hasAttribute("aria-describedby")) return;
    element.setAttribute("aria-describedby", bubble.id);
    element.dataset.hintDescribed = "";
  }

  function hide() {
    clearTimeout(timer);
    bubble.hidden = true;
    if (hintedElement && "hintDescribed" in hintedElement.dataset) {
      hintedElement.removeAttribute("aria-describedby");
      delete hintedElement.dataset.hintDescribed;
    }
    hintedElement = null;
    hintPointer = null;
  }

  // Hide the hint of the element before, and show the hint of `element` after the delay.
  function showAfterDelay(element, pointer) {
    const mustWait = bubble.hidden;
    hide();
    hintedElement = element;
    hintPointer = pointer;
    bubble.textContent = element.dataset.hint;
    describe(element);
    timer = setTimeout(() => {
      if (!element.isConnected) return hide();
      bubble.hidden = false;
      place(anchorOf(element, hintPointer));
    }, mustWait ? HINT_DELAY_MS : 0);
  }

  document.addEventListener("pointerover", (event) => {
    const element = event.target.closest(HINTED);
    if (element === hintedElement) return;
    if (element) showAfterDelay(element, { x: event.clientX, y: event.clientY });
    else hide();
  });
  // The bubble of a chart shape follows the pointer along the shape.
  document.addEventListener("pointermove", (event) => {
    if (!hintPointer || !(hintedElement instanceof SVGElement)) return;
    hintPointer = { x: event.clientX, y: event.clientY };
    if (!bubble.hidden) place(anchorOf(hintedElement, hintPointer));
  });
  document.addEventListener("pointerout", (event) => {
    if (!event.relatedTarget) hide();
  });
  document.addEventListener("focusin", (event) => {
    const element = event.target.closest(HINTED);
    if (element && element !== hintedElement && event.target.matches(":focus-visible")) showAfterDelay(element, null);
  });
  document.addEventListener("focusout", (event) => {
    if (hintedElement && hintedElement.contains(event.target)) hide();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hide();
  });
  document.addEventListener("pointerdown", hide);
  window.addEventListener("scroll", hide, true);
  window.addEventListener("resize", hide);
})();
