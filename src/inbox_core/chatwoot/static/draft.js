// The console's one draft: every setting an administrator can change while the service runs,
// kept as a draft copy of the running version across every page, with one bar (Check, the
// golden-set test, Publish, Discard, History) under all of them. Plain script, no dependencies,
// no innerHTML. Nothing reaches a visitor until "Publish" saves the draft as the next version,
// after the service's own checks. The server decides what an administrator may do; this only asks.
//
// Each page is its own file (page-*.js) that calls ``InboxDraft.define`` with the parts of the
// draft it edits. A control is one of two kinds, and the page says which in words:
//   - a draft control writes into the draft and is counted by the bar;
//   - an at-once control (a model route or key, approving, writing or removing an answer, a
//     request to the team) acts when pressed, sits in a card that says so, and never counts.
"use strict";

(() => {
  const PAGES = [
    ["home", "Home"],
    ["knowledge", "Knowledge"],
    ["assistant", "Assistant"],
    ["who", "Who answers"],
    ["channels", "Channels"],
    ["test", "Test"],
    ["models", "Models"],
  ];
  const MODES = ["off", "draft", "auto"];

  const S = {
    api: null,
    page: "home",
    root: null,
    live: null,
    draft: null,
    cases: [],
    added: new Set(),
    report: null,
    golden: null,
    versions: null,
    showHistory: false,
    restoring: null,
    // A publish or restore the service held for its golden-set test: { path, body, verb, run }.
    pending: null,
    note: "",
    busy: false,
    poll: 0,
    refusal: null,
    opened: new Set(),
    // What lives in Chatwoot and the secret store, read on its own: where the assistant answers,
    // which secrets are set. Typed secrets and inbox choices wait here until a publish sends them.
    chatwoot: null,
    secrets: {},
    // Ticked on Knowledge when suggested answers are turned on: the published privacy wording says
    // the team's replies reach the AI model provider. Sent with the publish; the service records it.
    suggestionsConfirmed: false,
    inboxes: {},
    slots: [],
    // Called each time a test run ends, so a page that shows its results can read them again.
    goldenDone: new Set(),
  };
  const registry = {};

  function define(key, spec) {
    registry[key] = spec;
  }

  // ---- small helpers -----------------------------------------------------------------

  function h(tag, props, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
      if (value === undefined || value === null || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "on") for (const [name, handler] of Object.entries(value)) node.addEventListener(name, handler);
      else if (key === "value") node.value = value;
      else if (value === true) node.setAttribute(key, "");
      else node.setAttribute(key, String(value));
    }
    for (const child of children.flat(Infinity)) {
      if (child === undefined || child === null || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  const clone = (value) => JSON.parse(JSON.stringify(value));
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const label = (value) => String(value || "").replace(/_/g, " ");
  const isTable = (value) => value && typeof value === "object" && !Array.isArray(value);
  // A topic is read by its words, with its code name small beside or beneath it.
  const topicLabel = (name) => {
    const text = label(name).trim();
    return text ? text.charAt(0).toUpperCase() + text.slice(1) : "";
  };
  const codeName = (name) => h("span", { class: "muted mono code-name" }, name);

  function get(path, from) {
    let at = from === undefined ? S.draft : from;
    for (const key of path) {
      if (!isTable(at) && !Array.isArray(at)) return undefined;
      at = at[key];
    }
    return at;
  }

  const blank = (value) =>
    value === undefined || value === null || value === "" ||
    (Array.isArray(value) && value.length === 0) ||
    (isTable(value) && Object.keys(value).length === 0);

  // Setting an empty value removes the key, so the service's own default applies, and an
  // emptied table goes with it: an empty [notifications.quiet_hours] would be refused.
  // ``keep`` stores an empty list as it is: the service defaults for events and regions would
  // otherwise apply while the screen shows none.
  function put(path, value, keep) {
    const chain = [S.draft];
    for (const key of path.slice(0, -1)) {
      const next = chain[chain.length - 1][key];
      if (next === null || typeof next !== "object") {
        if (blank(value) && !keep) return;
        chain[chain.length - 1][key] = {};
      }
      chain.push(chain[chain.length - 1][key]);
    }
    const last = path[path.length - 1];
    if (blank(value) && !keep) delete chain[chain.length - 1][last];
    else chain[chain.length - 1][last] = value;
    for (let i = path.length - 1; i >= 2; i -= 1) {
      const holder = chain[i];
      if (isTable(holder) && !Array.isArray(chain[i - 1]) && Object.keys(holder).length === 0) delete chain[i - 1][path[i - 1]];
    }
  }

  const languages = () => Object.keys(get(["triage", "languages"]) || {});
  const langName = (code) => (get(["triage", "languages", code]) || code);
  const categories = () => get(["triage", "categories"]) || [];
  const categoryNames = () => categories().map((c) => c.name);
  const dirty = () =>
    !same(S.draft, S.live.settings) || !same(S.cases, S.live.golden_cases) ||
    Object.keys(changedInboxes()).length > 0 || Object.keys(S.secrets).length > 0;

  // The inboxes whose answer-or-not the author changed from what Chatwoot has now.
  function changedInboxes() {
    const now = new Map(((S.chatwoot && S.chatwoot.inboxes) || []).map((row) => [String(row.id), row.on]));
    const changed = {};
    for (const [id, on] of Object.entries(S.inboxes)) if (now.get(id) !== on) changed[id] = on;
    return changed;
  }

  const chatwootReady = () => Boolean(S.chatwoot && S.chatwoot.available);
  const secretState = (name) => ((S.chatwoot && S.chatwoot.secrets) || []).find((row) => row.name === name);

  // An inbox is read by the name Chatwoot gives it, with its number small beside it.
  const inboxRow = (id) => ((S.chatwoot && S.chatwoot.inboxes) || []).find((row) => String(row.id) === String(id));
  const inboxName = (id) => {
    const row = inboxRow(id);
    return row && row.name ? row.name : "An inbox Chatwoot did not list";
  };
  const inboxLabel = (id) => h("span", { class: "rows__main" }, h("span", null, inboxName(id)), h("span", { class: "muted mono code-name" }, `Inbox ${id}`));

  let counter = 0;
  const uid = () => `set-${(counter += 1)}`;

  // ---- the page's own cards ---------------------------------------------------------------

  // A card whose controls write into the draft and count in the bar.
  function draftCard(title, note, ...children) {
    return h("section", { class: "card card--draft" },
      h("div", { class: "draft__head" }, h("h2", null, title), h("span", { class: "pill pill--draft" }, "In your draft")),
      note ? h("p", { class: "hint" }, note) : null,
      children);
  }

  // A fold whose open state survives a redraw of the draft.
  function fold(key, summary, ...children) {
    const open = S.opened.has(`fold:${key}`);
    const node = h("details", { class: "fold", open: open ? true : undefined }, h("summary", null, summary), children);
    node.addEventListener("toggle", () => {
      if (node.open) S.opened.add(`fold:${key}`); else S.opened.delete(`fold:${key}`);
    });
    return node;
  }

  // The parts of a page built from the draft are drawn into named places and redrawn together.
  function fill(root, places) {
    S.slots = [];
    if (!S.live) return;
    for (const [name, build] of Object.entries(places)) {
      const node = root.querySelector(`[data-slot="${name}"]`);
      if (node) S.slots.push({ node, build });
    }
    redraw();
  }

  function redraw() {
    for (const { node, build } of S.slots) node.replaceChildren(...[build()].flat(Infinity).filter(Boolean));
  }

  // ---- changed pages ------------------------------------------------------------------------

  function pageChanged(key) {
    const spec = registry[key];
    if (!spec || !S.live) return false;
    const slices = (spec.slices || []).some((path) => !same(get(path), get(path, S.live.settings)));
    return slices || Boolean(spec.changed && spec.changed());
  }

  const changedPages = () => PAGES.filter(([key]) => pageChanged(key)).map(([, name]) => name);

  // The ${VARIABLE} names the notification addresses read, each once, in order.
  function notificationVariables() {
    const found = [];
    for (const url of get(["notifications", "urls"]) || []) {
      for (const match of String(url).matchAll(/\$\{([A-Za-z_][A-Za-z0-9_]*)\}/g)) if (!found.includes(match[1])) found.push(match[1]);
    }
    return found;
  }

  // A secret is typed once into a masked field and sent with the publish; the page never shows
  // it again, only whether one is saved and its last four characters.
  function secretField(name, text, hint) {
    const id = uid();
    const state = secretState(name);
    const saved = state && state.set ? (state.last_four ? `Saved, ending ${state.last_four}.` : "Saved.") : "Not saved yet.";
    const wording = (typed) => (typed ? "Will be saved to the secret store when you publish. It is never shown again." : saved) + (hint ? ` ${hint}` : "");
    const note = h("p", { class: "hint" }, wording(Object.prototype.hasOwnProperty.call(S.secrets, name)));
    return h("div", { class: "field" },
      h("label", { for: id }, text),
      h("input", {
        id, type: "password", autocomplete: "off", maxlength: 2048, spellcheck: "false",
        disabled: !chatwootReady() ? true : undefined,
        placeholder: state && state.set ? "Type a new value to replace it" : "Type it once",
        on: {
          input: (event) => {
            if (event.target.value) S.secrets[name] = event.target.value; else delete S.secrets[name];
            note.textContent = wording(Object.prototype.hasOwnProperty.call(S.secrets, name));
            touched();
          },
        },
      }),
      note);
  }

  // ---- form fields: each writes its value into the draft as it is typed -----------------------

  function field(id, text, control, hint) {
    return h("div", { class: "field" }, h("label", { for: id }, text), control, hint ? h("p", { class: "hint" }, hint) : null);
  }

  function textField(path, text, options = {}) {
    const id = uid();
    const current = get(path);
    const props = {
      id,
      maxlength: options.max,
      spellcheck: options.spellcheck ? "true" : "false",
      value: current === undefined ? "" : current,
      on: { input: (event) => { put(path, event.target.value.trim() === "" ? "" : event.target.value); touched(); } },
    };
    const control = options.multiline
      ? h("textarea", { ...props, rows: options.rows || 3, value: undefined }, current || "")
      : h("input", { ...props, type: "text" });
    return field(id, text, control, options.hint);
  }

  function numberField(path, text, options = {}) {
    const id = uid();
    const current = get(path);
    const control = h("input", {
      id, type: "number", inputmode: "decimal", min: options.min, max: options.max, step: options.step || 1,
      value: current === undefined ? "" : current,
      on: {
        input: (event) => {
          const raw = event.target.value.trim();
          put(path, raw === "" ? "" : Number(raw));
          touched();
        },
      },
    });
    return field(id, text, control, options.hint);
  }

  function selectField(path, text, choices, options = {}) {
    const id = uid();
    const current = get(path);
    const control = h(
      "select",
      {
        id,
        on: { change: (event) => { put(path, event.target.value); touched(Boolean(options.redraw)); } },
      },
      options.blank ? h("option", { value: "", selected: current === undefined }, options.blank) : null,
      choices.map(([value, name]) => h("option", { value, selected: current === value }, name)),
    );
    return field(id, text, control, options.hint);
  }

  function checkField(path, text, hint) {
    const id = uid();
    return h(
      "div", { class: "field" },
      h("label", { class: "choice", for: id },
        h("input", {
          id, type: "checkbox", checked: Boolean(get(path)),
          on: { change: (event) => { put(path, event.target.checked ? true : ""); touched(); } },
        }),
        text),
      hint ? h("p", { class: "hint" }, hint) : null,
    );
  }

  // A list of strings, one per line.
  // ``redrawOnLeave`` redraws the page when the field is left, for a list the rest of the
  // page is built from (the secrets a notification address reads), never while typing.
  function listField(path, text, hint, keep, redrawOnLeave) {
    const id = uid();
    const current = get(path);
    const control = h("textarea", {
      id, rows: 3, spellcheck: "false",
      on: {
        input: (event) => {
          put(path, event.target.value.split("\n").map((line) => line.trim()).filter(Boolean), keep);
          touched();
        },
        change: () => { if (redrawOnLeave) touched(true); },
      },
    }, Array.isArray(current) ? current.join("\n") : "");
    return field(id, text, control, hint);
  }

  // One text per language, for a table such as [delivery.holding].
  function perLanguage(path, text, hint, options = {}) {
    const codes = [...new Set([...languages(), ...Object.keys(get(path) || {})])];
    return h(
      "fieldset", { class: "group" },
      h("legend", null, text),
      hint ? h("p", { class: "hint" }, hint) : null,
      codes.map((code) => textField([...path, code], `${langName(code)} (${code})`, { multiline: options.multiline !== false, rows: 2 })),
    );
  }

  // ---- what the host set ----------------------------------------------------------------------

  // The service lists only what the host set, so a missing key means no override.
  function hostOverrides() {
    const o = S.live.overrides || {};
    return { mode: o.mode || null, channels: o.channels || {}, inboxes: o.inboxes || {} };
  }

  function overrideNote() {
    const o = hostOverrides();
    const any = o.mode || Object.keys(o.channels).length || Object.keys(o.inboxes).length;
    const parts = [];
    if (o.mode) parts.push(`every channel: ${o.mode}`);
    for (const [kind, mode] of Object.entries(o.channels)) parts.push(`${kind}: ${mode}`);
    for (const [inbox, mode] of Object.entries(o.inboxes)) parts.push(`${inboxName(inbox)} (inbox ${inbox}): ${mode}`);
    return h("div", { class: "note", id: "settings-override" },
      h("strong", null, "Set by the host, read only"),
      h("p", null, any
        ? `The host overrides ${parts.join("; ")}. It wins over every mode here, and only the team that runs inbox-core can change it.`
        : "The host sets no override, so the modes in this version apply."));
  }

  // ---- the golden cases a draft carries -------------------------------------------------------

  function fitOf(id) {
    const fit = S.report && S.report.golden_fit;
    return fit ? fit.cases.find((entry) => entry.id === id) : undefined;
  }

  // The known questions, kept as [[smoke.questions]] (the form that holds up to three), and
  // read from the older single question as well. ``from`` is a settings table, the draft's by default.
  function smokeQuestions(from) {
    const smoke = get(["smoke"], from);
    if (!smoke) return [];
    const found = [];
    if (smoke.question !== undefined || smoke.answer_contains !== undefined) {
      found.push({ question: smoke.question || "", answer_contains: smoke.answer_contains || [] });
    }
    for (const entry of smoke.questions || []) found.push(entry);
    return found;
  }

  function writeQuestions(list) {
    put(["smoke"], list.length ? { questions: list } : "");
  }

  // What the draft does to the tests the running version holds: sorting tests by their id, and
  // answer checks by their place in the list.
  function testChanges() {
    const live = S.live;
    const was = new Map(live.golden_cases.map((c) => [c.id, c]));
    const now = new Map(S.cases.map((c) => [c.id, c]));
    let added = [...now.keys()].filter((id) => !was.has(id)).length;
    let removed = [...was.keys()].filter((id) => !now.has(id)).length;
    let changed = [...now.keys()].filter((id) => was.has(id) && !same(was.get(id), now.get(id))).length;
    const before = smokeQuestions(live.settings);
    const after = smokeQuestions();
    for (let i = 0; i < Math.max(before.length, after.length); i += 1) {
      if (i >= before.length) added += 1;
      else if (i >= after.length) removed += 1;
      else if (!same(before[i], after[i])) changed += 1;
    }
    return { added, changed, removed };
  }

  function testChangesView() {
    if (!S.live) return null;
    const { added, changed, removed } = testChanges();
    if (!added && !changed && !removed) return null;
    return h("p", { class: "note", id: "settings-tests-changed" },
      `Tests in this draft: ${added} added, ${changed} changed, ${removed} removed.`);
  }

  function uncovered(name) {
    const fit = S.report && S.report.golden_fit;
    return Boolean(fit && fit.uncovered.includes(name));
  }

  // ---- the review panel: checks, golden fit, the golden-set test, publish ----------------

  function problemsList(items) {
    return items && items.length ? h("ul", { class: "problems" }, items.map((p) => h("li", null, p))) : null;
  }

  function reportView() {
    const report = S.report;
    if (!report) return null;
    const fit = report.golden_fit;
    const badCases = fit ? fit.cases.filter((c) => c.problems.length) : [];
    return h("div", { class: "stack", id: "settings-report" },
      h("p", { class: report.passed ? "try__outcome" : "try__outcome status error" },
        report.passed ? "The code checks pass." : "A check failed. Fix it before publishing."),
      h("ul", { class: "rows" }, report.checks.map((check) => h("li", { class: "rows__item rows__item--stack" },
        h("span", { class: "rows__main" }, h("span", null, `${label(check.name)}: ${check.status}`), check.detail ? h("span", { class: "muted" }, check.detail) : null),
        problemsList(check.problems)))),
      report.widened && report.widened.length
        ? h("p", { class: "note note--warn" }, `This change lets the assistant answer more on its own (${report.widened.map(topicLabel).join(", ")}). ` +
          (report.golden_required ? "It is published only once the tests pass on it, so Publish runs them first." : ""))
        : null,
      fit
        ? h("div", { class: "note" + (badCases.length || fit.uncovered.length ? " note--warn" : "") },
          h("strong", null, "Tests against this draft"),
          h("p", null, badCases.length
            ? `${badCases.length} of ${fit.cases.length} tests do not fit the draft.`
            : `All ${fit.cases.length} tests fit the draft.`),
          badCases.map((c) => h("div", null, h("span", { class: "mono" }, c.id), problemsList(c.problems))),
          fit.uncovered.length ? h("p", null, `No test for: ${fit.uncovered.map(topicLabel).join(", ")}.`) : null,
          !fit.fits ? h("p", null, "The tests cannot run until each one fits.") : null)
        : null,
      goldenView());
  }

  function goldenView() {
    const run = S.golden;
    if (!run) return null;
    if (run.status !== "done") {
      return h("p", { class: "muted", role: "status" }, "The tests are running. They call the model for each test." +
        (S.pending && S.pending.run === run.id ? ` Nothing is ${S.pending.verb} yet: it is ${S.pending.verb} when the test passes, if you keep the console open.` : ""));
    }
    const check = run.check;
    return h("div", { class: "note" + (check && check.status === "failed" ? " note--warn" : "") },
      h("strong", null, `Test run: ${check ? check.status : "done"}`),
      check && check.detail ? h("p", null, check.detail) : null,
      check ? problemsList(check.problems) : null,
      S.golden.digest !== (S.report && S.report.digest) ? h("p", { class: "hint" }, "This result is for an earlier draft.") : null);
  }

  function refusalView() {
    if (!S.refusal) return null;
    const r = S.refusal;
    return h("div", { class: "note note--warn", role: "alert" },
      h("strong", null, r.error),
      r.changed && r.changed.length ? h("p", null, `Changed meanwhile: ${r.changed.join(", ")}.`) : null,
      problemsList(r.problems),
      r.stale ? h("button", { type: "button", on: { click: () => { S.refusal = null; load().then(() => drawAll()); } } }, "Discard my changes and load the newest") : null);
  }

  const dockPart = (id) => document.getElementById(id);

  function renderReview() {
    const box = dockPart("settings-review");
    if (!box) return;
    box.replaceChildren(...[refusalView(), testChangesView(), reportView()].filter(Boolean));
  }

  function renderBar() {
    const bar = dockPart("settings-bar");
    if (!bar || !S.live) return;
    const changed = dirty();
    const waiting = Boolean(S.pending);
    // A change that answers more is tested when it is published, so the optional test gives way.
    const required = Boolean(S.report && S.report.golden_required);
    const note = h("input", {
      type: "text", maxlength: 400, "aria-label": "Note for this version", placeholder: "Note for this version, such as what you changed and why", value: S.note,
      on: { input: (event) => { S.note = event.target.value; } },
    });
    const pages = changedPages();
    bar.replaceChildren(
      note,
      h("div", { class: "row" },
        h("button", { type: "button", disabled: !changed || S.busy || waiting, on: { click: () => check(false) } }, "Check"),
        required || waiting ? null
          : h("button", { type: "button", disabled: S.busy || Boolean(S.golden && S.golden.status === "running"), title: "Runs your tests through the model, which costs model calls. A change that lets the assistant answer more runs them when you publish.", on: { click: () => check(true) } }, "Run the tests"),
        h("button", { type: "button", class: "primary", disabled: !changed || S.busy || waiting, on: { click: publish } },
          waiting ? "Waiting for the tests" : required ? "Run the tests and publish" : "Publish"),
        h("button", { type: "button", disabled: !changed || S.busy, on: { click: discard } }, "Discard changes"),
        h("button", { type: "button", class: "link", "aria-expanded": String(S.showHistory), on: { click: toggleHistory } }, S.showHistory ? "Hide history" : "History"),
        h("span", { class: "muted", id: "settings-count" }, changed
          ? `Unpublished changes${pages.length ? ` on ${pages.join(", ")}` : ""}. Cards that say they take effect at once are not counted.`
          : "Nothing changed")));
  }

  function renderVersion() {
    const box = dockPart("settings-version");
    if (!box || !S.live) return;
    const live = S.live;
    box.replaceChildren(h("p", { class: "muted" },
      `Running version ${live.version}` + (live.newest > live.version ? ` (a newer version, ${live.newest}, could not be built)` : "") +
      (live.author ? `, saved by ${live.author}` : "") + (live.at ? ` on ${new Date(live.at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}` : "") +
      ". Edits you make are a draft: visitors see nothing new until you publish, and a published version runs from the next message, with no restart."));
  }

  function renderNav() {
    if (S.api && S.api.refreshNav) S.api.refreshNav();
  }

  // A typed change keeps focus where it is: only the parts that depend on the draft redraw.
  function touched(structural) {
    dropPending((verb) => verb === "restored"
      ? "You changed the draft, so nothing was restored. Restore the version again to test it."
      : "You changed the draft, so nothing was published. Publish again to test the new draft.");
    S.report = null;
    S.refusal = null;
    renderNav();
    renderBar();
    renderReview();
    if (structural) redraw();
  }

  // A held publish goes live only as the draft that was tested: an edit, discard or newer version ends it.
  function dropPending(say) {
    if (!S.pending) return;
    const { verb } = S.pending;
    S.pending = null;
    S.api.status(say(verb), "error");
  }

  function discard() {
    dropPending((verb) => `Nothing was ${verb}.`);
    S.draft = clone(S.live.settings);
    S.cases = clone(S.live.golden_cases);
    S.added = new Set();
    S.secrets = {};
    S.suggestionsConfirmed = false;
    S.inboxes = {};
    S.report = null;
    S.refusal = null;
    drawAll().then(() => S.api.status("Your changes are gone.", "ok"));
  }

  // ---- talking to the service ------------------------------------------------------------------

  async function send(method, path, body) {
    S.busy = true;
    renderBar();
    try {
      const result = await S.api.call(method, path, body);
      if (result.status === 401) { S.api.expired(true); return null; }
      return result;
    } finally {
      S.busy = false;
      renderBar();
    }
  }

  const payload = () => ({ settings: clone(S.draft), golden_cases: clone(S.cases), secrets: { ...S.secrets }, suggestions_confirmed: S.suggestionsConfirmed });

  async function check(withGolden) {
    S.refusal = null;
    const result = await send("POST", "/tab/assistant/settings/check", { ...payload(), golden: withGolden });
    if (!result) return;
    if (result.status === 409 && result.data && result.data.golden_run) {
      S.golden = result.data.golden_run;
      S.api.status("A test run is already going.", "error");
      pollGolden();
      renderReview();
      return;
    }
    if (!result.ok) { S.api.status((result.data && result.data.error) || `Could not check (HTTP ${result.status}).`, "error"); return; }
    S.report = result.data;
    S.golden = result.data.golden_run || null;
    S.api.status(result.data.passed ? "The code checks pass." : "A check failed.", result.data.passed ? "ok" : "error");
    renderReview();
    redraw();
    renderBar();
    if (S.golden && S.golden.status === "running") pollGolden();
  }

  function pollGolden() {
    const ticket = (S.poll += 1);
    const step = async () => {
      if (ticket !== S.poll || !S.golden) return;
      const result = await S.api.call("GET", `/tab/assistant/settings/golden/${encodeURIComponent(S.golden.id)}`);
      if (ticket !== S.poll) return;
      if (result.status === 401) { S.api.expired(); return; }
      if (result.status === 404) {
        S.golden = null;
        dropPending((verb) => `The test run is gone, so nothing was ${verb}.`);
        renderReview();
        renderBar();
        return;
      }
      if (result.ok) {
        S.golden = result.data;
        renderReview();
        if (result.data.status === "done") {
          renderBar();
          for (const read of S.goldenDone) read();
          await finishPending();
          return;
        }
      }
      setTimeout(step, 2000);
    };
    setTimeout(step, 1500);
  }

  async function publish() {
    await write("/tab/assistant/settings/publish", { ...payload(), assistant_inboxes: changedInboxes(), base: S.live.version, note: S.note }, "published");
  }

  async function restore(version) {
    S.restoring = null;
    await write("/tab/assistant/settings/restore", { version, base: S.live.version, note: S.note }, "restored");
  }

  async function write(path, body, verb) {
    S.refusal = null;
    const result = await send("POST", path, body);
    if (!result) return;
    await afterWrite(result, { path, body, verb });
  }

  // Once the held publish's test is done: a pass sends the same publish again, which the
  // service now saves; a failure publishes nothing.
  async function finishPending() {
    const pending = S.pending;
    if (!pending || !S.golden || S.golden.id !== pending.run) return;
    S.pending = null;
    const check = S.golden.check;
    if (!check || check.status !== "passed") {
      S.api.status(`The tests did not pass, so nothing was ${pending.verb}.`, "error");
      renderBar();
      return;
    }
    await write(pending.path, pending.body, pending.verb);
  }

  async function afterWrite(result, sent) {
    const data = result.data || {};
    if (result.status === 202 && data.held) {
      S.pending = { ...sent, run: data.golden_run.id };
      S.report = { ...data.report, digest: data.golden_run.digest };
      S.golden = data.golden_run;
      S.api.status(`Nothing is ${sent.verb} yet. This change lets the assistant answer more, so the tests run first.`, "ok");
      renderReview();
      redraw();
      renderBar();
      if (S.golden.status === "done") await finishPending(); else pollGolden();
      return;
    }
    if (result.ok) {
      S.note = "";
      S.report = null;
      S.golden = null;
      await load();
      await drawAll();
      S.api.status(`Version ${data.version} is ${sent.verb} and ${data.running ? "running now" : "will run from the next message"}.`, "ok");
      return;
    }
    S.report = null;
    // A 409 is a newer version, unless it names the test run of another draft that holds the publish.
    const busy = result.status === 409 && data.golden_run ? data.golden_run : null;
    S.refusal = { error: data.error || `That did not work (HTTP ${result.status}).`, changed: data.changed, problems: data.problems, stale: result.status === 409 && !busy };
    if (data.checks) S.report = { passed: Boolean(data.passed), widened: data.widened || [], golden_required: Boolean(data.golden_required), checks: data.checks, golden_fit: data.golden_fit || null, digest: data.digest };
    if (busy) { S.golden = busy; pollGolden(); }
    S.api.status(S.refusal.error, "error");
    renderReview();
    redraw();
    renderBar();
  }

  // ---- history ------------------------------------------------------------------------------

  async function loadVersions() {
    const result = await S.api.call("GET", "/tab/assistant/settings/versions");
    if (result.status === 401) { S.api.expired(); return; }
    S.versions = result.ok ? result.data.versions : [];
  }

  async function toggleHistory() {
    S.showHistory = !S.showHistory;
    if (S.showHistory) await loadVersions();
    renderHistory();
    renderBar();
  }

  function renderHistory() {
    const box = dockPart("settings-history");
    if (!box) return;
    if (!S.showHistory) { box.replaceChildren(); return; }
    const versions = S.versions || [];
    box.replaceChildren(h("section", { class: "card" },
      h("h2", null, "Versions"),
      h("p", { class: "hint" }, "Restoring publishes an earlier version again as a new one, with its tests."),
      h("ul", { class: "rows" }, versions.map((v) => h("li", { class: "rows__item" },
        h("span", { class: "rows__main" },
          h("span", null, `Version ${v.version}${v.version === S.live.version ? ", running" : ""}`),
          h("span", { class: "muted" }, `${v.author || "unknown"}, ${v.at ? new Date(v.at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : ""}${v.note ? `: ${v.note}` : ""}`),
          v.changed && v.changed.length ? h("span", { class: "muted" }, `Changed: ${v.changed.slice(0, 6).join(", ")}${v.changed.length > 6 ? ", ..." : ""}`) : null),
        v.version === S.live.version ? null
          : S.restoring === v.version
            ? h("span", { class: "row" },
              h("button", { type: "button", class: "primary", disabled: S.busy, on: { click: () => restore(v.version) } }, `Restore version ${v.version}${dirty() ? " and drop my changes" : ""}`),
              h("button", { type: "button", on: { click: () => { S.restoring = null; renderHistory(); } } }, "Cancel"))
            : h("button", { type: "button", class: "link", "aria-label": `Restore version ${v.version}`, on: { click: () => { S.restoring = v.version; renderHistory(); } } }, "Restore"))))));
  }

  // ---- entering a page ---------------------------------------------------------------------------

  function drawDock() {
    renderVersion();
    renderHistory();
    renderReview();
    renderBar();
    renderNav();
  }

  // The dock first, then the page the person is on; the draft and its bar are the same on every page.
  async function drawAll() {
    drawDock();
    await drawPage();
  }

  // A page's own reads finish after it is drawn, and a read clears the status line, so a message
  // about a publish or a discard is set only once the page has settled.
  async function drawPage() {
    const spec = registry[S.page];
    S.slots = [];
    if (spec && S.root) await spec.open(S.root);
  }

  async function load() {
    const result = await S.api.call("GET", "/tab/assistant/settings");
    if (result.status === 401) { S.api.expired(); return false; }
    S.loadError = "";
    if (!result.ok) {
      S.loadError = (result.data && result.data.error) || `Could not load the settings (HTTP ${result.status}).`;
      S.api.status(S.loadError, "error");
      return false;
    }
    S.live = result.data;
    S.draft = clone(result.data.settings);
    S.cases = clone(result.data.golden_cases || []);
    S.added = new Set();
    S.secrets = {};
    S.suggestionsConfirmed = false;
    S.inboxes = {};
    S.report = null;
    S.refusal = null;
    S.pending = null;
    await loadChatwoot();
    if (S.showHistory) await loadVersions();
    return true;
  }

  async function loadChatwoot() {
    const result = await S.api.call("GET", "/tab/assistant/settings/chatwoot");
    if (result.status === 401) { S.api.signOut("Your session ended. Sign in again."); return; }
    S.chatwoot = result.ok ? result.data : { available: false, problem: "The Chatwoot side could not be read.", bot: null, inboxes: [], secrets: [] };
  }

  function resumeGolden() {
    if (S.golden && S.golden.status === "running") pollGolden();
  }

  // Opened each time a page is chosen: a draft in progress, or a publish held for its
  // golden-set test, is kept across pages only while the running version is the one it was made from.
  async function enter(key, api, root) {
    S.api = api;
    S.page = key;
    S.root = root;
    S.poll += 1;
    let away = "";
    if (S.live && S.draft) {
      const result = await api.call("GET", "/tab/assistant/settings");
      if (result.ok && result.data.version === S.live.version) {
        S.live = result.data;
      } else if (result.ok) {
        const held = S.pending;
        const lost = dirty() || held;
        await load();
        if (lost) {
          away = `Version ${result.data.version} went live while you were away, so ` +
            (held ? `nothing you were waiting on was ${held.verb}.` : "your unpublished changes were dropped.");
        }
      } else {
        await load();
      }
    } else {
      await load();
    }
    if (S.live) await drawAll();
    else {
      await drawPage();
      // The page's own reads clear the status line, so the reason its draft cards are missing is set after them.
      if (S.loadError) api.status(S.loadError, "error");
    }
    if (away && S.live) api.status(away, "error");
    resumeGolden();
  }

  window.InboxDraft = {
    PAGES, MODES, S, define, enter, pageChanged, changedPages, redraw, fill, drawAll, draftCard, fold,
    h, clone, same, label, isTable, topicLabel, codeName, get, put, blank, languages, langName, categories, categoryNames,
    chatwootReady, secretState, inboxRow, inboxName, inboxLabel, changedInboxes, notificationVariables,
    uid, field, textField, numberField, selectField, checkField, listField, perLanguage, secretField,
    hostOverrides, overrideNote, fitOf, uncovered, problemsList, touched,
    smokeQuestions, writeQuestions, check, dirty,
    onGoldenDone: (read) => { S.goldenDone.add(read); },
  };
})();
