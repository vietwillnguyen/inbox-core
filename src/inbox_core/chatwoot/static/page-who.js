// The Who answers page: one table. A row per topic says who answers it and how many test cases
// it has; under "Whatever the topic" the rules the service checks in code before the topic counts
// are rows of the same table. Everything is part of the one draft the bar under every page counts.
// A topic is read by its words, with its code name small beneath.
"use strict";

(() => {
  const D = window.InboxDraft;
  const { S, h, get, put, touched } = D;
  const C = () => window.InboxConsole;

  // What each choice writes: the same three settings the page edited before it became one table.
  // "drafts" is a topic the assistant answers and delivery.approval_categories names.
  const TOPIC_CHOICES = [
    ["assistant", "The assistant"],
    ["drafts", "The assistant drafts, a person sends"],
    ["person", "A person"],
    ["sensitive", "A person, for sensitive matters"],
    ["nobody", "Nobody"],
  ];
  const PRICE_CHOICES = [
    ["published_prices_only", "The assistant, from published prices only"],
    ["draft_for_approval", "The assistant drafts, a person sends"],
    ["always_hand_off", "A person, for sensitive matters"],
  ];

  const approvalList = () => get(["delivery", "approval_categories"]) || [];

  // derive_tier settles a topic whose escalates_to is needs_executive or skip before it looks at
  // auto_answer, so those two read as such whatever auto_answer says.
  function whoOf(rule) {
    if (rule.escalates_to === "needs_executive") return "sensitive";
    if (rule.escalates_to === "skip") return "nobody";
    if (rule.auto_answer) return approvalList().includes(rule.name) ? "drafts" : "assistant";
    return "person";
  }

  const liveWhoOf = (rule) => {
    const liveList = get(["delivery", "approval_categories"], S.live.settings) || [];
    if (rule.escalates_to === "needs_executive") return "sensitive";
    if (rule.escalates_to === "skip") return "nobody";
    if (rule.auto_answer) return liveList.includes(rule.name) ? "drafts" : "assistant";
    return "person";
  };
  const liveRule = (name) => (get(["triage", "categories"], S.live.settings) || []).find((c) => c.name === name);

  // The draft is compared with the live version as JSON, so a choice put back must restore the
  // saved form of the topic: the same keys present or absent, in the same order, and the name at
  // its place in the approval list.
  function setWho(rule, who) {
    const drafted = who === "drafts";
    const answers = who === "assistant" || drafted;
    const live = liveRule(rule.name);
    const restore = live && liveWhoOf(live) === who;
    let tier = rule.escalates_to;
    if (restore) tier = live.escalates_to;
    else if (!answers) tier = who === "sensitive" ? "needs_executive" : who === "nobody" ? "skip" : "needs_admin";
    else if (tier === "skip" || tier === "needs_executive") tier = "needs_admin";
    const auto = restore ? "auto_answer" in live : answers;
    const order = restore ? Object.keys(live) : Object.keys(rule);
    const next = {};
    for (const key of [...order, ...Object.keys(rule)]) {
      if (key in next) continue;
      if (key === "auto_answer") { if (auto) next[key] = restore ? live.auto_answer : true; }
      else if (key === "escalates_to") { if (tier) next[key] = tier; }
      else if (key in rule) next[key] = rule[key];
    }
    if (auto && !("auto_answer" in next)) {
      const entries = Object.entries(next);
      const at = entries.findIndex(([key]) => key === "name") + 1;
      entries.splice(at, 0, ["auto_answer", restore ? live.auto_answer : true]);
      for (const key of Object.keys(next)) delete next[key];
      Object.assign(next, Object.fromEntries(entries));
    }
    if (tier && !("escalates_to" in next)) next.escalates_to = tier;
    for (const key of Object.keys(rule)) delete rule[key];
    Object.assign(rule, next);

    const before = approvalList();
    const approval = before.filter((name) => name !== rule.name);
    if (drafted) {
      const liveList = get(["delivery", "approval_categories"], S.live.settings) || [];
      const at = liveList.indexOf(rule.name);
      approval.splice(at < 0 ? approval.length : Math.min(at, approval.length), 0, rule.name);
    }
    if (approval.length !== before.length || approval.some((name, i) => name !== before[i])) {
      put(["delivery", "approval_categories"], approval);
    }
  }

  function renameCategory(rule, name) {
    if (!name || name === rule.name) return;
    S.added.delete(rule.name);
    S.added.add(name);
    for (const entry of S.cases) if (entry.expected_category === rule.name) entry.expected_category = name;
    const approval = approvalList();
    if (approval.includes(rule.name)) put(["delivery", "approval_categories"], approval.map((n) => (n === rule.name ? name : n)));
    rule.name = name;
    touched(true);
  }

  function removeCategory(rule) {
    put(["triage", "categories"], D.categories().filter((c) => c !== rule));
    S.added.delete(rule.name);
    const templates = get(["templates"]);
    if (templates && templates[rule.name]) put(["templates", rule.name], "");
    const approval = get(["delivery", "approval_categories"]);
    if (Array.isArray(approval)) put(["delivery", "approval_categories"], approval.filter((n) => n !== rule.name));
    touched(true);
  }

  const cell = (...children) => h("td", null, ...children);
  const testCount = (count) => h("button", {
    type: "button", class: "link", "data-go": "test",
    "aria-label": `${count} ${count === 1 ? "test case" : "test cases"}, open the Test page`,
    on: { click: () => C().go("test") },
  }, String(count));
  const choice = (label, choices, value, onChange) => h("select", {
    "aria-label": label,
    on: { change: (event) => onChange(event.target.value) },
  }, choices.map(([v, name]) => h("option", { value: v, selected: v === value }, name)));

  // A new topic has no description yet, and a check refuses that, so its fold starts open.
  function coverFold(rule, label) {
    const key = `cover:${rule.name}`;
    if (!rule.description) S.opened.add(`fold:${key}`);
    return D.fold(key, "What it covers",
      h("textarea", {
        rows: 2, "aria-label": `What ${label} covers`,
        on: { input: (event) => { rule.description = event.target.value; touched(); } },
      }, rule.description || ""),
      h("p", { class: "hint" }, "The model picks one topic for each message from these descriptions."));
  }

  function topicRow(rule) {
    const isFallback = get(["triage", "fallback_category"]) === rule.name;
    const tests = S.cases.filter((c) => c.expected_category === rule.name).length;
    const label = D.topicLabel(rule.name);
    return h("tr", { class: "topic-row category" },
      cell(
        S.added.has(rule.name)
          ? h("input", {
            type: "text", maxlength: 40, spellcheck: "false", "aria-label": "Topic code name", value: rule.name, class: "mono",
            on: { change: (event) => renameCategory(rule, event.target.value.trim()) },
          })
          : h("span", { class: "rows__main" }, h("b", null, label), D.codeName(rule.name)),
        isFallback ? h("span", { class: "pill" }, "used if the model cannot be reached") : null,
        D.uncovered(rule.name) ? h("span", { class: "pill pill--warn" }, "no test case") : null,
        coverFold(rule, label),
        h("button", {
          type: "button", class: "link", disabled: isFallback,
          title: isFallback ? "Used if the model cannot be reached; choose another in the unsure row below" : undefined,
          "aria-label": `Remove topic ${label}`,
          on: { click: () => removeCategory(rule) },
        }, "Remove")),
      cell(choice(`Who answers ${label}`, TOPIC_CHOICES, whoOf(rule), (who) => { setWho(rule, who); touched(true); })),
      cell(testCount(tests)));
  }

  const flagged = (...flags) => S.cases.filter((c) => flags.some((flag) => c[flag])).length;

  function ruleRow(title, note, who, tests, extra) {
    return h("tr", { class: "rule-row" },
      cell(h("span", { class: "rows__main" }, h("b", null, title), h("span", { class: "muted" }, note)), extra),
      cell(who),
      cell(tests === null ? h("span", { class: "muted" }, "No test flag") : testCount(tests)));
  }

  function rulesRows() {
    const threshold = get(["triage", "confidence_threshold"]);
    const percent = typeof threshold === "number" ? Number((threshold * 100).toFixed(2)) : "";
    const names = D.categoryNames();
    const fixed = (text) => h("span", null, text);
    return [
      ruleRow("Refunds, discounts, disputes and any other money matter",
        "Money a person gave or plans to give, account details, and any other mention of money.",
        fixed("A person, for sensitive matters"), flagged("expected_mentions_money")),
      ruleRow("What something costs", "A question about a price the client publishes.",
        choice("Who answers what something costs", PRICE_CHOICES, get(["triage", "prices"]) || "always_hand_off",
          (value) => {
          // A version saved without the setting means the default; picking the default back stays that.
          const unset = get(["triage", "prices"], S.live.settings) === undefined && value === "always_hand_off";
          put(["triage", "prices"], unset ? "" : value);
          touched();
        }),
        flagged("expected_asks_listed_price"),
        h("div", { class: "field" },
          h("label", null, "Other published money topics"),
          h("textarea", {
            rows: 2, spellcheck: "false", "aria-label": "Other published money topics, one per line",
            on: {
              input: (event) => {
                put(["triage", "published_money_topics"], event.target.value.split("\n").map((line) => line.trim()).filter(Boolean));
                touched();
              },
            },
          }, (get(["triage", "published_money_topics"]) || []).join("\n")),
          h("p", { class: "hint" }, "One per line. Money questions whose answer the client publishes."))),
      ruleRow("The visitor asks for a person, or says the answer did not help", "Checked on every message.",
        fixed("A person"), flagged("expected_asks_for_human", "expected_says_unhelpful")),
      ruleRow("The assistant is unsure", "Below this, the message goes to a person.",
        fixed("A person"), null,
        h("div", { class: "field" },
          h("label", null, "Sure enough, at least (%)"),
          h("input", {
            type: "number", min: 1, max: 100, step: 1, "aria-label": "Confidence needed, as a percentage", value: percent,
            on: {
              input: (event) => {
                const raw = event.target.value.trim();
                // Only a whole percent from 1 to 100 is saved, so the draft holds what the box shows.
                const whole = /^\d+$/.test(raw) && Number(raw) >= 1 && Number(raw) <= 100;
                event.target.setCustomValidity(raw === "" || whole ? "" : "Use a whole number from 1 to 100.");
                if (raw !== "" && !whole) return;
                put(["triage", "confidence_threshold"], raw === "" ? "" : Number(raw) / 100);
                touched();
              },
            },
          }),
          h("label", null, "If the model cannot be reached, file under"),
          choice("Topic used if the model cannot be reached", names.map((n) => [n, D.topicLabel(n)]), get(["triage", "fallback_category"]),
            (value) => { put(["triage", "fallback_category"], value); touched(true); }))),
    ];
  }

  function tableCard() {
    const names = new Set(D.categoryNames());
    return D.draftCard("Who answers",
      "Each topic says who answers it. The model picks one topic for each message; code decides the rest from this table.",
      h("table", { class: "who-table" },
        h("thead", null, h("tr", null, h("th", null, "Topic"), h("th", null, "Who answers"), h("th", null, "Test cases"))),
        h("tbody", null,
          D.categories().map(topicRow),
          h("tr", { class: "add-row" }, h("td", { colspan: 3 }, h("button", {
            type: "button",
            on: {
              click: () => {
                let n = 1;
                while (names.has(`category_${n}`)) n += 1;
                const name = `category_${n}`;
                D.categories().push({ name, description: "" });
                S.added.add(name);
                touched(true);
              },
            },
          }, "Add a topic"))),
          h("tr", { class: "heading-row" }, h("th", { colspan: 3 }, "Whatever the topic")),
          h("tr", { class: "note-row" }, h("td", { colspan: 3, class: "hint" },
            "These rows come first: the service checks them in code before a topic's own choice. Two choices are settled earlier: a topic set to A person, for sensitive matters goes to a senior person whatever the rows below the money row say, and a topic set to Nobody is skipped before them. A channel set to Draft already holds every reply.")),
          rulesRows())));
  }

  D.define("who", {
    slices: [
      ["triage", "categories"], ["triage", "confidence_threshold"], ["triage", "fallback_category"],
      ["triage", "prices"], ["triage", "published_money_topics"], ["delivery", "approval_categories"],
    ],
    open(root) {
      D.fill(root, { topics: tableCard });
    },
  });
})();
