// The Test page, written for the person who runs the assistant: try a message, keep one as a test,
// and one table of every test the console holds. There are two kinds. A sorting test is a message
// with the topic it should go to and who should answer (a golden case in the service). An answer
// check is a known question with phrases its answer must contain (a smoke question). Both are part
// of the one draft the bar under every page counts; what the last run got comes from the service.
"use strict";

(() => {
  const D = window.InboxDraft;
  const { S, h, label, languages, langName, field, uid, touched } = D;
  const C = () => window.InboxConsole;
  const $ = (id) => document.getElementById(id);
  const call = (...args) => C().call(...args);
  const status = (...args) => C().status(...args);
  const expired = (...args) => C().expired(...args);
  const el = (...args) => C().el(...args);

  const MAX_CHECKS = 3;
  const OTHER = "Another language";
  const WHO = [
    ["auto_answer", "The assistant"],
    ["needs_admin", "A person on your team"],
    ["needs_executive", "A senior person"],
    ["skip", "No one: it is left alone"],
  ];
  const MODES = {
    off: "Off: nothing is sent",
    draft: "Draft: a person sends every reply",
    auto: "Auto: replies are sent at once",
  };
  // What a message does. With the topic and language these decide who answers, in code.
  const FLAGS = [
    ["expected_asks_for_human", "asks for a person"],
    ["expected_mentions_money", "mentions money or a commitment"],
    ["expected_asks_listed_price", "asks a listed price"],
    ["expected_asks_published_money", "asks about a published money topic"],
    ["expected_says_unhelpful", "says the last answer did not help"],
    ["expected_repeats_question", "repeats an earlier question"],
  ];
  const who = (tier) => (WHO.find(([key]) => key === tier) || [tier, label(tier)])[1];
  const when = (iso) => new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  const plural = (count, one) => `${count} ${one}${count === 1 ? "" : "s"}`;

  // The service's record of the newest finished run, and the digest of the running tests.
  let last = null;
  let filter = "all";
  // The form in place: { kind: "sort" | "check", at: the entry being edited or null, ... typed values }.
  let form = null;
  let formProblem = "";

  const defaultTier = (name) => {
    const rule = D.categories().find((c) => c.name === name);
    if (!rule) return "needs_admin";
    return rule.auto_answer ? "auto_answer" : rule.escalates_to || "needs_admin";
  };

  function caseId(category, language) {
    const taken = new Set(S.cases.map((c) => c.id));
    for (let n = 1; ; n += 1) {
      const id = `${category}-${language}-${n}`;
      if (!taken.has(id)) return id;
    }
  }

  // ---- every test as one row ------------------------------------------------------------------

  const answerChecks = () => D.smokeQuestions();
  // An answer check is found by its place in the list: the single-question form is rebuilt on every read.
  const isOpen = (row) => Boolean(form && form.kind === row.kind && (row.kind === "check" ? form.number === row.number : form.at === row.entry));

  function rows() {
    const sorting = S.cases.map((entry) => ({ kind: "sort", entry }));
    const checks = answerChecks().map((entry, index) => ({ kind: "check", entry, number: index + 1 }));
    return [...sorting, ...checks];
  }

  // What stops the sorting tests from being scored together: the service needs a test for every
  // topic, and something the answer must mention for each test the assistant answers.
  function gaps() {
    const covered = new Set(S.cases.map((c) => c.expected_category));
    return {
      topics: D.categoryNames().filter((name) => !covered.has(name)),
      unfinished: S.cases.filter((c) => c.expected_tier === "auto_answer" && !(c.must_mention || []).length),
    };
  }

  // Why a finished run scored no sorting test, in the run's own words.
  function unscoredWhy(run) {
    const said = `${run.check.detail || ""} ${(run.check.problems || []).join(" ")}`;
    if (/no judge/.test(said)) return "this service has no judge to score answers";
    if (/did not finish|stopped|could not be run/.test(said)) return "the run did not finish, so run the tests again";
    if (/no golden set/.test(said)) return "there are no sorting tests to run";
    if (/has no .*cases?\b/.test(said)) return "every topic needs a test, and some have none yet";
    if (/does not fit/.test(said)) return "a test does not fit the draft, so none could be scored";
    const gap = gaps();
    if (gap.topics.length || gap.unfinished.length) return "the tests do not cover every topic yet, or one lacks what the answer must mention";
    return "the run scored none of them";
  }

  // Whether what the last run got is for the tests on screen: its digest is the digest of the draft
  // as last checked, or of the running version when the draft holds no change.
  function isStale(run) {
    if (S.report && S.report.digest) return S.report.digest !== run.digest;
    return D.dirty() || last.digest !== run.digest;
  }

  // What the last run got for a row: { state: "none" | "ok" | "failed", words }.
  function gotOf(row) {
    if (row.kind === "check") return gotOfCheck(row);
    const run = last && last.last_run;
    const result = run && run.check && (run.check.cases || []).find((c) => c.id === row.entry.id);
    if (!run || !run.check) return { state: "none", words: "Not run yet" };
    if (!(run.check.cases || []).length) return { state: "none", words: `Not scored: ${unscoredWhy(run)}` };
    if (!result) return { state: "none", words: "Not in the last run" };
    if (result.ok) return { state: "ok", words: `Right: ${D.topicLabel(result.topic)}, ${who(result.tier).toLowerCase()}` };
    const parts = [];
    if (!result.topic) parts.push("The model could not be reached for it");
    else {
      if (result.topic !== row.entry.expected_category) parts.push(`Got the topic ${D.topicLabel(result.topic)}`);
      if (result.tier !== row.entry.expected_tier) parts.push(`${who(result.tier)} would answer`);
    }
    if (result.answer === "failed") parts.push("the answer was judged not right for your knowledge");
    else if (result.answer === "refused") parts.push("the assistant handed it to a person instead of answering");
    else if (result.answer === "error") parts.push("the answer could not be judged");
    const said = parts.map((part, i) => (i ? part.charAt(0).toLowerCase() + part.slice(1) : part));
    return { state: "failed", words: said.length ? `${said.join("; ")}.` : "Did not match." };
  }

  function gotOfCheck(row) {
    const known = S.report && S.report.checks.find((c) => c.name === "known_questions");
    if (known && known.status !== "skipped") {
      const bad = (known.problems || []).find((p) => p.startsWith(`question ${row.number} `));
      if (bad) return { state: "failed", words: `${bad.replace(/^question \d+ /, "The question ")}.` };
      return { state: "ok", words: "Answered with every phrase" };
    }
    const run = last && last.last_run;
    const found = run && run.check && (run.check.answer_checks || []).find((c) => c.number === row.number);
    if (!found || found.status === "skipped") return { state: "none", words: found ? "Not asked: delivery is off" : "Not run yet" };
    return found.status === "passed"
      ? { state: "ok", words: "Answered with every phrase" }
      : { state: "failed", words: "The answer left out a phrase, or would go to a person" };
  }

  function expectedOf(row) {
    const e = row.entry;
    if (row.kind === "check") return [`The answer must contain: ${(e.answer_contains || []).join("; ") || "nothing yet"}`];
    const lines = [`${D.topicLabel(e.expected_category)} · ${who(e.expected_tier)}`];
    if ((e.must_mention || []).length) lines.push(`Must mention: ${e.must_mention.join("; ")}`);
    if ((e.must_not_answer || []).length) lines.push(`Must not say: ${e.must_not_answer.join("; ")}`);
    return lines;
  }

  const textOf = (row) => (row.kind === "check" ? row.entry.question : row.entry.text) || "";
  const short = (text) => (text.length > 90 ? `${text.slice(0, 90)}...` : text);

  // ---- the form: one for adding, the same for editing -------------------------------------------

  function openForm(row) {
    formProblem = "";
    if (!row) {
      const topic = (D.categoryNames()[0]) || "";
      form = { kind: "sort", at: null, text: "", language: languages()[0] || "en", category: topic, tier: defaultTier(topic), flags: {}, mention: "", forbid: "", question: "", phrases: "", every: false };
    } else if (row.kind === "sort") {
      const e = row.entry;
      form = { kind: "sort", at: e, text: e.text || "", language: e.language, category: e.expected_category, tier: e.expected_tier, flags: Object.fromEntries(FLAGS.filter(([k]) => e[k]).map(([k]) => [k, true])), mention: (e.must_mention || []).join("\n"), forbid: (e.must_not_answer || []).join("\n"), question: "", phrases: "", every: false };
    } else {
      const e = row.entry;
      form = { kind: "check", at: e, number: row.number, text: "", language: "", category: "", tier: "", flags: {}, mention: "", forbid: "", question: e.question || "", phrases: (e.answer_contains || []).join("\n"), every: true };
    }
    D.redraw();
  }

  const lines = (text) => text.split("\n").map((line) => line.trim()).filter(Boolean);

  function saveForm() {
    const f = form;
    if (f.kind === "check") {
      const phrases = lines(f.phrases);
      if (!f.question.trim()) { formProblem = "Type the question to ask at every publish."; return D.redraw(); }
      if (!phrases.length) { formProblem = "Add at least one phrase the answer must contain."; return D.redraw(); }
      if (!f.at && answerChecks().length >= MAX_CHECKS) { formProblem = `Only ${MAX_CHECKS} questions can be asked at every publish. Remove one first.`; return D.redraw(); }
      const entry = { question: f.question.trim(), answer_contains: phrases };
      const list = answerChecks().map((q, index) => (f.at && index + 1 === f.number ? entry : q));
      if (!f.at) list.push(entry);
      D.writeQuestions(list);
    } else {
      if (!f.text.trim()) { formProblem = "Type the message a visitor might send."; return D.redraw(); }
      if (!f.category) { formProblem = "Pick the topic it should go to."; return D.redraw(); }
      if (f.tier === "auto_answer" && !lines(f.mention).length) { formProblem = "When the assistant answers, say what the answer must mention, so the test has something to look for."; return D.redraw(); }
      const entry = f.at || { id: caseId(f.category, f.language) };
      entry.text = f.text.trim();
      entry.language = f.language;
      entry.expected_category = f.category;
      entry.expected_tier = f.tier;
      for (const [key] of FLAGS) { if (f.flags[key]) entry[key] = true; else delete entry[key]; }
      const mention = lines(f.mention);
      const forbid = lines(f.forbid);
      if (mention.length) entry.must_mention = mention; else delete entry.must_mention;
      if (forbid.length) entry.must_not_answer = forbid; else delete entry.must_not_answer;
      if (!f.at) S.cases.push(entry);
    }
    form = null;
    formProblem = "";
    touched(true);
  }

  function formCard() {
    const f = form;
    const id = uid();
    const set = (key) => (event) => { f[key] = event.target.value; };
    const editing = Boolean(f.at);
    const full = !editing && answerChecks().length >= MAX_CHECKS;
    const names = D.categoryNames();
    const topics = [...new Set([...names, f.category].filter(Boolean))];
    return h("form", { class: "form form--inline", id: "test-form", autocomplete: "off", on: { submit: (event) => { event.preventDefault(); saveForm(); } } },
      h("h3", null, editing ? "Edit this test" : "Add a test"),
      editing ? null : h("label", { class: "choice" }, h("input", {
        type: "checkbox", id: `${id}-every`, checked: f.kind === "check", disabled: full ? true : undefined,
        on: { change: (event) => { f.kind = event.target.checked ? "check" : "sort"; formProblem = ""; D.redraw(); } },
      }), "Ask it at every publish"),
      editing ? null : h("p", { class: "hint" }, full
        ? `Already ${MAX_CHECKS} questions are asked at every publish.`
        : "The question is asked, and its answer checked, each time you check or publish. Up to 3."),
      f.kind === "check"
        ? [
          field(`${id}-q`, "The question", h("input", { id: `${id}-q`, type: "text", maxlength: 300, value: f.question, on: { input: set("question") } })),
          field(`${id}-p`, "The answer must contain", h("textarea", { id: `${id}-p`, rows: 3, on: { input: set("phrases") } }, f.phrases), "One phrase per line."),
        ]
        : [
          field(`${id}-x`, "A message a visitor might send", h("textarea", { id: `${id}-x`, rows: 3, maxlength: 2000, on: { input: set("text") } }, f.text)),
          h("div", { class: "grid2" },
            field(`${id}-l`, "Language", h("select", { id: `${id}-l`, on: { change: set("language") } },
              [...new Set([...languages(), "other", f.language])].map((code) => h("option", { value: code, selected: code === f.language }, code === "other" ? OTHER : langName(code) === code ? code : `${langName(code)} (${code})`)))),
            field(`${id}-t`, "It should go to the topic", h("select", { id: `${id}-t`, on: { change: (event) => { f.category = event.target.value; f.tier = defaultTier(f.category); D.redraw(); } } },
              topics.map((name) => h("option", { value: name, selected: name === f.category }, names.includes(name) ? D.topicLabel(name) : `${D.topicLabel(name)} (no longer a topic)`)))),
            field(`${id}-w`, "Who should answer", h("select", { id: `${id}-w`, on: { change: set("tier") } },
              WHO.map(([key, text]) => h("option", { value: key, selected: key === f.tier }, text))))),
          h("fieldset", { class: "group" },
            h("legend", null, "What the message does"),
            FLAGS.map(([key, text]) => h("label", { class: "choice" }, h("input", {
              type: "checkbox", checked: Boolean(f.flags[key]),
              on: { change: (event) => { if (event.target.checked) f.flags[key] = true; else delete f.flags[key]; } },
            }), text))),
          field(`${id}-m`, f.tier === "auto_answer" ? "The answer must mention" : "The answer must mention (optional)", h("textarea", { id: `${id}-m`, rows: 2, on: { input: set("mention") } }, f.mention), "One phrase per line."),
          field(`${id}-n`, "The answer must not say (optional)", h("textarea", { id: `${id}-n`, rows: 2, on: { input: set("forbid") } }, f.forbid), "One phrase per line."),
        ],
      formProblem ? h("p", { class: "note note--warn", role: "alert" }, formProblem) : null,
      h("div", { class: "row" },
        h("button", { type: "submit", class: "primary" }, editing ? "Save the change" : "Add the test"),
        h("button", { type: "button", on: { click: () => { form = null; formProblem = ""; D.redraw(); } } }, "Cancel")));
  }

  // ---- the table ----------------------------------------------------------------------------------

  function remove(row) {
    if (isOpen(row)) form = null;
    // Answer checks are numbered by place: removing an earlier one moves the open form with its question.
    if (form && form.kind === "check" && row.kind === "check" && form.number > row.number) form.number -= 1;
    if (row.kind === "check") D.writeQuestions(answerChecks().filter((_, index) => index + 1 !== row.number));
    else S.cases = S.cases.filter((c) => c !== row.entry);
    touched(true);
  }

  function lastRunLine() {
    const run = last && last.last_run;
    if (!run) return "No run yet. Run all the tests to see what each one gets.";
    const cases = run.check.cases || [];
    const checks = (run.check.answer_checks || []).filter((c) => c.status !== "skipped");
    const total = cases.length + checks.length;
    const at = `Last run, ${when(run.started_at)}`;
    if (!total) return `${at}: nothing was scored: ${unscoredWhy(run)}.`;
    const bad = cases.filter((c) => !c.ok).length + checks.filter((c) => c.status === "failed").length;
    const stale = isStale(run) ? " Your tests have changed since, so run them again." : "";
    const unscored = cases.length ? "" : ` The sorting tests were not scored: ${unscoredWhy(run)}.`;
    return `${at}: ${plural(total, "test")}, ${bad ? `${bad} failed` : "all as expected"}.${unscored}${stale}`;
  }

  // Where the tests came from, and the import rule, only for an organisation that has a test file.
  function fileNote() {
    const file = S.live.golden_file;
    if (!file) return null;
    const head = file.unchanged
      ? `The sorting tests came from your organisation's test file, imported ${when(file.at)}.`
      : `Your organisation's test file was last imported ${when(file.at)}; the sorting tests here have changed since.`;
    return h("div", { class: "note", id: "tests-file" },
      h("p", null, head),
      h("p", null, "When that file changes, its tests replace the sorting tests kept here. The earlier ones stay in History, where you can restore them."));
  }

  function testsCard() {
    const all = rows();
    const failed = all.filter((row) => gotOf(row).state === "failed");
    const every = all.filter((row) => row.kind === "check");
    const shown = filter === "failed" ? failed : filter === "every" ? every : all;
    const running = Boolean(S.golden && S.golden.status === "running");
    const tab = (key, text, count) => h("button", { type: "button", class: "link", "aria-pressed": String(filter === key), on: { click: () => { filter = key; D.redraw(); } } }, `${text} (${count})`);
    const empty = !all.length;
    const gap = gaps();
    return D.draftCard("Your tests",
      "A test is a message and what should happen to it. Add, change or remove tests here; they are saved when you publish. Sorting tests check where a message goes and who answers. Answer checks ask a known question at every publish.",
      fileNote(),
      empty
        ? h("div", { class: "note note--warn", id: "tests-empty" },
          h("p", null, "You have no tests yet."),
          h("p", null, "A change that lets the assistant answer more cannot be published until some exist."),
          h("p", null, "The quickest way to make one: ", h("a", { href: "#try", on: { click: (event) => { event.preventDefault(); $("try-text").focus(); } } }, "try a message above"), ", then choose Keep as a test."))
        : null,
      !empty && (gap.topics.length || gap.unfinished.length)
        ? h("div", { class: "note note--warn", id: "tests-gaps" },
          h("p", null, "The sorting tests cannot be scored together yet, and a change that lets the assistant answer more is published only after they pass."),
          gap.topics.length ? h("p", null, `Each topic needs a test. No test for: ${gap.topics.map(D.topicLabel).join(", ")}.`) : null,
          gap.unfinished.length ? h("p", null, `A test the assistant answers needs something the answer must mention. Edit: ${gap.unfinished.map((c) => short(c.text || "a new test")).join("; ")}.`) : null)
        : null,
      h("div", { class: "row" },
        h("button", { type: "button", id: "tests-add", disabled: Boolean(form && !form.at), on: { click: () => openForm(null) } }, "Add a test"),
        empty ? null : h("button", {
          type: "button", class: "primary", id: "tests-run", disabled: running || S.busy ? true : undefined,
          title: "Runs every test through the same model and key as your replies.",
          on: { click: () => runAll() },
        }, running ? "Running the tests..." : `Run all ${plural(all.length, "test")}`),
        empty ? null : h("span", { class: "hint" }, `Calls the model for ${plural(all.length, "test")}. Tests use the same model and key as your replies, so a run costs what that many replies cost.`)),
      empty ? null : h("p", { class: "muted", id: "tests-last" }, lastRunLine()),
      form && !form.at ? formCard() : null,
      all.length
        ? h("div", { class: "row", role: "group", "aria-label": "Show" }, tab("all", "All", all.length), tab("failed", "Failed", failed.length), tab("every", "Asked at every publish", every.length))
        : null,
      all.length && !shown.length ? h("p", { class: "muted", id: "tests-none" }, filter === "failed" ? "No test failed in the last run." : "No test is asked at every publish yet.") : null,
      shown.length ? h("table", { class: "tests", id: "tests-table" },
        h("thead", null, h("tr", null, ["Message", "Topic and language", "Expected", "Last run got", ""].map((text) => h("th", { scope: "col" }, text)))),
        h("tbody", null, shown.map(rowView))) : null);
  }

  function rowView(row) {
    if (isOpen(row)) return h("tr", null, h("td", { colspan: 5 }, formCard()));
    const e = row.entry;
    const got = gotOf(row);
    const fit = row.kind === "sort" ? D.fitOf(e.id) : null;
    const name = short(textOf(row)) || "a new test";
    return h("tr", { class: `test-row test-row--${got.state}`, "data-kind": row.kind },
      h("td", null, h("span", null, short(textOf(row)) || "(empty)"),
        row.kind === "check" ? h("span", { class: "pill pill--code" }, "Asked at every publish") : null,
        fit && fit.problems.length ? h("ul", { class: "problems" }, fit.problems.map((p) => h("li", null, p))) : null),
      h("td", null, row.kind === "sort" ? [h("span", null, D.topicLabel(e.expected_category)), h("span", { class: "muted" }, ` · ${e.language === "other" ? OTHER : langName(e.language)}`)] : h("span", { class: "muted" }, "Any")),
      h("td", null, expectedOf(row).map((line) => h("div", null, line))),
      h("td", null, h("span", { class: got.state === "failed" ? "status error" : got.state === "ok" ? "status ok" : "muted" }, got.words)),
      h("td", { class: "test-actions" },
        h("button", { type: "button", class: "link", "aria-label": `Edit the test: ${name}`, on: { click: () => openForm(row) } }, "Edit"),
        h("button", { type: "button", class: "link", "aria-label": `Remove the test: ${name}`, on: { click: () => remove(row) } }, "Remove")));
  }

  // ---- running them --------------------------------------------------------------------------------

  async function loadLast() {
    const result = await call("GET", "/tab/assistant/settings/tests");
    if (result.status === 401) { expired(true); return; }
    if (result.ok) last = result.data;
    D.redraw();
  }

  async function runAll() {
    await D.check(true);
    D.redraw();
  }

  // ---- try a message ---------------------------------------------------------------------------------

  let tried = null;
  let triedText = "";

  async function fillTryInboxes() {
    const select = $("try-inbox");
    // Marked before the read: two opens of the page at once must not list each inbox twice.
    if (select.dataset.filled) return;
    select.dataset.filled = "yes";
    const result = await call("GET", "/tab/assistant/overview");
    if (!result.ok) { delete select.dataset.filled; return; }
    for (const inbox of result.data.inboxes) {
      const option = el("option", "", inbox.name);
      option.value = String(inbox.inbox_id);
      select.appendChild(option);
    }
  }

  function fact(term, text) {
    return h("div", null, h("dt", null, term), h("dd", null, text));
  }

  function renderTrial(data, text) {
    tried = data;
    triedText = text;
    $("try-result").hidden = false;
    const decided = Boolean(data.topic);
    $("try-outcome").textContent = data.outcome_text;
    const used = (data.knowledge || []).filter((entry) => entry.used).map((entry) => entry.title || entry.id);
    $("try-facts").replaceChildren(
      fact("Topic", decided ? D.topicLabel(data.topic) : `Not sorted: ${data.unsorted || "the model was not asked"}`),
      fact("Who answers", data.tier ? who(data.tier) : data.outcome === "would_hand_off" ? who("needs_admin") : "No one: it is dropped before anyone is asked"),
      fact("Knowledge used", used.length ? used.join("; ") : "None"),
      fact("Mode", MODES[data.mode] || data.mode));
    C().renderSteps($("try-steps"), data.steps);
    $("try-reply-wrap").hidden = !data.reply;
    $("try-reply").textContent = data.reply;
    $("try-disclosure").hidden = !data.disclosure;
    $("try-disclosure").textContent = data.disclosure ? `It would open with: ${data.disclosure}` : "";
    $("try-keep-row").hidden = !decided;
    $("try-keep").disabled = false;
    $("try-kept").textContent = "";
  }

  // The tried message becomes a sorting test with the topic and the answerer it got.
  function keep() {
    if (!tried || !tried.topic) return;
    const language = languages().includes(tried.language) ? tried.language : "other";
    // A test assumes full confidence. A result a person got only because the model was unsure is kept
    // with the answerer the rules give for that topic, which is what the test can be scored against.
    const unsure = Boolean(tried.unsure);
    const tier = unsure ? defaultTier(tried.topic) : tried.tier;
    const entry = { id: caseId(tried.topic, language), text: triedText, language, expected_category: tried.topic, expected_tier: tier };
    for (const key of tried.signals || []) entry[key] = true;
    S.cases.push(entry);
    $("try-keep").disabled = true;
    $("try-kept").textContent = "Kept as a test. It is in your draft until you publish." +
      (unsure ? ` The model was unsure, so it was handed to a person; the test expects ${who(tier).toLowerCase()}, as your rules say.` : "") +
      (tier === "auto_answer" ? " Edit it to say what the answer must mention, so it can run." : "");
    touched(true);
  }

  $("try-keep").addEventListener("click", keep);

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
    renderTrial(result.data, body.text.trim());
  });

  D.define("test", {
    slices: [["smoke"]],
    changed: () => !D.same(S.cases, S.live.golden_cases),
    async open(root) {
      D.onGoldenDone(loadLast);
      D.fill(root, { tests: testsCard });
      await Promise.all([fillTryInboxes(), loadLast()]);
    },
  });
})();
