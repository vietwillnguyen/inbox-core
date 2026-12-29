// The Test page: try a message, the test cases the publish test replays, and the known questions.
// Try a message changes nothing. The test cases and known questions are part of the one draft that
// the bar under every page counts. The wording "golden" is kept where the service's own checks use it.
"use strict";

(() => {
  const D = window.InboxDraft;
  const { S, h, get, put, label, languages, field, uid, touched } = D;
  const C = () => window.InboxConsole;
  const $ = (id) => document.getElementById(id);
  const call = (...args) => C().call(...args);
  const status = (...args) => C().status(...args);
  const expired = (...args) => C().expired(...args);
  const el = (...args) => C().el(...args);

  const TIERS = ["auto_answer", "needs_admin", "needs_executive", "skip"];
  // The signals a case expects; with the topic and language they decide its tier in code.
  const FLAGS = [
    ["expected_asks_for_human", "asks for a person"],
    ["expected_mentions_money", "mentions money or a commitment"],
    ["expected_asks_listed_price", "asks a listed price"],
    ["expected_asks_published_money", "asks about a published money topic"],
    ["expected_says_unhelpful", "says the last answer did not help"],
    ["expected_repeats_question", "repeats an earlier question"],
  ];
  const MAX_QUESTIONS = 3;
  const clone = D.clone;

  function defaultTier(name) {
    const rule = D.categories().find((c) => c.name === name);
    if (!rule) return "needs_admin";
    return rule.auto_answer ? "auto_answer" : rule.escalates_to || "needs_admin";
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
    const fit = D.fitOf(entry.id);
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
        h("span", { class: "rows__main" }, h("b", null, (entry.text || "A new test").slice(0, 60) + ((entry.text || "").length > 60 ? "..." : "")), D.codeName(entry.id)),
        fit && !fit.problems.length ? h("span", { class: "pill pill--code" }, `fits: ${label(fit.tier)}`) : null,
        h("button", { type: "button", class: "link", "aria-label": `Remove test ${(entry.text || entry.id).slice(0, 40)}`, on: { click: () => { S.cases = S.cases.filter((c) => c !== entry); touched(true); } } }, "Remove")),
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
  function addCase(category) {
    const language = languages()[0] || "en";
    S.cases.push({ id: caseId(category, language), language, text: "", expected_category: category, expected_tier: defaultTier(category) });
    S.opened.add(category);
    touched(true);
  }

  function testsCard() {
    const names = new Set(D.categoryNames());
    const orphans = S.cases.filter((c) => !names.has(c.expected_category));
    return D.draftCard("Test cases", "Messages each topic should catch. The golden-set test replays them against the draft, and must pass before a change that lets the assistant answer more is published.",
      S.report && S.report.golden_fit && S.report.golden_fit.uncovered.length
        ? h("p", { class: "note note--warn" }, `Topics with no test case: ${S.report.golden_fit.uncovered.map(D.topicLabel).join(", ")}.`)
        : null,
      D.categories().map((rule) => {
        const cases = S.cases.filter((c) => c.expected_category === rule.name);
        const open = S.opened.has(rule.name);
        return h("div", { class: "cases" },
          h("button", {
            type: "button", class: "link", "aria-expanded": String(open),
            on: { click: () => { if (open) S.opened.delete(rule.name); else S.opened.add(rule.name); D.redraw(); } },
          }, `${open ? "Hide" : "Show"} tests for ${D.topicLabel(rule.name)} (${cases.length})`),
          open ? [
            h("ul", { class: "rows" }, cases.map(caseCard)),
            h("div", { class: "row" }, h("button", { type: "button", on: { click: () => addCase(rule.name) } }, "Add a test")),
          ] : null);
      }),
      orphans.length
        ? h("div", { class: "note note--warn" },
          h("p", null, "These test cases name a topic that no longer exists. Remove them, or add the topic back on the Who answers page."),
          h("ul", { class: "rows" }, orphans.map(caseCard)))
        : null);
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

  function knownCard() {
    const questions = smokeQuestions();
    const edit = (index, change) => { const list = smokeQuestions().map(clone); change(list[index]); writeQuestions(list); touched(); };
    return D.draftCard("Known questions", `Each is asked, and its answer must contain the words you list, at every check and publish, and the host's channel check asks the version that is running. Up to ${MAX_QUESTIONS}.`,
      h("ul", { class: "rows rows--cards" }, questions.map((entry, index) => {
        const id = uid();
        return h("li", { class: "category" },
          h("div", { class: "category__head" }, h("b", null, entry.question ? entry.question.slice(0, 60) : `Question ${index + 1}`),
            h("button", { type: "button", class: "link", "aria-label": `Remove question ${index + 1}`, on: { click: () => { const list = smokeQuestions(); list.splice(index, 1); writeQuestions(list); touched(true); } } }, "Remove")),
          field(`${id}-q`, "Question", h("input", { id: `${id}-q`, type: "text", maxlength: 300, value: entry.question, on: { input: (event) => edit(index, (q) => { q.question = event.target.value; }) } })),
          field(`${id}-a`, "The answer must contain", h("textarea", { id: `${id}-a`, rows: 2, on: { input: (event) => edit(index, (q) => { q.answer_contains = event.target.value.split("\n").map((l) => l.trim()).filter(Boolean); }) } }, (entry.answer_contains || []).join("\n")), "One phrase per line."));
      })),
      h("div", { class: "row" }, h("button", {
        type: "button", disabled: questions.length >= MAX_QUESTIONS,
        on: { click: () => { writeQuestions([...smokeQuestions(), { question: "", answer_contains: [] }]); touched(true); } },
      }, "Add a question")));
  }

  async function fillTryInboxes() {
    const select = $("try-inbox");
    if (select.dataset.filled) return;
    const result = await call("GET", "/tab/assistant/overview");
    if (!result.ok) return;
    select.dataset.filled = "yes";
    for (const inbox of result.data.inboxes) {
      const option = el("option", "", `${inbox.name} (${inbox.mode}, inbox ${inbox.inbox_id})`);
      option.value = String(inbox.inbox_id);
      select.appendChild(option);
    }
  }

  function renderTrial(data) {
    $("try-result").hidden = false;
    $("try-outcome").textContent = data.outcome_text;
    C().renderSteps($("try-steps"), data.steps);
    $("try-reply-wrap").hidden = !data.reply;
    $("try-reply").textContent = data.reply;
    $("try-disclosure").hidden = !data.disclosure;
    $("try-disclosure").textContent = data.disclosure ? "It would open with: " + data.disclosure : "";
  }

  $("try-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("try-button");
    button.disabled = true;
    status("Trying the message...");
    const inbox = $("try-inbox").value;
    const body = { text: $("try-text").value };
    if (inbox) body.inbox_id = Number(inbox);
    const result = await call("POST", "/tab/assistant/try", body);
    button.disabled = false;
    if (result.status === 401) { expired(true); return; }
    if (!result.ok) {
      status((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`, "error");
      return;
    }
    status("Nothing was sent or stored.", "ok");
    renderTrial(result.data);
  });

  D.define("test", {
    slices: [["smoke"]],
    changed: () => !D.same(S.cases, S.live.golden_cases),
    async open(root) {
      D.fill(root, { tests: testsCard, known: knownCard });
      await fillTryInboxes();
    },
  });
})();
