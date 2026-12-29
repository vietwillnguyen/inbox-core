// The Who answers page: which topics the assistant answers and which go to a person, the
// confidence it needs, what it does about prices, and which answers wait for approval. All of it is
// part of the one draft that the bar under every page counts; what the running version does today
// is shown read only. A topic is read by its words, with its code name small beneath.
"use strict";

(() => {
  const D = window.InboxDraft;
  const { S, h, get, put, label, languages, textField, numberField, selectField, listField, field, uid, touched } = D;
  const C = () => window.InboxConsole;
  const $ = (id) => document.getElementById(id);
  const el = (...args) => C().el(...args);
  const loadView = (...args) => C().loadView(...args);

  const WHO = [
    ["assistant", "The assistant answers"],
    ["needs_admin", "A person answers (administrator)"],
    ["needs_executive", "A person answers (executive)"],
    ["skip", "Ignored: not written by a person"],
  ];
  const PRICES = [
    ["always_hand_off", "Always hand to a person"],
    ["published_prices_only", "Answer published prices only"],
    ["draft_for_approval", "Draft an answer for a person to approve"],
  ];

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

  function renameCategory(rule, name) {
    if (!name || name === rule.name) return;
    S.added.delete(rule.name);
    S.added.add(name);
    for (const entry of S.cases) if (entry.expected_category === rule.name) entry.expected_category = name;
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

  function topicCard(rule) {
    const isFallback = get(["triage", "fallback_category"]) === rule.name;
    const tests = S.cases.filter((c) => c.expected_category === rule.name).length;
    const id = uid();
    return h(
      "li", { class: "category" },
      h("div", { class: "category__head" },
        S.added.has(rule.name)
          ? h("input", {
            type: "text", maxlength: 40, spellcheck: "false", "aria-label": "Topic code name", value: rule.name, class: "mono",
            on: { change: (event) => renameCategory(rule, event.target.value.trim()) },
          })
          : h("span", { class: "rows__main" }, h("b", null, D.topicLabel(rule.name)), D.codeName(rule.name)),
        isFallback ? h("span", { class: "pill" }, "used when unsure") : null,
        D.uncovered(rule.name) ? h("span", { class: "pill pill--warn" }, "no test case") : null,
        h("button", {
          type: "button", class: "link", disabled: isFallback,
          title: isFallback ? "Used when the assistant is unsure; choose another under When the assistant answers first" : undefined,
          "aria-label": `Remove topic ${D.topicLabel(rule.name)}`,
          on: { click: () => removeCategory(rule) },
        }, "Remove")),
      field(`${id}-w`, "Who answers", h("select", { id: `${id}-w`, on: { change: (event) => { setWho(rule, event.target.value); touched(true); } } },
        WHO.map(([value, name]) => h("option", { value, selected: whoOf(rule) === value }, name)))),
      field(`${id}-d`, "What it covers", h("textarea", {
        id: `${id}-d`, rows: 2, on: { input: (event) => { rule.description = event.target.value; touched(); } },
      }, rule.description || ""), "The model picks one topic for each message from these descriptions."),
      h("p", { class: "hint" }, `${tests} ${tests === 1 ? "test" : "tests"} for this topic. `,
        h("button", { type: "button", class: "link", "data-go": "test", on: { click: () => C().go("test") } }, "Open them on the Test page")));
  }

  function topicsCard() {
    const names = new Set(D.categoryNames());
    return D.draftCard("Topics", "The model picks one topic for each message; code decides who answers from this table. Each topic's test cases are on the Test page.",
      S.report && S.report.golden_fit && S.report.golden_fit.uncovered.length
        ? h("p", { class: "note note--warn" }, `Topics with no test case: ${S.report.golden_fit.uncovered.map(D.topicLabel).join(", ")}.`)
        : null,
      h("ul", { class: "rows rows--cards" }, D.categories().map(topicCard)),
      h("div", { class: "row" }, h("button", {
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
      }, "Add a topic")));
  }

  function answeringCard() {
    const approval = get(["delivery", "approval_categories"]) || [];
    const toggle = (value, on) => {
      const set = new Set(approval);
      if (on) set.add(value); else set.delete(value);
      put(["delivery", "approval_categories"], [...set]);
      touched();
    };
    return D.draftCard("When the assistant answers", null,
      numberField(["triage", "confidence_threshold"], "Confidence needed", { min: 0, max: 1, step: 0.05, hint: "Below this, the assistant hands the message to a person. Empty uses the service's own default." }),
      selectField(["triage", "fallback_category"], "When unsure, use", D.categoryNames().map((n) => [n, D.topicLabel(n)])),
      h("fieldset", { class: "group" },
        h("legend", null, "Topics whose answer waits for approval"),
        h("p", { class: "hint" }, "Even where the assistant answers on its own, these are held as drafts."),
        D.categoryNames().map((name) => h("label", { class: "choice" }, h("input", {
          type: "checkbox", checked: approval.includes(name),
          on: { change: (event) => toggle(name, event.target.checked) },
        }), D.topicLabel(name)))));
  }

  function pricesCard() {
    return D.draftCard("Questions about prices", null,
      selectField(["triage", "prices"], "Price questions", PRICES),
      listField(["triage", "published_money_topics"], "Published money topics", "One per line. Refunds, discounts and disputes always go to a person."));
  }

  // What the running version does today, from its own configuration.
  function renderRunning(data) {
    const groups = $("responses-groups");
    groups.replaceChildren();
    for (const group of data.groups) {
      const card = el("section", "card");
      const head = el("div", "draft__head");
      head.appendChild(el("h2", "", group.label));
      head.appendChild(el("span", "pill", String(group.categories.length)));
      card.appendChild(head);
      card.appendChild(el("p", "muted", group.note));
      const list = el("ul", "rows");
      for (const category of group.categories) {
        const row = el("li", "rows__item");
        const main = el("div", "rows__main");
        main.appendChild(el("b", "", D.topicLabel(category.name)));
        main.appendChild(el("span", "muted", category.description));
        main.appendChild(el("span", "muted mono code-name", category.name));
        row.appendChild(main);
        list.appendChild(row);
      }
      if (!group.categories.length) list.appendChild(el("li", "muted", "No topic."));
      card.appendChild(list);
      groups.appendChild(card);
    }
    const threshold = data.confidence_threshold;
    if (typeof threshold === "number") {
      groups.appendChild(el("p", "muted", `The assistant answers only when the model is at least ${Math.round(threshold * 100)}% sure of the topic, and only in a language this client lists.`));
    }
    $("responses-prices").textContent = data.money.prices_text;
    $("responses-senior").textContent = data.money.always_senior;
    const topics = $("responses-topics");
    topics.replaceChildren();
    for (const topic of data.money.topics) topics.appendChild(el("li", "rows__item", topic));
    if (!data.money.topics.length) topics.appendChild(el("li", "muted", "None. Every mention of money goes to a person."));
  }

  D.define("who", {
    slices: [
      ["triage", "categories"], ["triage", "confidence_threshold"], ["triage", "fallback_category"],
      ["triage", "prices"], ["triage", "published_money_topics"], ["delivery", "approval_categories"],
    ],
    async open(root) {
      D.fill(root, { topics: topicsCard, answering: answeringCard, prices: pricesCard });
      await loadView("/tab/assistant/responses", renderRunning);
    },
  });
})();
