// The Knowledge page: what the assistant answers from. The suggested and approved answers, and the
// request for a new source, act at once and say so; the organisation's words, the sources and the
// advanced reading settings are part of the one draft that the bar under every page counts.
"use strict";

(() => {
  const D = window.InboxDraft;
  const { S, h, get, put, label, textField, numberField, selectField, checkField, listField, secretField, uid, touched } = D;
  const C = () => window.InboxConsole;
  const $ = (id) => document.getElementById(id);
  const call = (...args) => C().call(...args);
  const status = (...args) => C().status(...args);
  const expired = (...args) => C().expired(...args);
  const el = (...args) => C().el(...args);
  const when = (...args) => C().when(...args);
  const loadView = (...args) => C().loadView(...args);

  // Each kind of source accepts only its own settings, so a change of kind drops the others.
  const SOURCE_FIELDS = {
    website: ["url", "include", "exclude", "exclude_sections", "link_to_source"],
    google_drive: ["folder", "include", "exclude", "exclude_sections", "link_to_source"],
    markdown: ["path"],
    instagram: [
      "account_id", "max_posts", "model", "general_posts", "past_events", "date_order",
      "keep_words", "include", "exclude", "link_to_source",
    ],
  };
  const KIND_NAMES = { website: "Website", google_drive: "Google Drive folder", markdown: "Written answers file", instagram: "Instagram account" };
  const LIST_SOURCE_FIELDS = ["include", "exclude", "exclude_sections", "keep_words"];
  const NUMBER_SOURCE_FIELDS = ["max_posts"];
  const sourceAddress = (source) => source.url || source.folder || source.path || source.account_id || "";
  const sourceTitle = (source) => `${KIND_NAMES[source.type] || label(source.type)}${sourceAddress(source) ? ` · ${sourceAddress(source)}` : ""}`;

  const RESULT_TEXT = {
    ok: "Synced",
    gate_refused: "Secret gate refused the sync",
    failed: "Last sync failed",
    held_back: "Read, but not written: another source was refused",
    never_synced: "Not synced yet",
    live: "Live",
  };

  function renderKnowledge(data) {
    $("knowledge-note").textContent = data.status_kept
      ? (data.detail ? "The last sync failed: " + data.detail : "")
      : (data.changed_at ? "Knowledge last changed " + when(data.changed_at) + ". " : "") +
        "No sync result is kept here yet, so last sync times are not available.";
    const list = $("knowledge-sources");
    list.replaceChildren();
    for (const source of data.sources) {
      const card = el("article", "card source");
      const head = el("div", "draft__head");
      const name = el("div", "rows__main");
      name.appendChild(el("b", "", source.provides));
      name.appendChild(el("span", "muted mono code-name", `${KIND_NAMES[source.type] || label(source.type)}, ${source.id}`));
      head.appendChild(name);
      head.appendChild(el("span", "pill pill--result-" + source.result, RESULT_TEXT[source.result] || source.result));
      card.appendChild(head);
      const facts = el("dl", "facts");
      const add = (name, value) => {
        const cell = el("div");
        cell.appendChild(el("dt", "", name));
        cell.appendChild(el("dd", "", value));
        facts.appendChild(cell);
      };
      add("Last sync", when(source.last_sync) || "-");
      add("Entries", source.entries === null ? "-" : String(source.entries));
      add("Refused by the gate", source.refused === null ? "-" : String(source.refused));
      add("Token expires", source.token_expires ? source.token_expires + (source.token_state === "expired" ? " (expired)" : source.token_state === "soon" ? " (soon)" : "") : "-");
      card.appendChild(facts);
      list.appendChild(card);
    }
    if (!data.sources.length) list.appendChild(el("p", "muted", "No knowledge sources are set up."));
    $("knowledge-add").hidden = !data.can_request;
    $("knowledge-alerted").hidden = !data.operator_alerted;
    renderRequests(data.requests);
  }

  function renderRequests(requests) {
    const list = $("knowledge-requests");
    list.replaceChildren();
    if (!requests.length) list.appendChild(el("li", "muted", "Nothing is waiting."));
    for (const request of requests) {
      const row = el("li", "rows__item");
      row.appendChild(el("span", "rows__main link", request.link));
      row.appendChild(el("span", "pill", request.type.replace(/_/g, " ")));
      list.appendChild(row);
    }
  }


  // Suggested answers: written from people's replies, checked in code, decided here. Edits are
  // saved by their own button; Approve and Try act on what is saved, so they wait for it.
  const TRIGGER_TEXT = {
    handoff_gap: "From a hand-off",
    discarded_own: "From a replaced draft",
    edited_fact: "From an edited draft",
    after_auto: "From a correction",
  };
  const REASON_TEXT = { wrong: "wrong", one_off: "one-off", already_covered: "already covered" };

  function keywordsOf(text) {
    const seen = [];
    for (const part of String(text).split(",")) {
      const word = part.trim();
      if (word && !seen.includes(word)) seen.push(word);
    }
    return seen;
  }

  function askedText(count) {
    return count === 1 ? "asked once" : `asked ${count} times`;
  }

  function checkLines(item) {
    const lines = [
      ["No secrets or personal details; an edit is checked again", false],
      ["Every amount, date and link was in the person's reply when it was written", false],
    ];
    if (item.fact === "added") lines.push(["The person's edit added a fact the draft lacked", true]);
    if (item.fact === "corrected") lines.push(["The person's edit corrected a fact in the draft", true]);
    if (item.expires_on) lines.push([`Names a date: it stops being used after ${item.expires_on}`, true]);
    if (item.similar_entry) lines.push([`Similar entry: ${item.similar_title ? item.similar_entry + " " + item.similar_title : item.similar_entry}. Approve only if this adds something; otherwise reject it as already covered`, true]);
    return lines;
  }

  function renderSuggestion(item, canApprove) {
    const node = $("suggestion-template").content.firstElementChild.cloneNode(true);
    const field = (name) => node.querySelector(`[data-field="${name}"]`);
    const input = (name) => node.querySelector(`[data-input="${name}"]`);
    const action = (name) => node.querySelector(`[data-action="${name}"]`);
    const key = `suggestion-${item.id}`;
    for (const name of ["title", "answer", "keywords", "reason"]) {
      input(name).id = `${key}-${name}`;
      node.querySelector(`[data-for="${name}"]`).htmlFor = `${key}-${name}`;
    }
    node.dataset.suggestion = String(item.id);
    field("kind").textContent = `${TRIGGER_TEXT[item.trigger] || "From a reply"}, ${askedText(item.asked)}`;
    field("when").textContent = when(item.written_at);
    const saved = { title: item.title || "", answer: item.answer || "", keywords: item.keywords.join(", ") };
    input("title").value = saved.title;
    input("answer").value = saved.answer;
    input("keywords").value = saved.keywords;
    const checks = field("checks");
    for (const [text, note] of checkLines(item)) checks.appendChild(el("li", note ? "checks--note" : "", text));

    const dirty = () => input("title").value !== saved.title || input("answer").value !== saved.answer ||
      keywordsOf(input("keywords").value).join(", ") !== keywordsOf(saved.keywords).join(", ");
    const settle = () => {
      const changed = dirty();
      action("save").hidden = !changed;
      action("save").disabled = false;
      action("approve").disabled = changed || !canApprove;
      action("try").disabled = changed;
      action("reject").disabled = !input("reason").value;
      field("hint").textContent = changed
        ? "Save your changes first, then try or approve."
        : canApprove ? "" : "Approve is not available yet: approved answers have no home in this service. You can still edit, try and reject.";
    };
    for (const name of ["title", "answer", "keywords"]) input(name).addEventListener("input", settle);
    input("reason").addEventListener("change", settle);
    settle();

    const buttons = node.querySelectorAll("button");
    const run = async (button, working, work) => {
      buttons.forEach((b) => { b.disabled = true; });
      const text = button.textContent;
      if (working) { button.textContent = working; status(working); }
      try { await work(); } finally { button.textContent = text; settle(); }
    };
    const failed = (result) => {
      if (result.status === 401) { expired(true); return true; }
      if (!result.ok) {
        status((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`, "error");
        if (result.status === 404 || result.status === 409) loadSuggestions();
        return true;
      }
      return false;
    };
    action("save").addEventListener("click", () => run(action("save"), "Saving...", async () => {
      const result = await call("POST", `/tab/assistant/suggestions/${item.id}/edit`, {
        title: input("title").value.trim(),
        keywords: keywordsOf(input("keywords").value),
        answer: input("answer").value.trim(),
      });
      if (failed(result)) return;
      await loadSuggestions(item.id);
      status("Saved. It passed the checks again.", "ok");
    }));
    action("approve").addEventListener("click", () => run(action("approve"), "Approving...", async () => {
      const result = await call("POST", `/tab/assistant/suggestions/${item.id}/approve`);
      if (failed(result)) return;
      await loadSuggestions();
      await loadAnswers();
      status("Approved. The assistant can use this answer now.", "ok");
    }));
    action("reject").addEventListener("click", () => run(action("reject"), "Rejecting...", async () => {
      const reason = input("reason").value;
      const result = await call("POST", `/tab/assistant/suggestions/${item.id}/reject`, { reason });
      if (failed(result)) return;
      await loadSuggestions();
      status(`Rejected as ${REASON_TEXT[reason] || reason}. This question is not suggested again for 90 days.`, "ok");
    }));
    action("try").addEventListener("click", () => run(action("try"), "Trying...", async () => {
      const result = await call("POST", `/tab/assistant/suggestions/${item.id}/try`);
      if (failed(result)) return;
      const data = result.data;
      field("trial").hidden = false;
      field("trial-reply").textContent = data.reply || "No reply: the assistant would hand this question to a person.";
      const used = data.cited.map((id) => (id === key ? "this answer" : id));
      field("trial-note").textContent = (data.handed_off ? `It would still hand off: ${data.reason}. ` : "") +
        (used.length ? `Sources: ${used.join(", ")}. ` : "") + "A dry run: nothing was sent or stored.";
      status("Nothing was sent or stored.", "ok");
    }));
    return node;
  }

  function renderSuggestions(data, fresh) {
    $("suggestions").hidden = false;
    $("suggestions-count").textContent = `${data.suggestions.length} waiting`;
    $("suggestions-note").textContent = !data.written
      ? "This client has suggested answers off, so none are written. The team that runs inbox-core can turn them on."
      : data.suggestions.length
        ? "Written from your team's own replies, most asked first. Nothing reaches visitors until you approve it."
        : "Nothing is waiting. When a person answers a question the assistant could not, a suggestion appears here.";
    const list = $("suggestions-list");
    // A reload replaces the cards, except those holding unsaved edits or a Try result that
    // the administrator has not finished with; ``fresh`` is the one card just acted on.
    const kept = new Map();
    for (const node of list.children) {
      const unsaved = !node.querySelector('[data-action="save"]').hidden;
      const tried = !node.querySelector('[data-field="trial"]').hidden;
      if (node.dataset.suggestion !== String(fresh) && (unsaved || tried)) kept.set(node.dataset.suggestion, node);
    }
    list.replaceChildren();
    for (const item of data.suggestions) {
      list.appendChild(kept.get(String(item.id)) || renderSuggestion(item, data.can_approve));
    }
  }

  async function loadSuggestions(fresh) {
    const result = await call("GET", "/tab/assistant/suggestions?status=waiting");
    if (result.status === 401) { expired(); return; }
    if (!result.ok) {
      $("suggestions").hidden = true;
      return;
    }
    renderSuggestions(result.data, fresh);
  }

  // Approved answers: what the assistant answers from now. Remove asks first, because it changes
  // what visitors are told at once and the console has no undo for it.
  function usedText(count, days) {
    return `used in ${count} ${count === 1 ? "reply" : "replies"} in the last ${days} days`;
  }

  function answerNumber(item) {
    return Number(String(item.id).replace(/\D/g, "")) || 0;
  }

  function renderAnswer(item, days) {
    const node = $("answer-template").content.firstElementChild.cloneNode(true);
    const field = (name) => node.querySelector(`[data-field="${name}"]`);
    const action = (name) => node.querySelector(`[data-action="${name}"]`);
    node.dataset.answer = item.id;
    field("title").textContent = item.title;
    const approved = new Date(item.at);
    const details = [Number.isNaN(approved.getTime())
      ? "Approved"
      : "Approved " + approved.toLocaleDateString([], { dateStyle: "medium" })];
    if (item.expired) details.push(`Its last day was ${item.expires_on}, so it is not used`);
    else if (item.expires_on) details.push(`Used until ${item.expires_on}`);
    details.push(usedText(item.cited, days));
    field("details").textContent = details.join(" · ");
    field("expired").hidden = !item.expired;

    const buttons = node.querySelectorAll("button");
    const asking = (on) => {
      action("remove").hidden = on;
      field("confirm-note").hidden = !on;
      action("confirm").hidden = !on;
      action("cancel").hidden = !on;
    };
    action("remove").addEventListener("click", () => { asking(true); action("cancel").focus(); });
    action("cancel").addEventListener("click", () => { asking(false); action("remove").focus(); });
    action("confirm").addEventListener("click", async () => {
      buttons.forEach((b) => { b.disabled = true; });
      status("Removing...");
      const result = await call("POST", `/tab/assistant/answers/${encodeURIComponent(item.id)}/remove`);
      if (result.status === 401) { expired(true); return; }
      if (!result.ok) {
        status((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`, "error");
        if (result.status === 404) await loadAnswers();
        else buttons.forEach((b) => { b.disabled = false; });
        return;
      }
      await loadAnswers();
      status("Removed. The assistant no longer uses this answer.", "ok");
    });
    return node;
  }

  function renderAnswers(data) {
    $("answers").hidden = false;
    $("answers-count").textContent = `${data.answers.filter((item) => !item.expired).length} live`;
    $("answers-note").textContent = data.answers.length
      ? "Newest first. The assistant answers from the live ones now; a use is a sent reply that cited the answer."
      : "No answers are approved yet. An answer you approve above is listed here and is live at once.";
    const newest = [...data.answers].sort((a, b) =>
      (Date.parse(b.at) - Date.parse(a.at)) || (answerNumber(b) - answerNumber(a)));
    $("answers-list").replaceChildren(...newest.map((item) => renderAnswer(item, data.stale_after_days)));
  }

  async function loadAnswers() {
    const result = await call("GET", "/tab/assistant/answers");
    if (result.status === 401) { expired(); return; }
    if (!result.ok) {
      $("answers").hidden = true;
      return;
    }
    renderAnswers(result.data);
  }
  // ---- the draft's parts: the organisation, the sources and the advanced settings ----

  function aboutCard() {
    return D.draftCard("About your organisation", "Who the assistant speaks for.",
      textField(["organisation", "name"], "Name", { max: 120 }),
      textField(["organisation", "summary"], "What it is, in one phrase", { multiline: true }));
  }

  function kindField(source) {
    const id = uid();
    return D.field(id, "Kind", h("select", {
      id,
      on: {
        change: (event) => {
          source.type = event.target.value;
          const keep = new Set(["id", "type", ...SOURCE_FIELDS[source.type]]);
          for (const key of Object.keys(source)) if (!keep.has(key)) delete source[key];
          touched(true);
        },
      },
    }, Object.keys(SOURCE_FIELDS).map((t) => h("option", { value: t, selected: source.type === t }, KIND_NAMES[t]))),
    "Changing the kind keeps only the settings that kind has.");
  }

  function sourcesCard() {
    const sources = get(["knowledge", "sources"]) || [];
    const card = (source, index) => {
      const fields = SOURCE_FIELDS[source.type] || [];
      const path = ["knowledge", "sources", index];
      return h("li", { class: "category" },
        h("div", { class: "category__head" },
          h("span", { class: "rows__main" },
            h("b", null, sourceTitle(source)),
            h("span", { class: "muted mono code-name" }, source.id || `source ${index + 1}`)),
          h("button", { type: "button", class: "link", "aria-label": `Remove source ${sourceTitle(source)}`, on: { click: () => { sources.splice(index, 1); if (!sources.length) put(["knowledge", "sources"], ""); touched(true); } } }, "Remove")),
        textField([...path, "id"], "Name", { max: 60 }),
        kindField(source),
        fields.map((name) => {
          if (name === "link_to_source") return checkField([...path, name], "End answers from it with a link to its page");
          if (LIST_SOURCE_FIELDS.includes(name)) return listField([...path, name], label(name), "One per line.");
          if (NUMBER_SOURCE_FIELDS.includes(name)) return numberField([...path, name], label(name), { min: 1 });
          return textField([...path, name], label(name), { max: 300 });
        }));
    };
    return D.draftCard("Sources", "Where answers are written from. These settings are saved and checked with each version. The knowledge sync still reads the client file mounted on the host, so a source added here is not fetched until the host's file has it too.",
      h("ul", { class: "rows rows--cards" }, sources.map(card)),
      h("div", { class: "row" }, h("button", {
        type: "button",
        on: { click: () => { const list = get(["knowledge", "sources"]) || []; let n = list.length + 1; while (list.some((entry) => entry.id === `source-${n}`)) n += 1; list.push({ id: `source-${n}`, type: "website", url: "" }); put(["knowledge", "sources"], list); touched(true); } },
      }, "Add a source")));
  }

  function advancedCard() {
    return D.draftCard("Advanced", "Settings most organisations leave as they are.",
      D.fold("knowledge-advanced", "How answers are found and what they may contain",
        h("div", { class: "grid2" },
          selectField(["knowledge", "answering"], "Answers are written from", [["retrieval", "the best matching entries"], ["whole", "the whole knowledge base"]], { blank: "Service default" }),
          numberField(["knowledge", "min_score"], "Least match score", { min: 0, max: 1, step: 0.05 }),
          numberField(["knowledge", "whole_max_tokens"], "Largest whole knowledge base, in tokens", { min: 1 })),
        listField(["knowledge", "phone_regions"], "Phone number regions", "Two-letter region codes, one per line.", true),
        listField(["knowledge", "allow"], "Allow", "Patterns an entry's answer may contain, one per line."),
        listField(["knowledge", "deny"], "Deny", "Patterns an answer may never contain, one per line.")),
      D.fold("history-reading", "Reading earlier messages in a conversation",
        h("p", { class: "hint" }, "Earlier messages in a conversation go to the model provider too, so the privacy wording must say so first. Reading them needs an agent's token, because a bot's may not list messages; a publish that turns it on without one is refused."),
        h("div", { class: "grid2" },
          numberField(["history", "turns"], "Earlier messages read", { min: 0, max: 20, hint: "0 or empty is off." }),
          numberField(["history", "max_chars"], "Characters of each", { min: 50, max: 2000 })),
        secretField("CHATWOOT_HISTORY_TOKEN", "History reader's token", D.chatwootReady() ? "" : "Typing it needs the host's step broker.")));
  }

  $("source-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("source-link");
    const button = $("source-button");
    button.disabled = true;
    const result = await call("POST", "/tab/assistant/knowledge/requests", { link: input.value.trim() });
    button.disabled = false;
    if (result.status === 401) { expired(true); return; }
    if (!result.ok) {
      status((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`, "error");
      return;
    }
    input.value = "";
    await loadView("/tab/assistant/knowledge", renderKnowledge);
    status("Recorded for the team that runs inbox-core. It is not in your knowledge yet.", "ok");
  });

  D.define("knowledge", {
    slices: [["organisation"], ["knowledge"], ["history"]],
    changed: () => Object.prototype.hasOwnProperty.call(S.secrets, "CHATWOOT_HISTORY_TOKEN"),
    async open(root) {
      D.fill(root, { about: aboutCard, sources: sourcesCard, advanced: advancedCard });
      await loadView("/tab/assistant/knowledge", renderKnowledge);
      await loadSuggestions();
      await loadAnswers();
    },
  });
})();
