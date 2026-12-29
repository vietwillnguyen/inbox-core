// The Home page: how the last seven days went, and where each setting now lives. It only reads.
"use strict";

(() => {
  const D = window.InboxDraft;
  const C = () => window.InboxConsole;
  const $ = (id) => document.getElementById(id);
  const el = (...args) => C().el(...args);
  const when = (...args) => C().when(...args);
  const loadView = (...args) => C().loadView(...args);

  function renderOverview(data) {
    $("overview-note").textContent = data.audit_kept
      ? "Counts of messages inbox-core handled since " + when(data.since) + "."
      : "This service keeps no audit record, so message counts are not available. Reviewed drafts are counted from the review queue.";
    const week = $("overview-week");
    week.replaceChildren();
    const figures = [
      ["Messages", data.week.messages],
      ["Answered", data.week.answered],
      ["By a quick reply", data.week.by_quick_reply],
      ["Held for review", data.week.held],
      ["Handed off", data.week.handed_off],
      ["Hand-offs that reached a person", data.week.handed_off_reached],
      ["Drafts sent as written", data.week.drafts_sent_as_written],
      ["Drafts sent edited", data.week.drafts_sent_edited],
    ];
    for (const [name, value] of figures) {
      const cell = el("div");
      cell.appendChild(el("dt", "", name));
      cell.appendChild(el("dd", "", typeof value === "number" ? String(value) : "-"));
      week.appendChild(cell);
    }
    const tapped = (data.most_tapped || []).map((item) => `${item.button} (${item.taps})`);
    if (tapped.length) {
      const cell = el("div");
      cell.appendChild(el("dt", "", "Most tapped"));
      cell.appendChild(el("dd", "", tapped.join(", ")));
      week.appendChild(cell);
    }
    renderGaps(data.gaps);
  }

  // Gaps the assistant could not answer and people did: counts only, never a question's words.
  function renderGaps(gaps) {
    $("overview-gaps-card").hidden = !gaps;
    if (!gaps) return;
    $("overview-gaps-note").textContent = "A gap is closed when its answer is approved and live. " +
      (typeof gaps.used === "number"
        ? "Used in replies counts sent replies that cited an approved answer."
        : "This service keeps no approved answers, so Used in replies is not counted.");
    const list = $("overview-gaps");
    list.replaceChildren();
    for (const [name, value] of [["Gaps found", gaps.found], ["Closed", gaps.closed], ["Waiting", gaps.waiting], ["Used in replies", gaps.used]]) {
      const cell = el("div");
      cell.appendChild(el("dt", "", name));
      cell.appendChild(el("dd", "", typeof value === "number" ? String(value) : "-"));
      list.appendChild(cell);
    }
  }

  for (const button of document.querySelectorAll("[data-go]")) {
    button.addEventListener("click", () => C().go(button.dataset.go));
  }

  D.define("home", {
    slices: [],
    async open() {
      await loadView("/tab/assistant/overview", renderOverview);
    },
  });
})();
