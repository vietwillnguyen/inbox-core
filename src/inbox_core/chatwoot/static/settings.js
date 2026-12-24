// The console's Settings view: create, change and remove every client setting while the
// service runs, with each category's golden test cases beside it. Plain script, no
// dependencies, no innerHTML. It edits a draft copy of the running version; nothing reaches a
// visitor until "Publish" saves it as the next version, after the service's own checks.
// The server decides what an administrator may do; this view only asks for it.
"use strict";

(() => {
  const SECTIONS = [
    ["organisation", "Organisation"],
    ["assistant", "Assistant"],
    ["categories", "Categories"],
    ["languages", "Languages"],
    ["money", "Money"],
    ["tone", "Tone"],
    ["fixed", "Fixed replies"],
    ["delivery", "Delivery"],
    ["channels", "Channels"],
    ["knowledge", "Knowledge"],
    ["history", "History reading"],
    ["notifications", "Notifications"],
    ["known", "Known questions"],
    ["quick", "Quick replies"],
  ];
  const WHO = [
    ["assistant", "The assistant answers"],
    ["needs_admin", "A person answers (administrator)"],
    ["needs_executive", "A person answers (executive)"],
    ["skip", "Ignored: not written by a person"],
  ];
  const MODES = ["off", "draft", "auto"];
  const CHANNEL_KINDS = [
    ["web_widget", "Website chat"],
    ["messenger", "Messenger"],
    ["instagram", "Instagram"],
    ["whatsapp", "WhatsApp"],
    ["email", "Email"],
    ["zalo", "Zalo"],
  ];
  const PRICES = [
    ["always_hand_off", "Always hand to a person"],
    ["published_prices_only", "Answer published prices only"],
    ["draft_for_approval", "Draft an answer for a person to approve"],
  ];
  // The signals a case expects; with the category and language they decide its tier in code.
  const FLAGS = [
    ["expected_asks_for_human", "asks for a person"],
    ["expected_mentions_money", "mentions money or a commitment"],
    ["expected_asks_listed_price", "asks a listed price"],
    ["expected_asks_published_money", "asks about a published money topic"],
    ["expected_says_unhelpful", "says the last answer did not help"],
    ["expected_repeats_question", "repeats an earlier question"],
  ];
  const TIERS = ["auto_answer", "needs_admin", "needs_executive", "skip"];
  const SOURCE_FIELDS = {
    website: ["url", "include", "exclude", "exclude_sections", "link_to_source"],
    google_drive: ["folder", "include", "exclude", "exclude_sections", "link_to_source"],
    markdown: ["path"],
    instagram: [
      "account_id", "max_posts", "model", "general_posts", "past_events", "date_order",
      "keep_words", "include", "exclude", "link_to_source",
    ],
  };
  const LIST_SOURCE_FIELDS = ["include", "exclude", "exclude_sections", "keep_words"];
  const NUMBER_SOURCE_FIELDS = ["max_posts"];
  const EVENTS = [["hand_off", "Hand-offs"], ["draft_held", "Held drafts"], ["reminder", "Reminders"]];
  const MAX_QUESTIONS = 3;
  const MAX_TONE = 400;

  const S = {
    api: null,
    root: null,
    live: null,
    draft: null,
    cases: [],
    added: new Set(),
    section: "organisation",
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
    inboxes: {},
  };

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
    for (const child of children.flat()) {
      if (child === undefined || child === null || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  const clone = (value) => JSON.parse(JSON.stringify(value));
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const label = (value) => String(value || "").replace(/_/g, " ");
  const isTable = (value) => value && typeof value === "object" && !Array.isArray(value);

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

  function sectionChanged(key) {
    const slices = {
      organisation: [["organisation"]],
      assistant: [["agent"]],
      categories: [["triage", "categories"]],
      languages: [
        ["triage", "languages"], ["triage", "confidence_threshold"], ["triage", "fallback_category"],
        ["delivery", "auto_languages"], ["delivery", "approval_categories"],
      ],
      money: [["triage", "prices"], ["triage", "published_money_topics"]],
      tone: [["voice"]],
      fixed: [
        ["templates"],
        ["delivery", "holding"], ["delivery", "still_waiting"], ["delivery", "identity"],
        ["delivery", "disclosure"], ["delivery", "disclosure_after_hours"], ["delivery", "links_label"],
        ["delivery", "show_sources"], ["delivery", "reengage_after_hours"],
      ],
      delivery: [
        ["delivery", "mode"], ["delivery", "daily_send_cap"], ["delivery", "per_sender_daily_cap"],
        ["delivery", "max_bot_replies_per_conversation"], ["delivery", "timezone"],
      ],
      channels: [["delivery", "channels"], ["delivery", "inboxes"]],
      knowledge: [["knowledge"]],
      history: [["history"]],
      notifications: [["notifications"]],
      known: [["smoke"]],
      quick: [["quick_replies"]],
    };
    const changed = (slices[key] || []).some((path) => !same(get(path), get(path, S.live.settings)));
    if (key === "assistant" && Object.keys(changedInboxes()).length) return true;
    const typed = Object.keys(S.secrets);
    if (key === "history" && typed.includes("CHATWOOT_HISTORY_TOKEN")) return true;
    if (key === "notifications" && typed.some((name) => notificationVariables().includes(name))) return true;
    return key === "categories" ? changed || !same(S.cases, S.live.golden_cases) : changed;
  }

  // ---- form fields: each writes its value into the draft as it is typed -----------------------

  function field(id, text, control, hint) {
    return h("div", { class: "field" }, h("label", { for: id }, text), control, hint ? h("p", { class: "hint" }, hint) : null);
  }

  let counter = 0;
  const uid = () => `set-${(counter += 1)}`;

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
  // ``redrawOnLeave`` redraws the section when the field is left, for a list the rest of the
  // section is built from (the secrets a notification address reads), never while typing.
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
      codes.map((code) => textField([...path, code], `${code}`, { multiline: options.multiline !== false, rows: 2 })),
    );
  }

  // ---- the sections ---------------------------------------------------------------------------

  function organisation() {
    return [
      h("h2", null, "Organisation"),
      textField(["organisation", "name"], "Name", { max: 120 }),
      textField(["organisation", "summary"], "What it is, in one phrase", { multiline: true }),
    ];
  }

  function assistant() {
    const rows = (S.chatwoot && S.chatwoot.inboxes) || [];
    const note = chatwootReady()
      ? "Publishing renames Chatwoot's one assistant bot in place; it never makes a second."
      : (S.chatwoot && S.chatwoot.problem) || "The name changes what {agent} says in answers; Chatwoot's own bot keeps the name and icon in the client's file.";
    return [
      h("h2", null, "Assistant"),
      textField(["agent", "name"], "Name", { max: 40, hint: "Visitors see it on every answer. A line such as the AI disclosure can say {agent} for it." }),
      selectField(["agent", "icon"], "Icon", ["heart", "star", "leaf", "sun"].map((i) => [i, i]), { blank: "None", hint: chatwootReady() ? "None removes the bot's icon in Chatwoot." : undefined }),
      h("p", { class: "hint" }, note),
      h("h3", null, "Where the assistant answers"),
      h("p", { class: "hint" }, "Turning an inbox off detaches the bot in Chatwoot, so nobody is answered there until a person is. It happens when you publish."),
      rows.length
        ? h("ul", { class: "rows" }, rows.map((row) => {
          const on = Object.prototype.hasOwnProperty.call(S.inboxes, String(row.id)) ? S.inboxes[String(row.id)] : row.on;
          return h("li", { class: "rows__item" },
            h("span", { class: "rows__main" }, h("span", null, row.name || `Inbox ${row.id}`), h("span", { class: "muted mono" }, `Inbox ${row.id}`)),
            h("label", { class: "choice" }, h("input", {
              type: "checkbox", checked: on, "aria-label": `Assistant answers ${row.name || `inbox ${row.id}`}`,
              on: { change: (event) => { S.inboxes[String(row.id)] = event.target.checked; touched(true); } },
            }), on ? "Assistant answers" : "Assistant off"));
        }))
        : h("p", { class: "hint" }, chatwootReady() ? "This account has no inbox yet." : "The inboxes are not shown while the host's step broker is out of reach."),
    ];
  }

  function whoOf(rule) {
    if (rule.auto_answer) return "assistant";
    return rule.escalates_to || "needs_admin";
  }

  function setWho(rule, who) {
    if (who === "assistant") {
      rule.auto_answer = true;
      delete rule.escalates_to;
    } else {
      delete rule.auto_answer;
      if (who === "needs_admin") delete rule.escalates_to;
      else rule.escalates_to = who;
    }
  }

  function defaultTier(name) {
    const rule = categories().find((c) => c.name === name);
    if (!rule) return "needs_admin";
    return rule.auto_answer ? "auto_answer" : rule.escalates_to || "needs_admin";
  }

  function fitOf(id) {
    const fit = S.report && S.report.golden_fit;
    return fit ? fit.cases.find((entry) => entry.id === id) : undefined;
  }

  function uncovered(name) {
    const fit = S.report && S.report.golden_fit;
    return Boolean(fit && fit.uncovered.includes(name));
  }

  function caseId(category, language) {
    const taken = new Set(S.cases.map((c) => c.id));
    for (let n = 1; ; n += 1) {
      const id = `${category}-${language}-${n}`;
      if (!taken.has(id)) return id;
    }
  }

  function caseCard(entry) {
    const id = uid();
    const fit = fitOf(entry.id);
    const edit = (change) => { change(); touched(); };
    const lists = (key, text) => {
      const box = uid();
      return field(box, text, h("textarea", {
        id: box, rows: 2,
        on: {
          input: (event) => edit(() => {
            const values = event.target.value.split("\n").map((line) => line.trim()).filter(Boolean);
            if (values.length) entry[key] = values; else delete entry[key];
          }),
        },
      }, (entry[key] || []).join("\n")), "One per line.");
    };
    return h(
      "li", { class: "case" + (fit && fit.problems.length ? " case--problem" : "") },
      h("div", { class: "case__head" },
        h("span", { class: "mono" }, entry.id),
        fit && !fit.problems.length ? h("span", { class: "pill pill--code" }, `fits: ${label(fit.tier)}`) : null,
        h("button", { type: "button", class: "link", "aria-label": `Remove test case ${entry.id}`, on: { click: () => { S.cases = S.cases.filter((c) => c !== entry); touched(true); } } }, "Remove")),
      fit && fit.problems.length ? h("ul", { class: "problems" }, fit.problems.map((p) => h("li", null, p))) : null,
      h("div", { class: "grid2" },
        field(`${id}-l`, "Language", h("select", { id: `${id}-l`, on: { change: (event) => edit(() => { entry.language = event.target.value; }) } },
          [...new Set([...languages(), entry.language])].map((code) => h("option", { value: code, selected: code === entry.language }, code)))),
        field(`${id}-t`, "Expected to end as", h("select", { id: `${id}-t`, on: { change: (event) => edit(() => { entry.expected_tier = event.target.value; }) } },
          TIERS.map((tier) => h("option", { value: tier, selected: tier === entry.expected_tier }, label(tier)))))),
      field(`${id}-x`, "A message a visitor might send", h("textarea", {
        id: `${id}-x`, rows: 2, maxlength: 2000, on: { input: (event) => edit(() => { entry.text = event.target.value; }) },
      }, entry.text || "")),
      h("fieldset", { class: "group" },
        h("legend", null, "What the message does"),
        FLAGS.map(([key, text]) => h("label", { class: "choice" }, h("input", {
          type: "checkbox", checked: Boolean(entry[key]),
          on: { change: (event) => edit(() => { if (event.target.checked) entry[key] = true; else delete entry[key]; }) },
        }), text))),
      lists("must_mention", "The answer must mention"),
      lists("must_not_answer", "The answer must not say"),
    );
  }

  function categoryCard(rule) {
    const cases = S.cases.filter((c) => c.expected_category === rule.name);
    const isFallback = get(["triage", "fallback_category"]) === rule.name;
    const open = S.opened.has(rule.name);
    const id = uid();
    return h(
      "li", { class: "category" },
      h("div", { class: "category__head" },
        S.added.has(rule.name)
          ? h("input", {
            type: "text", maxlength: 40, spellcheck: "false", "aria-label": "Category name", value: rule.name, class: "mono",
            on: { change: (event) => renameCategory(rule, event.target.value.trim()) },
          })
          : h("span", { class: "mono" }, rule.name),
        isFallback ? h("span", { class: "pill" }, "used when unsure") : null,
        uncovered(rule.name) ? h("span", { class: "pill pill--warn" }, "no test case") : null,
        h("button", {
          type: "button", class: "link", disabled: isFallback,
          title: isFallback ? "Used when the assistant is unsure; choose another under Languages first" : undefined,
          "aria-label": `Remove category ${rule.name}`,
          on: { click: () => removeCategory(rule) },
        }, "Remove")),
      field(`${id}-w`, "Who answers", h("select", { id: `${id}-w`, on: { change: (event) => { setWho(rule, event.target.value); touched(true); } } },
        WHO.map(([value, name]) => h("option", { value, selected: whoOf(rule) === value }, name)))),
      field(`${id}-d`, "What it covers", h("textarea", {
        id: `${id}-d`, rows: 2, on: { input: (event) => { rule.description = event.target.value; touched(); } },
      }, rule.description || ""), "The model picks one category for each message from these descriptions."),
      h("div", { class: "cases" },
        h("button", {
          type: "button", class: "link", "aria-expanded": String(open),
          on: { click: () => { if (open) S.opened.delete(rule.name); else S.opened.add(rule.name); renderSection(); } },
        }, `${open ? "Hide" : "Show"} golden test cases (${cases.length})`),
        open ? [
          h("p", { class: "hint" }, "Messages this category should catch. The golden-set test replays them against the draft, and must pass before a change that lets the assistant answer more is published."),
          h("ul", { class: "rows" }, cases.map(caseCard)),
          h("div", { class: "row" }, h("button", { type: "button", on: { click: () => addCase(rule.name) } }, "Add a test case")),
        ] : null),
    );
  }

  function addCase(category) {
    const language = languages()[0] || "en";
    S.cases.push({ id: caseId(category, language), language, text: "", expected_category: category, expected_tier: defaultTier(category) });
    S.opened.add(category);
    touched(true);
  }

  function renameCategory(rule, name) {
    if (!name || name === rule.name) return;
    S.added.delete(rule.name);
    S.added.add(name);
    for (const entry of S.cases) if (entry.expected_category === rule.name) entry.expected_category = name;
    rule.name = name;
    touched(true);
  }

  function removeCategory(rule) {
    put(["triage", "categories"], categories().filter((c) => c !== rule));
    S.added.delete(rule.name);
    const templates = get(["templates"]);
    if (templates && templates[rule.name]) put(["templates", rule.name], "");
    const approval = get(["delivery", "approval_categories"]);
    if (Array.isArray(approval)) put(["delivery", "approval_categories"], approval.filter((n) => n !== rule.name));
    touched(true);
  }

  function categoriesSection() {
    const names = new Set(categoryNames());
    const orphans = S.cases.filter((c) => !names.has(c.expected_category));
    return [
      h("h2", null, "Categories"),
      h("p", { class: "hint" }, "The model picks one of these for each message; code decides who answers from this table. Each category keeps its golden test cases with it."),
      S.report && S.report.golden_fit && S.report.golden_fit.uncovered.length
        ? h("p", { class: "note note--warn" }, `Categories with no golden test case: ${S.report.golden_fit.uncovered.join(", ")}.`)
        : null,
      h("ul", { class: "rows rows--cards" }, categories().map(categoryCard)),
      orphans.length
        ? h("div", { class: "note note--warn" },
          h("p", null, "These test cases name a category that no longer exists. Remove them, or add the category back."),
          h("ul", { class: "rows" }, orphans.map(caseCard)))
        : null,
      h("div", { class: "row" }, h("button", {
        type: "button",
        on: {
          click: () => {
            let n = 1;
            while (names.has(`category_${n}`)) n += 1;
            const name = `category_${n}`;
            categories().push({ name, description: "" });
            S.added.add(name);
            touched(true);
          },
        },
      }, "Add a category")),
    ];
  }

  // Every setting that is keyed by a language goes with it, or the next check refuses the draft.
  function removeLanguage(code) {
    put(["triage", "languages", code], "");
    const auto = get(["delivery", "auto_languages"]);
    if (Array.isArray(auto)) put(["delivery", "auto_languages"], auto.filter((c) => c !== code));
    for (const name of ["holding", "still_waiting", "identity", "disclosure", "links_label"]) put(["delivery", name, code], "");
    put(["voice", "languages", code], "");
    for (const category of Object.keys(get(["templates"]) || {})) put(["templates", category, code], "");
    touched(true);
  }

  function languagesSection() {
    const codes = languages();
    const table = get(["triage", "languages"]) || {};
    const approval = get(["delivery", "approval_categories"]) || [];
    const auto = get(["delivery", "auto_languages"]) || [];
    const toggle = (path, current, value, on) => {
      const set = new Set(current);
      if (on) set.add(value); else set.delete(value);
      put(path, [...set]);
      touched();
    };
    return [
      h("h2", null, "Languages"),
      h("p", { class: "hint" }, "The first language is the default."),
      h("ul", { class: "rows" }, codes.map((code) => h(
        "li", { class: "rows__item" },
        h("span", { class: "mono" }, code),
        h("input", {
          type: "text", maxlength: 40, "aria-label": `Name of ${code}`, value: table[code],
          on: { input: (event) => { table[code] = event.target.value; touched(); } },
        }),
        h("label", { class: "choice" }, h("input", {
          type: "checkbox", checked: auto.includes(code),
          on: { change: (event) => toggle(["delivery", "auto_languages"], auto, code, event.target.checked) },
        }), "answers on its own"),
        h("button", { type: "button", class: "link", disabled: codes.length === 1, "aria-label": `Remove language ${code}`, on: { click: () => removeLanguage(code) } }, "Remove"))),
      ),
      h("form", {
        class: "row", on: {
          submit: (event) => {
            event.preventDefault();
            const code = event.target.elements.code.value.trim();
            const name = event.target.elements.name.value.trim();
            if (!code || !name) return;
            put(["triage", "languages", code], name);
            touched(true);
          },
        },
      },
      h("input", { name: "code", type: "text", maxlength: 12, placeholder: "code, such as fr", "aria-label": "New language code" }),
      h("input", { name: "name", type: "text", maxlength: 40, placeholder: "name, such as French", "aria-label": "New language name" }),
      h("button", { type: "submit" }, "Add a language")),
      numberField(["triage", "confidence_threshold"], "Confidence needed", { min: 0, max: 1, step: 0.05, hint: "Below this, the assistant hands the message to a person. Empty uses the service's own default." }),
      selectField(["triage", "fallback_category"], "When unsure, use", categoryNames().map((n) => [n, n])),
      h("fieldset", { class: "group" },
        h("legend", null, "Categories whose answer waits for approval"),
        h("p", { class: "hint" }, "Even where the assistant answers on its own, these are held as drafts."),
        categoryNames().map((name) => h("label", { class: "choice" }, h("input", {
          type: "checkbox", checked: approval.includes(name),
          on: { change: (event) => toggle(["delivery", "approval_categories"], approval, name, event.target.checked) },
        }), name))),
    ];
  }

  function money() {
    return [
      h("h2", null, "Money"),
      selectField(["triage", "prices"], "Price questions", PRICES),
      listField(["triage", "published_money_topics"], "Published money topics", "One per line. Refunds, discounts and disputes always go to a person."),
    ];
  }

  function voiceFields(prefix, inherit) {
    const choice = (name, text, values) => selectField([...prefix, name], text, values.map((v) => [v, v.replace("_", " ")]), { blank: inherit });
    return [
      textField([...prefix, "tone"], "Tone, in your own words", { multiline: true, max: MAX_TONE, hint: `Such as "cheerful and down to earth, short sentences". At most ${MAX_TONE} characters.` }),
      h("div", { class: "grid2" },
        choice("formality", "Formality", ["casual", "neutral", "formal"]),
        choice("warmth", "Warmth", ["reserved", "warm", "very_warm"]),
        choice("emoji", "Emoji", ["none", "few", "many"]),
        textField([...prefix, "sign_off"], "Sign-off", { max: 60 })),
    ];
  }

  function tone() {
    return [
      h("h2", null, "Tone"),
      voiceFields(["voice"], "Not set"),
      h("h3", null, "By language"),
      h("p", { class: "hint" }, "A language inherits whatever it leaves empty."),
      languages().map((code) => {
        const key = `voice:${code}`;
        const open = S.opened.has(key) || Boolean(get(["voice", "languages", code]));
        return h("div", { class: "cases" },
          h("button", {
            type: "button", class: "link", "aria-expanded": String(open),
            on: { click: () => { if (S.opened.has(key)) S.opened.delete(key); else S.opened.add(key); renderSection(); } },
          }, `${code}${open ? "" : ": inherits all five"}`),
          open ? voiceFields(["voice", "languages", code], "Inherit") : null);
      }),
    ];
  }

  function fixed() {
    const templates = get(["templates"]) || {};
    const list = [];
    for (const [category, byLanguage] of Object.entries(templates)) {
      for (const language of Object.keys(byLanguage)) list.push([category, language]);
    }
    return [
      h("h2", null, "Fixed replies"),
      h("p", { class: "hint" }, "Sent as written, with no model. inbox-core's checks still apply to them."),
      h("h3", null, "Answers by category"),
      h("ul", { class: "rows" }, list.map(([category, language]) => h(
        "li", { class: "rows__item rows__item--stack" },
        h("span", { class: "mono" }, `${category} (${language})`),
        textField(["templates", category, language], "Text", { multiline: true, rows: 3 }),
        h("button", { type: "button", class: "link", "aria-label": `Remove the ${language} answer for ${category}`, on: { click: () => { put(["templates", category, language], ""); touched(true); } } }, "Remove")))),
      h("form", {
        class: "row", on: {
          submit: (event) => {
            event.preventDefault();
            const category = event.target.elements.category.value;
            const language = event.target.elements.language.value;
            if (!category || !language) return;
            if (get(["templates", category, language]) === undefined) {
              // Empty on purpose: the code check refuses it until it is written, so no placeholder reaches a visitor.
              if (!isTable(S.draft.templates)) S.draft.templates = {};
              if (!isTable(S.draft.templates[category])) S.draft.templates[category] = {};
              S.draft.templates[category][language] = "";
            }
            touched(true);
          },
        },
      },
      h("select", { name: "category", "aria-label": "Category" }, categoryNames().map((n) => h("option", { value: n }, n))),
      h("select", { name: "language", "aria-label": "Language" }, languages().map((n) => h("option", { value: n }, n))),
      h("button", { type: "submit" }, "Add an answer")),
      h("h3", null, "Messages around an answer"),
      perLanguage(["delivery", "holding"], "Holding message", "Sent when a person will reply."),
      perLanguage(["delivery", "still_waiting"], "Still waiting", "Replaces the built-in note when a visitor writes again after a hand-off nobody answered."),
      perLanguage(["delivery", "identity"], "Are you a bot?", "The answer to that question. Empty uses the built-in one."),
      perLanguage(["delivery", "disclosure"], "AI disclosure line", "Starts the first automatic reply. The default language's is required once any is set."),
      perLanguage(["delivery", "links_label"], "Words before public links", "", { multiline: false }),
      numberField(["delivery", "disclosure_after_hours"], "Disclose again after this many hours", { min: 0 }),
      numberField(["delivery", "reengage_after_hours"], "Step back in after this many hours of silence", { min: 0, hint: "0 is off." }),
      checkField(["delivery", "show_sources"], "End a grounded answer with links to the public pages it used"),
    ];
  }

  function deliverySection() {
    return [
      h("h2", null, "Delivery"),
      overrideNote(),
      selectField(["delivery", "mode"], "Mode for every channel", MODES.map((m) => [m, m]), { hint: "Off sends and drafts nothing. Draft holds each answer for a person. Auto sends it." }),
      h("div", { class: "grid2" },
        numberField(["delivery", "daily_send_cap"], "Replies a day, at most", { min: 0 }),
        numberField(["delivery", "per_sender_daily_cap"], "Replies a day to one person", { min: 0 }),
        numberField(["delivery", "max_bot_replies_per_conversation"], "Assistant replies in one conversation", { min: 1 }),
        textField(["delivery", "timezone"], "Time zone", { max: 60, hint: "Such as Europe/London." })),
    ];
  }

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
    for (const [inbox, mode] of Object.entries(o.inboxes)) parts.push(`inbox ${inbox}: ${mode}`);
    return h("div", { class: "note", id: "settings-override" },
      h("strong", null, "Set by the host, read only"),
      h("p", null, any
        ? `The host overrides ${parts.join("; ")}. It wins over every mode here, and only the team that runs inbox-core can change it.`
        : "The host sets no override, so the modes in this version apply."));
  }

  function effective(kind, inbox) {
    const o = hostOverrides();
    const d = get(["delivery"]) || {};
    if (o.mode === "off") return ["off", "the host's mode"];
    const layers = [
      [o.inboxes[inbox], "the host, for this inbox"], [o.channels[kind], "the host, for this channel"], [o.mode, "the host's mode"],
      [(d.inboxes || {})[inbox], "this version, for this inbox"], [(d.channels || {})[kind], "this version, for this channel"],
      [d.mode, "this version's mode"],
    ];
    for (const [mode, from] of layers) if (mode) return [mode, from];
    return ["off", "the default"];
  }

  function channelsSection() {
    const inboxes = get(["delivery", "inboxes"]) || {};
    return [
      h("h2", null, "Channels"),
      h("p", { class: "hint" }, "A mode for one kind of channel or one Chatwoot inbox, instead of the global mode. An inbox wins over its channel, and the host's override wins over both."),
      overrideNote(),
      h("ul", { class: "rows" }, CHANNEL_KINDS.map(([kind, name]) => {
        const [mode, from] = effective(kind, "");
        return h("li", { class: "rows__item" }, h("span", { class: "rows__main" }, h("span", null, name), h("span", { class: "muted" }, `Now ${mode}, from ${from}`)),
          selectField(["delivery", "channels", kind], `Mode for ${name}`, MODES.map((m) => [m, m]), { blank: "Use the global mode", redraw: true }));
      })),
      h("h3", null, "By inbox"),
      h("ul", { class: "rows" }, Object.keys(inboxes).map((id) => {
        const host = hostOverrides().inboxes[id];
        return h("li", { class: "rows__item" },
          h("span", { class: "rows__main" }, h("span", { class: "mono" }, `Inbox ${id}`), host ? h("span", { class: "muted" }, `The host sets this inbox to ${host}, which wins`) : null),
          selectField(["delivery", "inboxes", id], `Mode for inbox ${id}`, MODES.map((m) => [m, m]), { redraw: true }),
          h("button", { type: "button", class: "link", "aria-label": `Remove the mode for inbox ${id}`, on: { click: () => { put(["delivery", "inboxes", id], ""); touched(true); } } }, "Remove"));
      })),
      h("form", {
        class: "row", on: {
          submit: (event) => {
            event.preventDefault();
            const id = event.target.elements.inbox.value.trim();
            if (!/^[1-9][0-9]*$/.test(id)) { S.api.status("An inbox id is a whole number, as Chatwoot shows it in the inbox's address.", "error"); return; }
            if (get(["delivery", "inboxes", id]) === undefined) put(["delivery", "inboxes", id], "draft");
            touched(true);
          },
        },
      },
      h("input", { name: "inbox", type: "text", inputmode: "numeric", maxlength: 12, placeholder: "inbox id", "aria-label": "Chatwoot inbox id" }),
      h("button", { type: "submit" }, "Set a mode for an inbox")),
    ];
  }

  // Each kind of source accepts only its own settings, so a change of kind drops the others.
  function kindField(source) {
    const id = uid();
    return field(id, "Kind", h("select", {
      id,
      on: {
        change: (event) => {
          source.type = event.target.value;
          const keep = new Set(["id", "type", ...SOURCE_FIELDS[source.type]]);
          for (const key of Object.keys(source)) if (!keep.has(key)) delete source[key];
          touched(true);
        },
      },
    }, Object.keys(SOURCE_FIELDS).map((t) => h("option", { value: t, selected: source.type === t }, label(t)))),
    "Changing the kind keeps only the settings that kind has.");
  }

  function knowledgeSection() {
    const sources = get(["knowledge", "sources"]) || [];
    const card = (source, index) => {
      const fields = SOURCE_FIELDS[source.type] || [];
      const path = ["knowledge", "sources", index];
      return h("li", { class: "category" },
        h("div", { class: "category__head" },
          h("span", { class: "mono" }, source.id || `source ${index + 1}`),
          h("button", { type: "button", class: "link", "aria-label": `Remove source ${source.id}`, on: { click: () => { sources.splice(index, 1); if (!sources.length) put(["knowledge", "sources"], ""); touched(true); } } }, "Remove")),
        textField([...path, "id"], "Name", { max: 60 }),
        kindField(source),
        fields.map((name) => {
          if (name === "link_to_source") return checkField([...path, name], "End answers from it with a link to its page");
          if (LIST_SOURCE_FIELDS.includes(name)) return listField([...path, name], label(name), "One per line.");
          if (NUMBER_SOURCE_FIELDS.includes(name)) return numberField([...path, name], label(name), { min: 1 });
          return textField([...path, name], label(name), { max: 300 });
        }));
    };
    return [
      h("h2", null, "Knowledge"),
      h("p", { class: "hint" }, "Where answers are written from. These settings are saved and checked with each version. The knowledge sync still reads the client file mounted on the host, so a source added here is not fetched until the host's file has it too."),
      h("ul", { class: "rows rows--cards" }, sources.map(card)),
      h("div", { class: "row" }, h("button", {
        type: "button",
        on: { click: () => { const list = get(["knowledge", "sources"]) || []; let n = list.length + 1; while (list.some((entry) => entry.id === `source-${n}`)) n += 1; list.push({ id: `source-${n}`, type: "website", url: "" }); put(["knowledge", "sources"], list); touched(true); } },
      }, "Add a source")),
      h("div", { class: "grid2" },
        selectField(["knowledge", "answering"], "Answers are written from", [["retrieval", "the best matching entries"], ["whole", "the whole knowledge base"]], { blank: "Service default" }),
        numberField(["knowledge", "min_score"], "Least match score", { min: 0, max: 1, step: 0.05 }),
        numberField(["knowledge", "whole_max_tokens"], "Largest whole knowledge base, in tokens", { min: 1 })),
      listField(["knowledge", "phone_regions"], "Phone number regions", "Two-letter region codes, one per line.", true),
      listField(["knowledge", "allow"], "Allow", "Patterns an entry's answer may contain, one per line."),
      listField(["knowledge", "deny"], "Deny", "Patterns an answer may never contain, one per line."),
    ];
  }

  function historySection() {
    return [
      h("h2", null, "History reading"),
      h("p", { class: "hint" }, "Earlier messages in a conversation go to the model provider too, so the privacy wording must say so first. Reading them needs an agent's token, because a bot's may not list messages; a publish that turns it on without one is refused."),
      h("div", { class: "grid2" },
        numberField(["history", "turns"], "Earlier messages read", { min: 0, max: 20, hint: "0 or empty is off." }),
        numberField(["history", "max_chars"], "Characters of each", { min: 50, max: 2000 })),
      secretField("CHATWOOT_HISTORY_TOKEN", "History reader's token", chatwootReady() ? "" : "Typing it needs the host's step broker."),
    ];
  }

  function notificationsSection() {
    const events = get(["notifications", "events"]) || ["hand_off", "draft_held"];
    return [
      h("h2", null, "Notifications"),
      listField(["notifications", "urls"], "Where to send them", "One per line. Write a secret address as ${VARIABLE}, never the address itself; type what it stands for below.", false, true),
      notificationVariables().map((name) => secretField(name, `Secret for \${${name}}`, "")),
      h("fieldset", { class: "group" },
        h("legend", null, "Tell the team about"),
        EVENTS.map(([name, text]) => h("label", { class: "choice" }, h("input", {
          type: "checkbox", checked: events.includes(name),
          on: {
            change: (event) => {
              const set = new Set(get(["notifications", "events"]) || ["hand_off", "draft_held"]);
              if (event.target.checked) set.add(name); else set.delete(name);
              put(["notifications", "events"], EVENTS.map(([n]) => n).filter((n) => set.has(n)), true);
              touched();
            },
          },
        }), text))),
      numberField(["notifications", "remind_after_minutes"], "Remind after this many minutes", { min: 1 }),
      h("div", { class: "grid2" },
        textField(["notifications", "quiet_hours", "start"], "Quiet hours start", { max: 5, hint: "Such as 22:00. Both or neither." }),
        textField(["notifications", "quiet_hours", "end"], "Quiet hours end", { max: 5 })),
      textField(["notifications", "link"], "Link to put in each", { max: 300 }),
    ];
  }

  // The known questions are written as [[smoke.questions]], the form that holds up to three.
  function smokeQuestions() {
    const smoke = get(["smoke"]);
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

  function knownSection() {
    const questions = smokeQuestions();
    const edit = (index, change) => { const list = smokeQuestions().map(clone); change(list[index]); writeQuestions(list); touched(); };
    return [
      h("h2", null, "Known questions"),
      h("p", { class: "hint" }, `Each is asked, and its answer must contain the words you list, at every check and publish, and the host's channel check asks the version that is running. Up to ${MAX_QUESTIONS}.`),
      h("ul", { class: "rows rows--cards" }, questions.map((entry, index) => {
        const id = uid();
        return h("li", { class: "category" },
          h("div", { class: "category__head" }, h("span", { class: "mono" }, `Question ${index + 1}`),
            h("button", { type: "button", class: "link", "aria-label": `Remove question ${index + 1}`, on: { click: () => { const list = smokeQuestions(); list.splice(index, 1); writeQuestions(list); touched(true); } } }, "Remove")),
          field(`${id}-q`, "Question", h("input", { id: `${id}-q`, type: "text", maxlength: 300, value: entry.question, on: { input: (event) => edit(index, (q) => { q.question = event.target.value; }) } })),
          field(`${id}-a`, "The answer must contain", h("textarea", { id: `${id}-a`, rows: 2, on: { input: (event) => edit(index, (q) => { q.answer_contains = event.target.value.split("\n").map((l) => l.trim()).filter(Boolean); }) } }, (entry.answer_contains || []).join("\n")), "One phrase per line."));
      })),
      h("div", { class: "row" }, h("button", {
        type: "button", disabled: questions.length >= MAX_QUESTIONS,
        on: { click: () => { writeQuestions([...smokeQuestions(), { question: "", answer_contains: [] }]); touched(true); } },
      }, "Add a question")),
    ];
  }

  // ---- quick replies ------------------------------------------------------------------------
  // Buttons that answer a tap from one knowledge entry. Settings hold the words and the entry's
  // id, never an answer: the entry's own reply is shown read-only, and written in the Knowledge.

  const PERSON = "person";
  const MAX_WORDS = 20;
  const MAX_NEXT = 3;
  const MAX_MENU = 10;
  const PREVIEW_CHANNELS = [
    ["web_widget", "Website chat"], ["messenger", "Messenger"], ["whatsapp", "WhatsApp"], ["instagram", "Instagram"],
  ];

  const Q = { channel: "web_widget", language: "", at: "", open: "" };

  function qrOf() {
    const q = clone(get(["quick_replies"]) || {});
    q.welcome = isTable(q.welcome) ? q.welcome : {};
    q.buttons = Array.isArray(q.buttons) ? q.buttons : [];
    return q;
  }

  // Emptied words, phrases and lists leave the draft, so the service's own defaults apply.
  function writeQr(q) {
    for (const code of Object.keys(q.welcome)) if (!String(q.welcome[code]).trim()) delete q.welcome[code];
    for (const b of q.buttons) {
      b.words = b.words || {};
      for (const code of Object.keys(b.words)) if (!String(b.words[code]).trim()) delete b.words[code];
      for (const key of ["phrases", "next"]) if (!b[key] || !b[key].length) delete b[key];
      if (!b.in_welcome) delete b.in_welcome;
      if (!b.entry) delete b.entry;
    }
    const out = {};
    if (Object.keys(q.welcome).length) out.welcome = q.welcome;
    if (q.buttons.length) out.buttons = q.buttons;
    put(["quick_replies"], Object.keys(out).length ? out : "");
  }

  // ``typed`` keeps focus where it is: only the preview and the outline's labels redraw.
  function qrEdit(change, typed) {
    const q = qrOf();
    change(q);
    writeQr(q);
    touched(!typed);
    if (typed) qrRefresh();
  }

  const qrEntries = () => (S.live && S.live.quick_reply_entries) || [];
  const qrEntry = (id) => qrEntries().find((e) => e.id === id);
  const qrTexts = () => (S.live && S.live.quick_reply_texts) || { person: {}, number_hint: {}, welcome: {} };
  const defaultLanguage = () => get(["triage", "default_language"]) || languages()[0] || "en";
  const previewLanguage = () => (languages().includes(Q.language) ? Q.language : defaultLanguage());
  const langName = (code) => (get(["triage", "languages", code]) || code);

  function wordsOf(button, language) {
    const words = button.words || {};
    if (button.id === PERSON && !Object.keys(words).length) return qrTexts().person[language] || qrTexts().person[defaultLanguage()] || qrTexts().person.en || "Talk to a person";
    return words[language] || words[defaultLanguage()] || Object.values(words)[0] || "";
  }

  function allButtons(q) {
    return q.buttons.some((b) => b.id === PERSON) ? q.buttons : [...q.buttons, { id: PERSON, words: {} }];
  }

  // The entry is there and today's: what the service shows. "Talk to a person" has no entry.
  function visibleButton(button) {
    if (button.id === PERSON) return true;
    const entry = qrEntry(button.entry);
    return Boolean(entry && entry.current);
  }

  function menuOf(q, ids) {
    const all = allButtons(q);
    const listed = ids.map((id) => all.find((b) => b.id === id)).filter(Boolean).filter(visibleButton);
    if (!listed.length) return [];
    const person = all.find((b) => b.id === PERSON);
    return listed.some((b) => b.id === PERSON) ? listed : [...listed, person];
  }

  const welcomeMenu = (q) => (q.buttons.length ? menuOf(q, q.buttons.filter((b) => b.in_welcome).map((b) => b.id)) : []);
  const menuAfter = (q, button) => (button.next && button.next.length ? menuOf(q, button.next) : []);
  const onlyPerson = (menu) => menu.every((b) => b.id === PERSON);

  function uniqueId(q) {
    const taken = new Set(q.buttons.map((b) => b.id));
    for (let n = q.buttons.length + 1; ; n += 1) if (!taken.has(`button-${n}`)) return `button-${n}`;
  }

  // ---- the phone preview, as the service sends each channel ----

  function bubble(who, text) {
    return h("div", { class: `qr-bubble qr-bubble--${who}` }, text);
  }

  function menuView(menu, language, channel) {
    const words = menu.map((b) => wordsOf(b, language));
    if (channel === "instagram") {
      return bubble("bot", `${words.map((w, i) => `${i + 1}. ${w}`).join("\n")}\n${qrTexts().number_hint[language] || qrTexts().number_hint.en || ""}`);
    }
    if (channel === "whatsapp" && menu.length > 3) {
      return h("div", { class: "qr-wa-list", "data-menu": "list" },
        h("span", { class: "qr-chip qr-chip--wide" }, "Choose an item"),
        h("ul", null, menu.map((b) => h("li", { "data-button": b.id, on: { click: () => qrPreviewAt(b.id) } }, wordsOf(b, language)))));
    }
    const kind = channel === "whatsapp" ? "reply buttons" : "chips";
    return h("div", { class: `qr-menu qr-menu--${channel}`, "data-menu": kind },
      menu.map((b) => h("button", { type: "button", class: "qr-chip" + (channel === "whatsapp" ? " qr-chip--wide" : ""), "data-button": b.id, on: { click: () => qrPreviewAt(b.id) } }, wordsOf(b, language))));
  }

  function replyOf(q, button, language) {
    const entry = qrEntry(button.entry);
    if (!entry) return { note: "This button's entry was not found, so the button is hidden." };
    if (!entry.current) return { note: "This button's entry has expired, so the button is hidden." };
    const reply = entry.replies[language];
    if (reply) return { text: reply };
    return { note: `No ${langName(language)} reply is written in ${entry.id}. The model answers from that one entry alone.` };
  }

  function previewBody(q, language, channel) {
    const rows = [];
    const welcome = welcomeMenu(q);
    const at = Q.at ? allButtons(q).find((b) => b.id === Q.at) : null;
    if (at && at.id !== PERSON) {
      rows.push(bubble("visitor", wordsOf(at, language)));
      const reply = replyOf(q, at, language);
      rows.push(reply.text ? bubble("bot", reply.text) : h("p", { class: "qr-note" }, reply.note));
      const next = menuAfter(q, at);
      if (next.length && visibleButton(at)) rows.push(menuView(next, language, channel));
    } else if (at) {
      rows.push(bubble("visitor", wordsOf(at, language)));
      rows.push(h("p", { class: "qr-note" }, "A person takes over the conversation."));
    } else if (!welcome.length || onlyPerson(welcome)) {
      rows.push(h("p", { class: "qr-note" }, "No menu yet. A greeting is answered the usual way until a button with a current entry is in the welcome menu."));
    } else {
      const text = (q.welcome[language] || q.welcome[defaultLanguage()] || Object.values(q.welcome)[0] || qrTexts().welcome[language] || qrTexts().welcome.en || "");
      rows.push(bubble("visitor", language === "vi" ? "Xin chào" : "Hi"));
      rows.push(bubble("bot", text));
      rows.push(menuView(welcome, language, channel));
    }
    return rows;
  }

  function qrRefresh() {
    const q = qrOf();
    const box = S.root.querySelector("#qr-phone-body");
    if (box) box.replaceChildren(...previewBody(q, previewLanguage(), Q.channel));
    for (const node of S.root.querySelectorAll("[data-qr-title]")) {
      const button = allButtons(q).find((b) => b.id === node.dataset.qrTitle);
      if (button) node.textContent = wordsOf(button, previewLanguage()) || "(no words yet)";
    }
    for (const node of S.root.querySelectorAll("[data-qr-menu-count]")) node.textContent = menuCountText(q);
  }

  function qrPreviewAt(id) {
    Q.at = id;
    qrRefresh();
    syncPreviewControls();
  }

  function syncPreviewControls() {
    const back = S.root.querySelector("#qr-phone-back");
    if (back) back.hidden = !Q.at;
  }

  function menuCountText(q) {
    const menu = welcomeMenu(q);
    return q.buttons.length ? `Welcome menu: ${menu.length} of ${MAX_MENU} buttons, Talk to a person included.` : "No buttons yet.";
  }

  function phone(q) {
    const language = previewLanguage();
    return h("aside", { class: "qr-phone", "aria-label": "Preview" },
      h("div", { class: "qr-phone__tabs", role: "group", "aria-label": "Preview channel" },
        PREVIEW_CHANNELS.map(([kind, name]) => h("button", {
          type: "button", "data-channel": kind, "aria-pressed": String(Q.channel === kind),
          on: { click: () => { Q.channel = kind; renderSection(); } },
        }, name))),
      h("div", { class: "qr-phone__lang" },
        h("label", { for: "qr-language" }, "Language"),
        h("select", { id: "qr-language", on: { change: (event) => { Q.language = event.target.value; renderSection(); } } },
          languages().map((code) => h("option", { value: code, selected: code === language }, `${code} ${langName(code) === code ? "" : langName(code)}`.trim())))),
      h("div", { class: "qr-phone__screen", id: "qr-phone-body", "aria-live": "polite" }, previewBody(q, language, Q.channel)),
      h("button", { type: "button", class: "link", id: "qr-phone-back", hidden: !Q.at, on: { click: () => { Q.at = ""; qrRefresh(); syncPreviewControls(); } } }, "Back to the welcome menu"),
      h("p", { class: "hint" }, Q.channel === "instagram"
        ? "Instagram draws no buttons: the menu is numbered lines, and a reply of the number is a tap."
        : Q.channel === "whatsapp"
          ? "WhatsApp draws up to 3 reply buttons, and a list behind \"Choose an item\" past that."
          : Q.channel === "messenger" ? "Messenger quick replies, 20 characters each." : "Website chat buttons. Tap one to see its answer."));
  }

  // ---- the outline and a button's editor ----

  function wordsInput(button, code) {
    const id = uid();
    const count = h("span", { class: "qr-count", "aria-live": "polite" });
    const paint = (text) => {
      const n = [...text].length;
      count.textContent = `${n}/${MAX_WORDS}`;
      count.className = "qr-count" + (n > MAX_WORDS ? " qr-count--over" : "");
      count.title = n > MAX_WORDS ? `${n - MAX_WORDS} over: Messenger shows at most ${MAX_WORDS} characters` : "";
    };
    const current = (button.words || {})[code] || "";
    paint(current);
    return h("div", { class: "field" },
      h("label", { for: id }, `Words in ${langName(code)} (${code})`),
      h("div", { class: "row" },
        h("input", {
          id, type: "text", spellcheck: "false", value: current, "data-words": code,
          on: { input: (event) => { paint(event.target.value); qrEdit((q) => { const own = q.buttons.find((b) => b.id === button.id); own.words = own.words || {}; own.words[code] = event.target.value; }, true); } },
        }),
        count));
  }

  function replyView(button) {
    const entry = qrEntry(button.entry);
    if (!button.entry) return h("p", { class: "hint" }, "Pick the knowledge entry this button answers from.");
    if (!entry) return h("p", { class: "note note--warn", "data-entry-state": "missing" }, `There is no entry ${button.entry}. The button is hidden and the publish check fails until you pick one that exists.`);
    return h("div", { class: "stack", "data-entry": entry.id },
      !entry.current ? h("p", { class: "note note--warn", "data-entry-state": "expired" }, `${entry.id} expired on ${entry.expires}. The button is hidden and the publish check fails.`) : null,
      languages().map((code) => {
        const id = uid();
        const reply = entry.replies[code];
        return h("div", { class: "field" },
          h("label", { for: id }, `Reply in ${langName(code)} (${code}), from the entry`),
          reply
            ? h("textarea", { id, readonly: true, rows: 2, "data-reply": code, "aria-readonly": "true" }, reply)
            : h("p", { id, class: "qr-missing", "data-missing-reply": code },
              h("span", { class: "pill pill--warn" }, `No ${code} reply`),
              ` The model answers ${langName(code)} visitors from this entry alone.`));
      }),
      h("p", { class: "hint" }, "A reply is written in the knowledge, so a fact is kept in one place. ",
        h("button", { type: "button", class: "link", "data-edit-knowledge": entry.id, on: { click: openKnowledge } }, "Edit in Knowledge")));
  }

  function openKnowledge() {
    const tab = document.querySelector('.tab-button[data-view="knowledge"]');
    if (tab) tab.click();
  }

  function buttonEditor(q, button) {
    const idField = uid();
    const offered = new Set(q.buttons.flatMap((b) => b.next || []));
    const isChild = offered.has(button.id);
    const others = q.buttons.filter((b) => b.id !== button.id && b.id !== PERSON);
    const picked = new Set(button.next || []);
    const at = (change, typed) => qrEdit((state) => change(state.buttons.find((b) => b.id === button.id), state), typed);
    return h("div", { class: "qr-editor", "data-editor": button.id },
      h("div", { class: "grid2" },
        languages().map((code) => wordsInput(button, code))),
      languages().length > 1 && languages().some((c) => !(button.words || {})[c]) && Object.keys(button.words || {}).length
        ? h("p", { class: "note note--warn", "data-missing-words": "" }, `Words are missing in ${languages().filter((c) => !(button.words || {})[c]).join(", ")}. Visitors in that language see ${langName(defaultLanguage())} words instead.`)
        : null,
      field(`${button.id}-phrases`, "Phrases that count as a tap", h("textarea", {
        id: `${button.id}-phrases`, rows: 2, spellcheck: "false", "data-phrases": "",
        on: { input: (event) => at((b) => { b.phrases = event.target.value.split("\n").map((l) => l.trim()).filter(Boolean); }, true) },
      }, (button.phrases || []).join("\n")), "One per line, any language. A message that is only one of these gets this button's answer."),
      field(idField, "Knowledge entry", h("select", {
        id: idField, "data-entry-select": "",
        on: { change: (event) => at((b) => { b.entry = event.target.value; }) },
      },
      h("option", { value: "", selected: !button.entry }, "Choose an entry"),
      qrEntries().map((entry) => h("option", { value: entry.id, selected: entry.id === button.entry }, `${entry.id} ${entry.title}${entry.current ? "" : " (expired)"}`)),
      button.entry && !qrEntry(button.entry) ? h("option", { value: button.entry, selected: true }, `${button.entry} (not found)`) : null)),
      replyView(button),
      isChild
        ? h("p", { class: "hint" }, "This button is offered after another answer, so it offers no buttons of its own: at most two levels.")
        : h("fieldset", { class: "group", "data-next": "" },
          h("legend", null, `Buttons to offer after the answer (up to ${MAX_NEXT})`),
          others.length ? others.map((other) => h("label", { class: "choice" }, h("input", {
            type: "checkbox", value: other.id, checked: picked.has(other.id),
            disabled: !picked.has(other.id) && (picked.size >= MAX_NEXT || Boolean((other.next || []).length)),
            on: { change: (event) => at((b) => {
              const set = new Set(b.next || []);
              if (event.target.checked) set.add(other.id); else set.delete(other.id);
              b.next = q.buttons.map((x) => x.id).filter((id) => set.has(id));
            }) },
          }), `${wordsOf(other, previewLanguage()) || other.id}`)) : h("p", { class: "hint" }, "Add another button to offer it here."),
          h("p", { class: "hint" }, "\"Talk to a person\" is added to every menu.")),
      h("label", { class: "choice" }, h("input", {
        type: "checkbox", checked: Boolean(button.in_welcome), "data-in-welcome": "",
        on: { change: (event) => at((b) => { b.in_welcome = event.target.checked; }) },
      }), "Show in the welcome menu"),
      h("div", { class: "row" },
        h("button", { type: "button", on: { click: () => { Q.at = button.id; qrRefresh(); syncPreviewControls(); } } }, "Show it in the preview"),
        h("button", { type: "button", class: "link", "aria-label": `Remove button ${button.id}`, on: { click: () => qrEdit((state) => {
          state.buttons = state.buttons.filter((b) => b.id !== button.id);
          for (const b of state.buttons) if (b.next) b.next = b.next.filter((id) => id !== button.id);
          if (Q.open === button.id) Q.open = "";
          if (Q.at === button.id) Q.at = "";
        }) } }, "Remove")));
  }

  function statusPills(button) {
    const pills = [];
    const entry = qrEntry(button.entry);
    if (!button.entry) pills.push(["no entry", true]);
    else if (!entry) pills.push(["entry not found", true]);
    else if (!entry.current) pills.push(["entry expired", true]);
    else if (languages().some((c) => !entry.replies[c])) pills.push([`no ${languages().filter((c) => !entry.replies[c]).join(", ")} reply`, true]);
    const missing = languages().filter((c) => !(button.words || {})[c]);
    if (Object.keys(button.words || {}).length && missing.length) pills.push([`no ${missing.join(", ")} words`, true]);
    return pills.map(([text, warn]) => h("span", { class: "pill" + (warn ? " pill--warn" : "") }, text));
  }

  function buttonRow(q, button, seen, depth) {
    const open = Q.open === button.id;
    const first = !seen.has(button.id);
    seen.add(button.id);
    return h("li", { class: "qr-row" + (depth ? " qr-row--child" : ""), "data-row": depth ? undefined : button.id, "data-child": depth ? button.id : undefined },
      h("div", { class: "category__head" },
        h("button", {
          type: "button", class: "link qr-row__title", "aria-expanded": String(open && first), "data-qr-title": button.id,
          on: { click: () => { Q.open = open ? "" : button.id; renderSection(); } },
        }, wordsOf(button, previewLanguage()) || "(no words yet)"),
        h("span", { class: "mono muted" }, button.id),
        statusPills(button)),
      open && first ? buttonEditor(q, button) : null);
  }

  function tree(q) {
    const seen = new Set();
    const rows = [];
    const place = (button, depth) => {
      rows.push(buttonRow(q, button, seen, depth));
      if (depth === 0) for (const id of button.next || []) {
        const child = q.buttons.find((b) => b.id === id);
        if (child) place(child, 1);
      }
    };
    // A listed "person" button only replaces the built-in words, so it is the locked row, not an editable one.
    const listed = q.buttons.filter((b) => b.id !== PERSON);
    listed.filter((b) => b.in_welcome).forEach((b) => place(b, 0));
    const elsewhere = listed.filter((b) => !b.in_welcome && !listed.some((o) => (o.next || []).includes(b.id)));
    return { welcome: rows, elsewhere, seen };
  }

  function personRow(q) {
    const own = q.buttons.find((b) => b.id === PERSON);
    return h("li", { class: "qr-row qr-row--built-in", "data-row": PERSON },
      h("div", { class: "category__head" },
        h("span", { class: "qr-row__title", "data-qr-title": PERSON }, wordsOf(own || { id: PERSON, words: {} }, previewLanguage())),
        h("span", { class: "mono muted" }, PERSON),
        h("span", { class: "pill" }, "built in"),
        h("span", { class: "muted" }, "On every menu. It hands the conversation to a person.")));
  }

  function quickSection() {
    const q = qrOf();
    const trees = tree(q);
    const rest = trees.elsewhere.map((b) => buttonRow(q, b, trees.seen, 0));
    for (const b of q.buttons) if (b.id !== PERSON && !trees.seen.has(b.id)) rest.push(buttonRow(q, b, trees.seen, 0));
    return [
      h("h2", null, "Quick replies"),
      h("p", { class: "hint" }, "Buttons that answer a visitor's tap, or a message that is only the button's words, with the reply written in one knowledge entry and no model. Visitors on every channel see them; Instagram and Zalo get a numbered list."),
      h("div", { class: "qr" },
        h("div", { class: "qr__outline stack" },
          h("fieldset", { class: "group", "data-welcome": "" },
            h("legend", null, "Welcome text, sent when a visitor says hello"),
            languages().map((code) => {
              const id = uid();
              return field(id, `${langName(code)} (${code})`, h("textarea", {
                id, rows: 2, maxlength: 1000, "data-welcome-text": code,
                on: { input: (event) => qrEdit((state) => { state.welcome[code] = event.target.value; }, true) },
              }, q.welcome[code] || ""));
            })),
          h("h3", null, "Menu"),
          h("p", { class: "hint", "data-qr-menu-count": "" }, menuCountText(q)),
          h("ul", { class: "rows rows--cards", "data-outline": "" },
            trees.welcome,
            personRow(q)),
          rest.length ? h("div", { "data-not-offered": "" }, h("h3", null, "Not in the welcome menu or offered after an answer"), h("ul", { class: "rows rows--cards" }, rest)) : null,
          h("div", { class: "row" }, h("button", {
            type: "button", "data-add-button": "",
            on: { click: () => qrEdit((state) => {
              const id = uniqueId(state);
              state.buttons.push({ id, words: {}, entry: "", in_welcome: true });
              Q.open = id;
            }) },
          }, "Add a button"))),
        phone(q)),
    ];
  }

  const BODIES = {
    organisation, assistant, categories: categoriesSection, languages: languagesSection, money, tone, fixed,
    delivery: deliverySection, channels: channelsSection, knowledge: knowledgeSection, history: historySection,
    notifications: notificationsSection, known: knownSection, quick: quickSection,
  };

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
        ? h("p", { class: "note note--warn" }, `This change lets the assistant answer more on its own (${report.widened.join(", ")}). ` +
          (report.golden_required ? "It is published only once the golden-set test passes on it, so Publish runs the test first." : ""))
        : null,
      fit
        ? h("div", { class: "note" + (badCases.length || fit.uncovered.length ? " note--warn" : "") },
          h("strong", null, "Golden test cases against this draft"),
          h("p", null, badCases.length
            ? `${badCases.length} of ${fit.cases.length} cases do not fit the draft.`
            : `All ${fit.cases.length} cases fit the draft.`),
          badCases.map((c) => h("div", null, h("span", { class: "mono" }, c.id), problemsList(c.problems))),
          fit.uncovered.length ? h("p", null, `No test case for: ${fit.uncovered.join(", ")}.`) : null,
          !fit.fits ? h("p", null, "The golden-set test cannot run until each case fits.") : null)
        : null,
      goldenView());
  }

  function goldenView() {
    const run = S.golden;
    if (!run) return null;
    if (run.status !== "done") {
      return h("p", { class: "muted", role: "status" }, "The golden-set test is running. It calls the model for each case." +
        (S.pending && S.pending.run === run.id ? ` Nothing is ${S.pending.verb} yet: it is ${S.pending.verb} when the test passes, if you keep Settings open.` : ""));
    }
    const check = run.check;
    return h("div", { class: "note" + (check && check.status === "failed" ? " note--warn" : "") },
      h("strong", null, `Golden-set test: ${check ? check.status : "done"}`),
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
      r.stale ? h("button", { type: "button", on: { click: () => { S.refusal = null; load(); } } }, "Discard my changes and load the newest") : null);
  }

  function renderReview() {
    const box = S.root.querySelector("#settings-review");
    if (!box) return;
    box.replaceChildren(...[refusalView(), reportView()].filter(Boolean));
  }

  function renderBar() {
    const bar = S.root.querySelector("#settings-bar");
    if (!bar) return;
    const changed = dirty();
    const waiting = Boolean(S.pending);
    // A change that answers more is tested when it is published, so the optional test gives way.
    const required = Boolean(S.report && S.report.golden_required);
    const note = h("input", {
      type: "text", maxlength: 400, "aria-label": "Note for this version", placeholder: "Note for this version, such as what you changed and why", value: S.note,
      on: { input: (event) => { S.note = event.target.value; } },
    });
    bar.replaceChildren(
      note,
      h("div", { class: "row" },
        h("button", { type: "button", disabled: !changed || S.busy || waiting, on: { click: () => check(false) } }, "Check"),
        required || waiting ? null
          : h("button", { type: "button", disabled: S.busy || Boolean(S.golden && S.golden.status === "running"), title: "Replays the golden test cases through the model, which costs model calls. A change that lets the assistant answer more runs it when you publish.", on: { click: () => check(true) } }, "Run the golden-set test"),
        h("button", { type: "button", class: "primary", disabled: !changed || S.busy || waiting, on: { click: publish } },
          waiting ? "Waiting for the golden-set test" : required ? "Run the golden-set test and publish" : "Publish"),
        h("button", { type: "button", disabled: !changed || S.busy, on: { click: discard } }, "Discard changes"),
        h("span", { class: "muted" }, changed ? "Unpublished changes" : "Nothing changed")));
  }

  function renderNav() {
    const nav = S.root.querySelector("#settings-nav");
    if (!nav) return;
    nav.replaceChildren(...SECTIONS.map(([key, name]) => h(
      "button", {
        type: "button", "data-section": key, "aria-current": S.section === key ? "page" : undefined,
        on: { click: () => { S.section = key; renderNav(); renderSection(); } },
      },
      name, sectionChanged(key) ? h("span", { class: "dot", role: "img", "aria-label": "changed" }) : null)));
  }

  function renderSection() {
    const body = S.root.querySelector("#settings-body");
    body.replaceChildren(...BODIES[S.section]().flat().filter(Boolean));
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
    if (structural) renderSection();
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
    S.inboxes = {};
    S.report = null;
    S.refusal = null;
    S.api.status("Your changes are gone.", "ok");
    draw();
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

  const payload = () => ({ settings: clone(S.draft), golden_cases: clone(S.cases), secrets: { ...S.secrets } });

  async function check(withGolden) {
    S.refusal = null;
    const result = await send("POST", "/tab/assistant/settings/check", { ...payload(), golden: withGolden });
    if (!result) return;
    if (result.status === 409 && result.data && result.data.golden_run) {
      S.golden = result.data.golden_run;
      S.api.status("A golden-set test is already running.", "error");
      pollGolden();
      renderReview();
      return;
    }
    if (!result.ok) { S.api.status((result.data && result.data.error) || `Could not check (HTTP ${result.status}).`, "error"); return; }
    S.report = result.data;
    S.golden = result.data.golden_run || null;
    S.api.status(result.data.passed ? "The code checks pass." : "A check failed.", result.data.passed ? "ok" : "error");
    renderReview();
    renderSection();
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
        dropPending((verb) => `The golden-set test is gone, so nothing was ${verb}.`);
        renderReview();
        renderBar();
        return;
      }
      if (result.ok) {
        S.golden = result.data;
        renderReview();
        if (result.data.status === "done") { renderBar(); await finishPending(); return; }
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
      S.api.status(`The golden-set test did not pass, so nothing was ${pending.verb}.`, "error");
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
      S.api.status(`Nothing is ${sent.verb} yet. This change lets the assistant answer more, so the golden-set test runs first.`, "ok");
      renderReview();
      renderSection();
      renderBar();
      if (S.golden.status === "done") await finishPending(); else pollGolden();
      return;
    }
    if (result.ok) {
      S.note = "";
      S.report = null;
      S.golden = null;
      await load();
      S.api.status(`Version ${data.version} is ${sent.verb} and ${data.running ? "running now" : "will run from the next message"}.`, "ok");
      return;
    }
    S.report = null;
    // A 409 is a newer version, unless it names the golden-set test of another draft that holds the publish.
    const busy = result.status === 409 && data.golden_run ? data.golden_run : null;
    S.refusal = { error: data.error || `That did not work (HTTP ${result.status}).`, changed: data.changed, problems: data.problems, stale: result.status === 409 && !busy };
    if (data.checks) S.report = { passed: Boolean(data.passed), widened: data.widened || [], golden_required: Boolean(data.golden_required), checks: data.checks, golden_fit: data.golden_fit || null, digest: data.digest };
    if (busy) { S.golden = busy; pollGolden(); }
    S.api.status(S.refusal.error, "error");
    renderReview();
    renderSection();
    renderBar();
  }

  // ---- history ------------------------------------------------------------------------------

  async function loadVersions() {
    const result = await S.api.call("GET", "/tab/assistant/settings/versions");
    if (result.status === 401) { S.api.expired(); return; }
    S.versions = result.ok ? result.data.versions : [];
  }

  function historyView() {
    if (!S.showHistory) return null;
    const versions = S.versions || [];
    return h("section", { class: "card" },
      h("h2", null, "Versions"),
      h("p", { class: "hint" }, "Restoring publishes an earlier version again as a new one, with its golden test cases."),
      h("ul", { class: "rows" }, versions.map((v) => h("li", { class: "rows__item" },
        h("span", { class: "rows__main" },
          h("span", null, `Version ${v.version}${v.version === S.live.version ? ", running" : ""}`),
          h("span", { class: "muted" }, `${v.author || "unknown"}, ${v.at ? new Date(v.at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : ""}${v.note ? `: ${v.note}` : ""}`),
          v.changed && v.changed.length ? h("span", { class: "muted" }, `Changed: ${v.changed.slice(0, 6).join(", ")}${v.changed.length > 6 ? ", ..." : ""}`) : null),
        v.version === S.live.version ? null
          : S.restoring === v.version
            ? h("span", { class: "row" },
              h("button", { type: "button", class: "primary", disabled: S.busy, on: { click: () => restore(v.version) } }, `Restore version ${v.version}${dirty() ? " and drop my changes" : ""}`),
              h("button", { type: "button", on: { click: () => { S.restoring = null; draw(); } } }, "Cancel"))
            : h("button", { type: "button", class: "link", "aria-label": `Restore version ${v.version}`, on: { click: () => { S.restoring = v.version; draw(); } } }, "Restore")))));
  }

  // ---- the whole view ---------------------------------------------------------------------------

  function draw() {
    const live = S.live;
    S.root.replaceChildren(...[
      h("div", { class: "row row--between" },
        h("p", { class: "muted" },
          `Running version ${live.version}` + (live.newest > live.version ? ` (a newer version, ${live.newest}, could not be built)` : "") +
          (live.author ? `, saved by ${live.author}` : "") + (live.at ? ` on ${new Date(live.at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}` : "") + "."),
        h("button", { type: "button", class: "link", on: { click: async () => { S.showHistory = !S.showHistory; if (S.showHistory) await loadVersions(); draw(); } } }, S.showHistory ? "Hide history" : "History")),
      h("p", { class: "muted" }, "Edit a draft copy. Visitors see nothing new until you publish, and a published version runs from the next message, with no restart."),
      historyView(),
      h("div", { class: "settings" },
        h("nav", { id: "settings-nav", class: "settings__nav", "aria-label": "Settings sections" }),
        h("section", { id: "settings-body", class: "card settings__body" })),
      h("section", { id: "settings-review", class: "stack", "aria-live": "polite" }),
      h("section", { id: "settings-bar", class: "card settings__bar" })].filter(Boolean));
    renderNav();
    renderSection();
    renderReview();
    renderBar();
  }

  async function load() {
    const result = await S.api.call("GET", "/tab/assistant/settings");
    if (result.status === 401) { S.api.expired(); return; }
    if (!result.ok) {
      S.api.status((result.data && result.data.error) || `Could not load the settings (HTTP ${result.status}).`, "error");
      return;
    }
    S.live = result.data;
    S.draft = clone(result.data.settings);
    S.cases = clone(result.data.golden_cases || []);
    S.added = new Set();
    S.secrets = {};
    S.inboxes = {};
    S.report = null;
    S.refusal = null;
    S.pending = null;
    await loadChatwoot();
    if (S.showHistory) await loadVersions();
    draw();
  }

  async function loadChatwoot() {
    const result = await S.api.call("GET", "/tab/assistant/settings/chatwoot");
    if (result.status === 401) { S.api.signOut("Your session ended. Sign in again."); return; }
    S.chatwoot = result.ok ? result.data : { available: false, problem: "The Chatwoot side could not be read.", bot: null, inboxes: [], secrets: [] };
  }

  function resumeGolden() {
    if (S.golden && S.golden.status === "running") pollGolden();
  }

  // Opened each time the Settings tab is chosen: a draft in progress, or a publish held for its
  // golden-set test, is kept only while the running version is the one it was made from.
  async function open(api) {
    S.api = api;
    S.root = api.root;
    S.poll += 1;
    if (S.live && S.draft && (dirty() || S.pending)) {
      const result = await api.call("GET", "/tab/assistant/settings");
      if (result.ok && result.data.version === S.live.version) {
        S.live = result.data;
        draw();
        resumeGolden();
        return;
      }
      if (result.ok) {
        const held = S.pending;
        await load();
        api.status(`Version ${result.data.version} went live while you were away, so ` +
          (held ? `nothing you were waiting on was ${held.verb}.` : "your unpublished changes were dropped."), "error");
        resumeGolden();
        return;
      }
    }
    await load();
    resumeGolden();
  }

  window.InboxSettings = { open };
})();
