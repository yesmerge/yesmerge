// The header of every tab: a choice in the tab's choice list, of the projects or of the weeks, opens the
// address of the choice. A click on the cap of a daily-cap bar edits the cap in place. The board reads its header again without a reload, so the page listens on the
// document and not on an element of the header.
(() => {
  "use strict";

  document.addEventListener("change", (event) => {
    const list = event.target.closest("select[data-navigate]");
    if (list) window.location.assign(list.value);
  });

  // How far the arrow keys move the cap.
  const CAP_STEP = 10;
  // The digits of `MAX_DAILY_CAP` of `models/__init__.py`.
  const CAP_DIGITS = 4;

  // Whether the human uses a part of the header that a new header would close: the choice list or the
  // input of a cap that holds the focus, or an input whose cap still saves. A poll then keeps the shown
  // header.
  window.headerInUse = () =>
    Boolean(document.querySelector("select[data-navigate]:focus, .cap-edit:focus-within, .cap-edit[data-saving]"));

  function capButton(words, label, type) {
    const button = document.createElement("button");
    button.type = type;
    button.textContent = words;
    button.setAttribute("aria-label", label);
    return button;
  }

  function showCapError(bar, message) {
    bar.querySelector(".cap-error")?.remove();
    bar.querySelector(".cap-edit input").setAttribute("aria-invalid", String(Boolean(message)));
    if (!message) return;
    const error = document.createElement("span");
    error.className = "cap-error";
    error.setAttribute("role", "alert");
    error.textContent = message;
    bar.append(error);
  }

  // Save the cap, and put the bar that the server answers in place of `bar`. A failure keeps the input,
  // with the typed cap, and shows its reason under the bar.
  async function saveCap(bar, repository, typed) {
    if (!/^[0-9]+$/.test(typed)) return showCapError(bar, "Enter a whole number, 0 or more.");
    let message = "The change did not save. Try again.";
    try {
      const response = await fetch("/api/daily-cap", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ repository, cap: Number(typed) }),
      });
      if (response.ok) {
        const fresh = document.createElement("template");
        fresh.innerHTML = await response.text();
        const newBar = fresh.content.querySelector(".limit-bar");
        bar.replaceWith(newBar);
        newBar.querySelector(".cap-value").focus();
        return;
      }
      const { detail } = await response.json();
      if (typeof detail === "string") message = detail;
    } catch (error) {
      // The server is restarting or gone, or answered no JSON. The message asks for another try.
      console.warn(error);
    }
    showCapError(bar, message);
  }

  // Put an input in place of the cap. Enter or ✓ saves, Escape or ✕ brings the old cap back. The bar shows
  // no hint meanwhile.
  function editCap(value) {
    const bar = value.closest(".limit-bar");
    const { hint } = bar.dataset;
    const form = document.createElement("form");
    form.className = "cap-edit";
    const input = document.createElement("input");
    input.inputMode = "numeric";
    input.maxLength = CAP_DIGITS;
    input.value = value.dataset.cap;
    input.setAttribute("aria-label", `Daily start cap of ${value.dataset.repository}`);
    const save = capButton("✓", "Save the cap", "submit");
    const cancel = capButton("✕", "Keep the old cap", "button");
    form.append(input, save, cancel);

    // A cap that still saves cannot be called back, so the input stays until the server answers.
    function close() {
      if ("saving" in form.dataset) return;
      showCapError(bar, "");
      form.replaceWith(value);
      bar.dataset.hint = hint;
      value.focus();
    }

    cancel.addEventListener("click", close);
    input.addEventListener("input", () => showCapError(bar, ""));
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if ("saving" in form.dataset) return;
      form.dataset.saving = "";
      input.focus();
      await saveCap(bar, value.dataset.repository, input.value.trim());
      delete form.dataset.saving;
    });
    form.addEventListener("keydown", (event) => {
      // The page's own Escape would also close the detail pane.
      if (event.key === "Escape") {
        event.stopPropagation();
        close();
      }
      const step = { ArrowUp: CAP_STEP, ArrowDown: -CAP_STEP }[event.key];
      if (event.target !== input || !step) return;
      event.preventDefault();
      const moved = (Number.parseInt(input.value, 10) || 0) + step;
      input.value = String(Math.min(10 ** CAP_DIGITS - 1, Math.max(0, moved)));
      showCapError(bar, "");
    });
    bar.dataset.hint = "";
    value.replaceWith(form);
    input.select();
  }

  document.addEventListener("click", (event) => {
    const value = event.target.closest(".cap-value");
    if (value) editCap(value);
  });
})();
