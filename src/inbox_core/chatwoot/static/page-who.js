// The Who answers page: one table. A row per topic says who answers it and how many test cases
// it has; under "Whatever the topic" the rules the service checks in code before the topic counts
// are rows of the same table. Everything is part of the one draft the bar under every page counts.
// A topic is read by its words, with its code name small beneath.
// "Goes to" is not part of the draft: it is read from Chatwoot's own automation rules, which assign
// a hand-off by the label the service puts on it (route-topic-<topic> or route-rule-<row>), and
// "Add a rule" makes one such rule in Chatwoot at once. inbox-core stores no team.
"use strict";

(() => {
  const D = window.InboxDraft;
  const { S, h, get, put, touched } = D;
  const C = () => window.InboxConsole;

  // What each choice writes: the same three settings the page edited before it became one table.
  // "drafts" is a topic the assistant answers and delivery.approval_categories names. "sensitive" is
  // a person with the topic's level at needs_executive, which the topic's Edit form ticks as "Must
  // not be missed"; the list shows it as "A person".
  const TOPIC_CHOICES = [
    ["assistant", "The assistant"],
    ["drafts", "The assistant drafts, a person sends"],
    ["person", "A person"],
    ["nobody", "Nobody"],
  ];
  const PRICE_CHOICES = [
    ["published_prices_only", "The assistant, from published prices only"],
    ["draft_for_approval", "The assistant drafts, a person sends"],
    ["always_hand_off", "A person"],
  ];
  const shownWho = (who) => (who === "sensitive" ? "person" : who);

  const approvalList = (settings) => get(["delivery", "approval_categories"], settings) || [];

  // derive_tier settles a topic whose escalates_to is needs_executive or skip before it looks at
  // auto_answer, so those two read as such whatever auto_answer says.
  function whoOf(rule, approval) {
    if (rule.escalates_to === "needs_executive") return "sensitive";
    if (rule.escalates_to === "skip") return "nobody";
    if (rule.auto_answer) return approval.includes(rule.name) ? "drafts" : "assistant";
    return "person";
  }

  const liveRule = (name) => (get(["triage", "categories"], S.live.settings) || []).find((c) => c.name === name);

  // The draft is compared with the live version as JSON. A choice other than the saved one can
  // never equal the saved topic, so it only sets or removes the two keys. Putting the saved
  // choice back restores the saved topic: those keys present or absent as saved, in the saved
  // order, and the name at its saved place in the approval list.
  function setWho(rule, who, keepTick) {
    const drafted = who === "drafts";
    // Choosing "A person" in the list keeps a topic's tick: the tick is its own control.
    if (keepTick && who === "person" && rule.escalates_to === "needs_executive") who = "sensitive";
    const answers = who === "assistant" || drafted;
    const live = liveRule(rule.name);
    if (live && whoOf(live, approvalList(S.live.settings)) === who) {
      const next = {};
      for (const key of [...Object.keys(live), ...Object.keys(rule)]) {
        if (key in next) continue;
        if (key === "auto_answer" || key === "escalates_to") { if (key in live) next[key] = live[key]; }
        else if (key in rule) next[key] = rule[key];
      }
      for (const key of Object.keys(rule)) delete rule[key];
      Object.assign(rule, next);
    } else {
      if (answers) rule.auto_answer = true; else delete rule.auto_answer;
      if (!answers) rule.escalates_to = who === "sensitive" ? "needs_executive" : who === "nobody" ? "skip" : "needs_admin";
      else if (rule.escalates_to === "skip" || rule.escalates_to === "needs_executive") rule.escalates_to = "needs_admin";
    }

    const before = approvalList();
    const approval = before.filter((name) => name !== rule.name);
    if (drafted) {
      const at = approvalList(S.live.settings).indexOf(rule.name);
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

  // ---- Goes to: Chatwoot's own automation rules ----

  // Read from Chatwoot each time the page opens; null until it answers.
  let routes = null;
  const DOWN = { available: false, problem: "Chatwoot could not be read.", routes: {}, teams: [], agents: [], automation_path: "" };

  async function loadRoutes() {
    const result = await S.api.call("GET", "/tab/assistant/settings/routes");
    routes = result.ok ? result.data : { ...DOWN, problem: (result.data && result.data.error) || DOWN.problem };
    D.redraw();
  }

  const automationUrl = () => {
    const origin = document.documentElement.dataset.chatwootOrigin || "";
    return routes && routes.automation_path ? origin + routes.automation_path : "";
  };

  function automationLink(text) {
    return h("a", {
      href: automationUrl(), target: "_blank", rel: "noopener",
      "aria-label": `${text}, open Chatwoot's Automation page`,
    }, text);
  }

  // "Support (team)" from the suggestions, or a bare name when only one of the two has it.
  function parseAssignee(raw) {
    const text = raw.trim();
    const m = /^(.*)\s+\((team|agent)\)$/.exec(text);
    return m ? { name: m[1].trim(), kind: m[2] } : { name: text, kind: undefined };
  }

  async function addRule(label, input, button) {
    const { name, kind } = parseAssignee(input.value);
    if (!name) { S.api.status("Type the name of a team or an agent first.", "error"); return; }
    button.disabled = true;
    const result = await S.api.call("POST", "/tab/assistant/settings/routes", { label, name, ...(kind ? { assignee_kind: kind } : {}) });
    button.disabled = false;
    if (result.status === 401) { S.api.signOut("Your session ended. Sign in again."); return; }
    if (!result.ok) {
      S.api.status((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`, "error");
      return;
    }
    routes = result.data;
    S.api.status("Rule added in Chatwoot. It is Chatwoot's now: change or remove it on its Automation page.", "ok");
    D.redraw();
  }

  function addRuleForm(label, rowName) {
    const list = `assignees-${label}`;
    const input = h("input", {
      type: "text", list, maxlength: 120, autocomplete: "off", placeholder: "Team or agent",
      "aria-label": `Team or agent for ${rowName}`,
    });
    const button = h("button", { type: "button" }, "Add a rule");
    button.addEventListener("click", () => addRule(label, input, button));
    return h("div", { class: "field" },
      input,
      h("datalist", { id: list },
        routes.teams.map((t) => h("option", { value: `${t.name} (team)` })),
        routes.agents.map((a) => h("option", { value: `${a.name} (agent)` }))),
      button,
      h("p", { class: "hint" }, "An agent is told when assigned. A team is told only when one of its members is online to be given the conversation."));
  }

  // The cell for a row a person answers or sends. ``applies`` is false when the row's current choice
  // never brings a person in, and ``whyNot`` then says so in words.
  // A rule that exists is always shown: a row the assistant answers still sends some hand-offs (no
  // answer, another language, a repeat), and an active rule assigns them.
  function goesTo(label, rowName, applies, whyNot) {
    const known = routes !== null && routes.available ? routes.routes[label] : undefined;
    if (!applies && !known) return h("span", { class: "muted" }, whyNot);
    if (routes === null) return h("span", { class: "muted" }, "Reading Chatwoot...");
    if (!routes.available) return h("span", { class: "muted" }, routes.problem);
    const found = routes.routes[label];
    if (found) {
      return h("span", null,
        automationLink(found.name || `a ${found.kind}`),
        h("span", { class: "muted" }, ` (${found.kind})`),
        found.rules > 1 ? h("p", { class: "hint" }, `${found.rules} rules assign this row. Remove the extras on Chatwoot's Automation page, or each may notify someone.`) : null);
    }
    return addRuleForm(label, rowName);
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

  // A new topic has no description yet, and a check refuses that, so its form starts open.
  function editFold(rule, label) {
    const key = `cover:${rule.name}`;
    if (!rule.description) S.opened.add(`fold:${key}`);
    const must = whoOf(rule, approvalList()) === "sensitive";
    return D.fold(key, "Edit",
      h("label", null, "What it covers"),
      h("textarea", {
        rows: 2, "aria-label": `What ${label} covers`,
        on: { input: (event) => { rule.description = event.target.value; touched(); } },
      }, rule.description || ""),
      h("p", { class: "hint" }, "The model picks one topic for each message from these descriptions."),
      h("label", { class: "check" },
        h("input", {
          type: "checkbox", "aria-label": `${label} must not be missed`, checked: must ? true : undefined,
          on: { change: (event) => { setWho(rule, event.target.checked ? "sensitive" : "person"); touched(true); } },
        }),
        " Must not be missed"),
      h("p", { class: "hint" },
        "A message in this topic always goes to a person, ahead of the confidence and language checks, and is marked as needing a senior person. Ticking it makes this topic's answer A person."));
  }

  function topicRow(rule) {
    const who = whoOf(rule, approvalList());
    const isFallback = get(["triage", "fallback_category"]) === rule.name;
    const tests = S.cases.filter((c) => c.expected_category === rule.name).length;
    const label = D.topicLabel(rule.name);
    return h("tr", { class: "topic-row" },
      cell(
        S.added.has(rule.name)
          ? h("input", {
            type: "text", maxlength: 40, spellcheck: "false", "aria-label": "Topic code name", value: rule.name, class: "mono",
            on: { change: (event) => renameCategory(rule, event.target.value.trim()) },
          })
          : h("span", { class: "rows__main" }, h("b", null, label), D.codeName(rule.name)),
        isFallback ? h("span", { class: "pill" }, "used if the model cannot be reached") : null,
        D.uncovered(rule.name) ? h("span", { class: "pill pill--warn" }, "no test case") : null,
        editFold(rule, label),
        h("button", {
          type: "button", class: "link", disabled: isFallback,
          title: isFallback ? "Used if the model cannot be reached; choose another in the unsure row below" : undefined,
          "aria-label": `Remove topic ${label}`,
          on: { click: () => removeCategory(rule) },
        }, "Remove")),
      cell(choice(`Who answers ${label}`, TOPIC_CHOICES, shownWho(whoOf(rule, approvalList())), (who) => { setWho(rule, who, true); touched(true); })),
      cell(goesTo(`route-topic-${rule.name}`, label, ["drafts", "person", "sensitive"].includes(who),
        who === "nobody" ? "Nobody: skipped" : "The assistant answers")),
      cell(testCount(tests)));
  }

  const flagged = (...flags) => S.cases.filter((c) => flags.some((flag) => c[flag])).length;

  function ruleRow(title, note, who, tests, extra, going) {
    return h("tr", { class: "rule-row" },
      cell(h("span", { class: "rows__main" }, h("b", null, title), h("span", { class: "muted" }, note)), extra),
      cell(who),
      cell(going || null),
      cell(tests === null ? h("span", { class: "muted" }, "No test flag") : testCount(tests)));
  }

  function rulesRows() {
    const threshold = get(["triage", "confidence_threshold"]);
    const percent = typeof threshold === "number" ? Number((threshold * 100).toFixed(2)) : "";
    const names = D.categoryNames();
    const prices = get(["triage", "prices"]) || "always_hand_off";
    const fixed = (text) => h("span", null, text);
    return [
      ruleRow("Refunds, discounts, disputes and any other money matter",
        "Money a person gave or plans to give, account details, and any other mention of money.",
        fixed("A person"), flagged("expected_mentions_money"), null,
        goesTo("route-rule-money", "refunds, discounts and disputes", true)),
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
          h("p", { class: "hint" }, "One per line. Money questions whose answer the client publishes.")),
        goesTo("route-rule-price", "what something costs", prices === "draft_for_approval",
          prices === "always_hand_off" ? "Goes where the money row goes" : "The assistant answers")),
      ruleRow("The visitor asks for a person, or says the answer did not help", "Checked on every message.",
        fixed("A person"), flagged("expected_asks_for_human", "expected_says_unhelpful"), null,
        goesTo("route-rule-person", "asking for a person", true)),
      ruleRow("The assistant is unsure", "Below this, the message goes to a person.",
        fixed("A person"), null,
        h("div", { class: "field" },
          h("label", null, "Sure enough, at least (%)"),
          h("input", {
            type: "number", min: 1, max: 100, step: 1, "aria-label": "Confidence needed, as a percentage", value: percent,
            on: {
              input: (event) => {
                const raw = event.target.value.trim();
                // Only a whole percent from 1 to 100 is saved; a refused value is replaced by the
                // saved one when the box is left, so the box never keeps what the draft does not.
                const whole = /^\d+$/.test(raw) && Number(raw) >= 1 && Number(raw) <= 100;
                event.target.setCustomValidity(raw === "" || whole ? "" : "Use a whole number from 1 to 100.");
                if (raw !== "" && !whole) return;
                put(["triage", "confidence_threshold"], raw === "" ? "" : Number(raw) / 100);
                touched();
              },
              change: (event) => {
                if (event.target.checkValidity()) return;
                event.target.setCustomValidity("");
                const saved = get(["triage", "confidence_threshold"]);
                event.target.value = typeof saved === "number" ? Number((saved * 100).toFixed(2)) : "";
              },
            },
          }),
          h("label", null, "If the model cannot be reached, file under"),
          choice("Topic used if the model cannot be reached", names.map((n) => [n, D.topicLabel(n)]), get(["triage", "fallback_category"]),
            (value) => { put(["triage", "fallback_category"], value); touched(true); })),
        goesTo("route-rule-unsure", "the assistant being unsure", true)),
    ];
  }

  function tableCard() {
    const names = new Set(D.categoryNames());
    return D.draftCard("Who answers",
      "Each topic says who answers it. The model picks one topic for each message; code decides the rest from this table.",
      h("table", { class: "who-table" },
        h("thead", null, h("tr", null, h("th", null, "Topic"), h("th", null, "Who answers"), h("th", null, "Goes to"), h("th", null, "Test cases"))),
        h("tbody", null,
          D.categories().map(topicRow),
          h("tr", { class: "add-row" }, h("td", { colspan: 4 }, h("button", {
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
          h("tr", { class: "heading-row" }, h("th", { colspan: 4 }, "Whatever the topic")),
          h("tr", { class: "note-row" }, h("td", { colspan: 4, class: "hint" },
            "These rows come first: the service checks them in code before a topic's own choice. Two choices are settled earlier: a topic ticked Must not be missed goes to a person whatever the rows below the money row say, and a topic set to Nobody is skipped before them. A channel set to Draft already holds every reply. Goes to is read from Chatwoot's automation rules: the service labels each hand-off with the row that decided it, and the rule for that label assigns it. Change or remove a rule on Chatwoot's Automation page.")),
          rulesRows())));
  }

  D.define("who", {
    slices: [
      ["triage", "categories"], ["triage", "confidence_threshold"], ["triage", "fallback_category"],
      ["triage", "prices"], ["triage", "published_money_topics"], ["delivery", "approval_categories"],
    ],
    open(root) {
      routes = null;
      D.fill(root, { topics: tableCard });
      loadRoutes();
    },
  });
})();
