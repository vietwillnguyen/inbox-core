// The Home page: the six setup steps led by Milo, what needs an administrator, and how the last
// seven days went. It only reads; every step and item opens the page that finishes it.
"use strict";

(() => {
  const D = window.InboxDraft;
  const C = () => window.InboxConsole;
  const $ = (id) => document.getElementById(id);
  const el = (...args) => C().el(...args);
  const when = (...args) => C().when(...args);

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

  const PAGE_NAMES = { knowledge: "Knowledge", assistant: "Assistant", who: "Who answers", channels: "Channels", test: "Test", models: "Models" };
  const MILO = (pose) => `/tab/assets/milo-${pose}.png`;

  // Milo is decoration: empty alt text, and the words beside it say the same thing.
  function milo(id, pose) {
    const image = $(id);
    image.setAttribute("src", MILO(pose));
    image.setAttribute("alt", "");
  }

  const opener = (page, label) => {
    const button = el("button", "link", "Open");
    button.type = "button";
    button.setAttribute("aria-label", label);
    button.addEventListener("click", () => C().go(page));
    return button;
  };

  function renderSetup(state) {
    const details = $("home-setup-steps");
    const finished = state.done === state.steps.length;
    // Folded once all six are done; the administrator can still open it to see them.
    details.open = !finished;
    $("home-setup-count").textContent = finished
      ? "All six steps are done."
      : `${state.done} of ${state.steps.length} done`;
    $("home-setup-title").textContent = finished ? "Setup is done" : "Set up your assistant";
    milo("milo-setup", finished ? "face" : "wave");
    const list = $("home-setup-list");
    list.replaceChildren();
    state.steps.forEach((step, index) => {
      const item = el("li", "rows__item setup__step");
      item.dataset.step = step.key;
      item.dataset.done = String(step.done);
      item.appendChild(el("span", `setup__mark${step.done ? " setup__mark--done" : ""}`, step.done ? "Done" : String(index + 1)));
      const main = el("span", "rows__main");
      main.appendChild(el("b", "", step.title));
      main.appendChild(el("span", "muted", step.fact));
      item.appendChild(main);
      item.appendChild(opener(step.page, `${step.title}: open ${PAGE_NAMES[step.page]}`));
      list.appendChild(item);
    });
  }

  function renderNeeds(needs) {
    const list = $("home-needs-list");
    list.replaceChildren();
    $("home-needs-note").textContent = needs.length
      ? "Only you, as an administrator, can do these."
      : "Nothing needs you right now.";
    milo("milo-needs", needs.length ? "thinking" : "clipboard");
    for (const need of needs) {
      const item = el("li", "rows__item");
      item.dataset.need = need.key;
      item.appendChild(el("span", "rows__main", need.text));
      item.appendChild(opener(need.page, `${need.text}: open ${PAGE_NAMES[need.page]}`));
      list.appendChild(item);
    }
  }

  // A view that cannot be read is null, never an empty answer: it neither ticks a step nor lists a need.
  async function read(path) {
    const result = await C().call("GET", path);
    if (result.status === 401) throw new Error("expired");
    return result.ok ? result.data : null;
  }

  async function renderHome() {
    const live = D.S.live;
    let views;
    try {
      views = await Promise.all([
        read("/tab/assistant/overview"),
        read("/tab/assistant/knowledge"),
        read("/tab/assistant/responses"),
        read("/tab/assistant/settings/tests"),
        read("/tab/assistant/suggestions?status=waiting"),
        read("/tab/assistant/models"),
        read("/tab/assistant/identity"),
      ]);
    } catch (_) {
      C().expired();
      return;
    }
    const [overview, knowledge, responses, tests, suggestions, models, identity] = views;
    if (overview) {
      C().status("");
      renderOverview(overview);
    } else {
      C().status("Could not load this view.", "error");
    }
    const state = window.InboxHomeState.compute({
      settings: live ? live.settings : null,
      cases: live ? live.golden_cases : [],
      voice: responses ? responses.voice : null,
      identity, knowledge, tests, suggestions, overview, models,
      chatwoot: D.S.chatwoot,
      now: Date.now(),
    });
    renderSetup(state);
    renderNeeds(state.needs);
  }

  D.define("home", {
    slices: [],
    async open() {
      await renderHome();
    },
  });
})();
