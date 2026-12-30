// The Knowledge page: what the assistant answers from. The suggested and approved answers, and the
// request for a new source, act at once and say so; the organisation's words, the one list of
// sources (each row a sentence, each editable) and how answers are found are part of the one draft
// that the bar under every page counts. Reading earlier messages is on the Assistant page.
"use strict";

(() => {
  const D = window.InboxDraft;
  const { S, h, get, put, label, textField, numberField, selectField, checkField, listField, uid, touched } = D;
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
  const { KIND_NAMES } = window.InboxHomeState;
  const FIELD_NAMES = {
    url: "Address", folder: "Folder link", path: "File path", account_id: "Account id", max_posts: "Posts to read",
    model: "Model", general_posts: "Posts that are not events", past_events: "Past events", date_order: "Order of numeric dates",
    keep_words: "Capitalised words to keep", exclude_sections: "Leave out sections whose heading matches",
  };
  const fieldName = (name) => FIELD_NAMES[name] || label(name);
  // The first group of a kind's settings is what its row asks for; the rest sits under Advanced.
  const BASIC_FIELDS = { website: ["url"], google_drive: ["folder"], markdown: ["path"], instagram: ["account_id", "max_posts", "model"] };
  const SOURCE_READ_AT_SYNC = "Read at the next nightly sync.";
  // A host that sets no read key for the sync leaves it reading the organisation's file alone.
  const SOURCE_NOT_READ = "Saved with your version. The nightly sync does not read it until your organisation's file has it too.";
  const sourceNote = () => (view && view.sync_reads_console ? SOURCE_READ_AT_SYNC : SOURCE_NOT_READ);
  const LIST_SOURCE_FIELDS = ["include", "exclude", "exclude_sections", "keep_words"];
  const NUMBER_SOURCE_FIELDS = ["max_posts"];
  const sourceTitle = (source) => window.InboxHomeState.sourceTitle(source, label);

  // What the service knows about each source it runs with, kept to draw the one list from.
  let view = null;

  // Suggested answers are a setting in the draft, like History reading: they run from the publish
  // that turns them on. What is sent, and the wording to publish first, are stated before the tick.
  let askingToTurnOn = false;
  let keyTypedBefore = false;
  const SENT_TO_PROVIDER = [
    "The visitor's question the assistant could not answer.",
    "The reply your team wrote to it.",
    "The assistant's draft that reply replaced, if a person edited one before sending.",
  ];
  const PRIVACY_WORDING = "When our assistant cannot answer a question and a member of our team replies, " +
    "we send the question, the team's reply and, if the reply replaced an assistant draft, that draft " +
    "to our AI model provider, once, so that it can write one suggested answer for our team to review. " +
    "A suggestion reaches visitors only after a person approves it.";
  const whoConfirmed = (record) => {
    const by = String(record.confirmed_by || "").replace(/^chatwoot-user:(\d+)$/, "Chatwoot user $1");
    if (!by && !record.confirmed_at) return "Set in your organisation's file, which is the deployer's own choice.";
    return `Confirmed${by ? ` by ${by}` : ""}${record.confirmed_at ? ` on ${when(record.confirmed_at)}` : ""}.`;
  };

  // The reader key field shows only while the server holds none; a draft that turns suggestions on
  // keeps it so a publish refused for the key can be fixed in place.
  function readerKeyField() {
    if (S.chatwoot && S.chatwoot.reader_key) return null;
    return D.secretField("CHATWOOT_HISTORY_TOKEN", "Reader key",
      "This server holds no reader key, so a publish that turns this on is refused without it." + (D.chatwootReady() ? "" : " Typing it needs the host's step broker."));
  }

  // Back to what the running version has, so the draft stops differing from it.
  function restoreRunning() {
    const running = S.live.settings.suggestions;
    if (running === undefined) delete S.draft.suggestions; else S.draft.suggestions = D.clone(running);
  }

  function suggestCard() {
    const now = Boolean(get(["suggestions", "enabled"]));
    const live = Boolean((S.live.settings.suggestions || {}).enabled);
    const record = S.live.settings.suggestions || {};
    let body;
    if (now && live) {
      body = [
        h("p", null, "On. The assistant writes a suggestion from each reply your team gives to a question it could not answer. ", whoConfirmed(record)),
        h("p", { class: "hint" }, "Turning it off stops new suggestions from the publish. Answers you approved keep answering visitors."),
        h("div", { class: "row" }, h("button", { type: "button", on: { click: () => { put(["suggestions", "enabled"], ""); touched(true); } } }, "Turn off")),
      ];
    } else if (live) {
      body = [
        h("p", null, "Will turn off when you publish. Until then it keeps writing suggestions. Answers you approved keep answering visitors."),
        h("div", { class: "row" }, h("button", { type: "button", on: { click: () => { restoreRunning(); touched(true); } } }, "Keep on")),
      ];
    } else if (now) {
      body = [
        h("p", null, "Will turn on when you publish. You confirmed the privacy wording in this draft."),
        readerKeyField(),
        h("div", { class: "row" }, h("button", { type: "button", on: { click: () => { restoreRunning(); S.suggestionsConfirmed = false; askingToTurnOn = false; leaveKey(); touched(true); } } }, "Cancel")),
      ];
    } else if (askingToTurnOn) {
      body = [
        h("p", null, "Turning it on sends these to the AI model provider, once for each suggestion, to write it:"),
        h("ul", null, SENT_TO_PROVIDER.map((line) => h("li", null, line))),
        h("p", null, "Add this to your published privacy wording first:"),
        h("blockquote", null, PRIVACY_WORDING),
        h("div", { class: "field" }, h("label", { class: "choice" },
          h("input", { type: "checkbox", checked: S.suggestionsConfirmed, on: { change: (event) => { S.suggestionsConfirmed = event.target.checked; D.redraw(); } } }),
          "My published privacy wording says this.")),
        readerKeyField(),
        h("div", { class: "row" },
          h("button", { type: "button", class: "primary", disabled: S.suggestionsConfirmed ? undefined : true, on: { click: () => { put(["suggestions", "enabled"], true); askingToTurnOn = false; touched(true); } } }, "Turn on"),
          h("button", { type: "button", on: { click: () => { askingToTurnOn = false; S.suggestionsConfirmed = false; leaveKey(); touched(true); } } }, "Not now")),
      ];
    } else {
      body = [
        h("p", null, "Off. Nothing from your team's replies is counted or sent to a model."),
        h("div", { class: "row" }, h("button", { type: "button", on: { click: () => { askingToTurnOn = true; keyTypedBefore = Object.prototype.hasOwnProperty.call(S.secrets, "CHATWOOT_HISTORY_TOKEN"); D.redraw(); } } }, "Turn on…")),
      ];
    }
    return D.draftCard("Writing suggested answers",
      "The assistant turns a reply your team gave to a question it could not answer into a suggestion you review below.", body.filter(Boolean));
  }

  // A key typed under History reading before this card asked stays; one typed here goes with Cancel.
  function leaveKey() {
    if (!keyTypedBefore) delete S.secrets.CHATWOOT_HISTORY_TOKEN;
  }

  function renderKnowledge(data) {
    view = data;
    $("knowledge-note").textContent = [
      data.status_kept && data.detail ? "The last sync failed: " + data.detail : "",
      data.changed_at ? "Knowledge last changed " + when(data.changed_at) + "." : "",
    ].filter(Boolean).join(" ");
    $("knowledge-add").hidden = !data.can_request;
    $("knowledge-alerted").hidden = !data.operator_alerted;
    renderRequests(data.requests);
    D.redraw();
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

  // The list below always says On or Off, and where to turn it on.
  const OFF_WHY = "Off. Turn it on in the card above; the publish makes it run. " +
    "Before that, the privacy wording must say that your team's replies reach the AI model provider, which writes each suggestion.";

  function showState(on, count) {
    const state = $("suggestions-state");
    state.textContent = on ? "On" : "Off";
    state.className = on ? "pill pill--live" : "pill";
    $("suggestions-count").hidden = !on;
    if (on) $("suggestions-count").textContent = `${count} waiting`;
    $("suggestions-now").hidden = !on;
  }

  function renderSuggestionsOff(note) {
    showState(false, 0);
    $("suggestions-note").textContent = note;
    $("suggestions-list").replaceChildren();
  }

  function renderSuggestions(data, fresh) {
    if (!data.written && !data.suggestions.length) {
      renderSuggestionsOff(OFF_WHY);
      return;
    }
    showState(data.written, data.suggestions.length);
    $("suggestions-count").hidden = false;
    $("suggestions-count").textContent = `${data.suggestions.length} waiting`;
    $("suggestions-now").hidden = false;
    $("suggestions-note").textContent = !data.written
      ? `${OFF_WHY} Suggestions written earlier still wait below.`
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
    if (result.status === 503) { renderSuggestionsOff(OFF_WHY); return; }
    if (!result.ok) {
      renderSuggestionsOff("Could not be read just now, so whether it is on is not known. Reload the page to try again.");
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

  // One form writes a new answer and rewrites an existing one. A refusal shows the service's own
  // sentence beside the form and leaves what was typed, so the administrator edits it and tries again.
  function answerForm(item, onDone, onCancel, editPath) {
    const node = $("answer-form-template").content.firstElementChild.cloneNode(true);
    const input = (name) => node.querySelector(`[data-input="${name}"]`);
    const field = (name) => node.querySelector(`[data-field="${name}"]`);
    const key = `answer-form-${item ? item.id : "new"}`;
    const path = editPath || (item ? `/tab/assistant/answers/${encodeURIComponent(item.id)}/edit` : "/tab/assistant/answers");
    for (const name of ["title", "answer", "keywords", "expires"]) {
      input(name).id = `${key}-${name}`;
      node.querySelector(`[data-for="${name}"]`).htmlFor = `${key}-${name}`;
    }
    if (item) {
      input("title").value = item.title;
      input("answer").value = item.answer;
      input("keywords").value = (item.keywords || []).join(", ");
      input("expires").value = item.expires_on || "";
    }
    const save = node.querySelector('[data-action="save"]');
    node.querySelector('[data-action="cancel-form"]').addEventListener("click", onCancel);
    node.addEventListener("submit", async (event) => {
      event.preventDefault();
      field("error").hidden = true;
      save.disabled = true;
      status("Saving...");
      const body = {
        title: input("title").value.trim(),
        keywords: keywordsOf(input("keywords").value),
        answer: input("answer").value.trim(),
        expires_on: input("expires").value || null,
      };
      try {
        const result = await call("POST", path, body);
        if (result.status === 401) { expired(true); return; }
        if (!result.ok) {
          const say = (result.data && result.data.error) || `That did not work (HTTP ${result.status}).`;
          field("error").textContent = say;
          field("error").hidden = false;
          status("Not saved. " + say, "error");
          if (result.status === 404) await loadAnswers();
          return;
        }
        await onDone();
        status(item ? "Saved. The assistant uses the new wording in seconds." : "Saved. The assistant can use this answer in seconds.", "ok");
      } finally {
        save.disabled = false;
      }
    });
    return node;
  }

  const FILE_TAG = "From your organisation's file";

  function dateText(value) {
    const when = new Date(value);
    return Number.isNaN(when.getTime()) ? "" : when.toLocaleDateString([], { dateStyle: "medium" });
  }

  // A row of the organisation's answers file. The service writes nothing to the repository: an edit
  // or a removal is the console's version, used in the file entry's place until it is dropped.
  function fileDetails(item) {
    const details = [FILE_TAG];
    const by = String(item.edited_by || "").replace(/^chatwoot-user:(\d+)$/, "Chatwoot user $1");
    if (item.state === "edited") {
      details.push(`edited here ${dateText(item.edited_at)}${by ? " by " + by : ""}`.replace(/ +/g, " "));
      if (item.newer_in_file) details.push("The file has a newer one, and this version stays in use until you use the file's");
    } else if (item.state === "removed") {
      details.push(`removed here ${dateText(item.edited_at)}${by ? " by " + by : ""}, so it is not used`);
    }
    if (item.expired) details.push(`Its last day was ${item.expires_on}, so it is not used`);
    else if (item.expires_on) details.push(`Used until ${item.expires_on}`);
    return details;
  }

  function renderAnswer(item, days) {
    const fileRow = item.state !== undefined;
    const base = fileRow ? `/tab/assistant/answers/file/${encodeURIComponent(item.id)}` : `/tab/assistant/answers/${encodeURIComponent(item.id)}`;
    const node = $("answer-template").content.firstElementChild.cloneNode(true);
    const field = (name) => node.querySelector(`[data-field="${name}"]`);
    const action = (name) => node.querySelector(`[data-action="${name}"]`);
    node.dataset.answer = item.id;
    field("title").textContent = item.title;
    field("text").textContent = item.answer;
    if (fileRow) {
      field("details").textContent = fileDetails(item).join(" · ");
      field("expired").hidden = !item.expired;
      field("file-copy").hidden = !item.newer_in_file;
      if (item.newer_in_file) field("file-copy").textContent = `The file now says: ${item.file_answer}`;
      action("use-file").hidden = item.state === "file";
      action("remove").hidden = item.state === "removed";
      action("use-file").addEventListener("click", async () => {
        action("use-file").disabled = true;
        status("Going back to the file's version...");
        const result = await call("POST", `${base}/use-file`);
        if (result.status === 401) { expired(true); return; }
        if (!result.ok) {
          action("use-file").disabled = false;
          status("Not changed. " + ((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`), "error");
          return;
        }
        await loadAnswers();
        status("The assistant uses the file's version now.", "ok");
      });
    }
    if (!fileRow) {
      const approved = new Date(item.at);
      const saved = Number.isNaN(approved.getTime()) ? "" : ", last saved " + approved.toLocaleDateString([], { dateStyle: "medium" });
      const details = [(item.suggestion == null ? "Written by hand" : "Approved from a suggestion") + saved];
      if (item.expired) details.push(`Its last day was ${item.expires_on}, so it is not used`);
      else if (item.expires_on) details.push(`Used until ${item.expires_on}`);
      details.push(usedText(item.cited, days));
      field("details").textContent = details.join(" · ");
      field("expired").hidden = !item.expired;
    }

    const buttons = node.querySelectorAll(":scope > .answer__actions button");
    const asking = (on) => {
      action("edit").hidden = on || !field("form").hidden;
      action("remove").hidden = on || (fileRow && item.state === "removed");
      if (fileRow) action("use-file").hidden = on || item.state === "file";
      field("confirm-note").textContent = fileRow
        ? "The assistant stops using it at once. The file itself is not changed."
        : "The assistant stops using it at once.";
      field("confirm-note").hidden = !on;
      action("confirm").hidden = !on;
      action("cancel").hidden = !on;
    };
    const closeForm = () => {
      field("form").replaceChildren();
      field("form").hidden = true;
      action("edit").hidden = false;
    };
    action("edit").addEventListener("click", () => {
      const form = answerForm(item, () => loadAnswers(item.id), () => { closeForm(); action("edit").focus(); }, fileRow ? `${base}/edit` : undefined);
      field("form").replaceChildren(form);
      field("form").hidden = false;
      action("edit").hidden = true;
      form.querySelector('[data-input="title"]').focus();
    });
    action("remove").addEventListener("click", () => { asking(true); action("cancel").focus(); });
    action("cancel").addEventListener("click", () => { asking(false); action("remove").focus(); });
    action("confirm").addEventListener("click", async () => {
      buttons.forEach((b) => { b.disabled = true; });
      status("Removing...");
      const result = await call("POST", `${base}/remove`);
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

  let answersVersion = null;
  // Titles of the answers listed now: a version's note names an answer by id, which a person
  // does not know, so the note is written with the title where the answer is still listed.
  let answerTitles = new Map();

  // A row whose Edit form is open is kept across a reload, so nothing typed is lost; ``fresh`` is
  // the answer just saved, whose row is redrawn from the service.
  function renderAnswers(data, fresh) {
    const open = new Map();
    for (const node of [...$("answers-list").children, ...$("answers-file-list").children]) {
      if (!node.querySelector('[data-field="form"]').hidden && node.dataset.answer !== String(fresh)) {
        open.set(node.dataset.answer, node);
      }
    }
    answersVersion = data.version;
    // An answer that is the console's version of a file entry is listed as that file entry.
    const own = data.answers.filter((item) => !item.file_entry);
    const fromFile = data.file_answers || [];
    answerTitles = new Map([...data.answers.map((item) => [item.id, item.title]), ...fromFile.map((item) => [item.id, item.title])]);
    $("answers").hidden = false;
    $("answers-count").textContent = `${own.filter((item) => !item.expired).length} live`;
    $("answers-file").hidden = !fromFile.length;
    $("answers-file-count").textContent = `${fromFile.filter((item) => item.state !== "removed" && !item.expired).length} live`;
    $("answers-note").textContent = own.length
      ? "Newest first. The assistant answers from the live ones now; a use is a sent reply that cited the answer."
      : "No answers are approved yet. Write one here, or approve a suggestion above; it is live at once.";
    const newest = [...own].sort((a, b) =>
      (Date.parse(b.at) - Date.parse(a.at)) || (answerNumber(b) - answerNumber(a)));
    $("answers-list").replaceChildren(...newest.map((item) => open.get(item.id) || renderAnswer(item, data.stale_after_days)));
    $("answers-file-list").replaceChildren(...fromFile.map((item) => open.get(item.id) || renderAnswer(item, data.stale_after_days)));
    if ($("answers-versions").open) loadVersions();
  }

  async function loadAnswers(fresh) {
    const result = await call("GET", "/tab/assistant/answers");
    if (result.status === 401) { expired(); return; }
    if (!result.ok) {
      $("answers").hidden = true;
      return;
    }
    renderAnswers(result.data, fresh);
  }

  function toggleWrite() {
    const slot = $("answer-write-slot");
    const close = () => { slot.replaceChildren(); $("answer-write").hidden = false; $("answer-write").focus(); };
    const form = answerForm(null, async () => { close(); await loadAnswers(); }, close);
    slot.replaceChildren(form);
    $("answer-write").hidden = true;
    form.querySelector('[data-input="title"]').focus();
  }

  // Earlier versions of the list: each save is one. Restore saves an old one again as a new version,
  // so it asks first; the export is fetched with the session and saved as a file.

  async function downloadExport(version) {
    status("Preparing the file...");
    const result = await C().download(`/tab/assistant/answers/versions/${version}/export`, `approved-answers-v${version}.md`);
    if (result.status === 401) { expired(true); return; }
    if (!result.ok) { status(result.error || `The file could not be made (HTTP ${result.status}).`, "error"); return; }
    status(`Saved approved-answers-v${version}.md.`, "ok");
  }

  function versionNote(row) {
    const fromFileNote = /^(edited|removed) (\S+) from the file$/.exec(row.note) || /^used the file's (\S+)$/.exec(row.note);
    if (fromFileNote) {
      const id = fromFileNote[2] || fromFileNote[1];
      const title = answerTitles.get(id);
      const what = title ? `"${title}"` : "an answer of your organisation's file";
      if (row.note.startsWith("edited")) return `Edited ${what}, in place of the file's`;
      if (row.note.startsWith("removed")) return `Removed ${what}, which the file still has`;
      return `Went back to the file's version of ${what}`;
    }
    const named = /^(edited|removed) (\S+)$/.exec(row.note);
    if (named) {
      const title = answerTitles.get(named[2]);
      return `${named[1] === "edited" ? "Edited" : "Removed"} ${title ? `"${title}"` : "an answer no longer listed"}`;
    }
    if (/^approved suggestion /.test(row.note)) return "Approved a suggestion";
    return row.note ? row.note.charAt(0).toUpperCase() + row.note.slice(1) : "";
  }

  function renderVersion(row) {
    const node = el("li", "rows__item");
    node.dataset.version = String(row.version);
    const main = el("span", "rows__main");
    const current = row.version === answersVersion;
    main.appendChild(el("b", "", `Version ${row.version}${current ? " (now)" : ""}`));
    const at = new Date(row.at);
    main.appendChild(el("span", "hint", [
      versionNote(row),
      Number.isNaN(at.getTime()) ? "" : at.toLocaleString([], { dateStyle: "medium", timeStyle: "short" }),
      `${row.answers} ${row.answers === 1 ? "answer" : "answers"}`,
    ].filter(Boolean).join(" · ")));
    node.appendChild(main);
    const actions = el("div", "row");
    const exportButton = el("button", "link", "Download file");
    exportButton.type = "button";
    exportButton.addEventListener("click", () => downloadExport(row.version));
    actions.appendChild(exportButton);
    if (!current) {
      const restore = el("button", "link", "Restore");
      restore.type = "button";
      const note = el("span", "hint", "The list becomes this version, as a new version, at once.");
      const confirm = el("button", "danger", "Restore");
      const cancel = el("button", "", "Cancel");
      confirm.type = cancel.type = "button";
      note.hidden = confirm.hidden = cancel.hidden = true;
      const asking = (on) => { restore.hidden = on; note.hidden = confirm.hidden = cancel.hidden = !on; };
      restore.addEventListener("click", () => { asking(true); cancel.focus(); });
      cancel.addEventListener("click", () => { asking(false); restore.focus(); });
      confirm.addEventListener("click", async () => {
        confirm.disabled = cancel.disabled = true;
        status("Restoring...");
        const result = await call("POST", `/tab/assistant/answers/versions/${row.version}/restore`);
        if (result.status === 401) { expired(true); return; }
        if (!result.ok) {
          status("Not restored. " + ((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`), "error");
          confirm.disabled = cancel.disabled = false;
          return;
        }
        await loadAnswers();
        status(`Restored version ${row.version}. The assistant uses it in seconds.`, "ok");
      });
      actions.append(restore, note, confirm, cancel);
    }
    node.appendChild(actions);
    return node;
  }

  async function loadVersions() {
    const result = await call("GET", "/tab/assistant/answers/versions");
    if (result.status === 401) { expired(); return; }
    const list = $("answers-versions-list");
    if (!result.ok) {
      list.replaceChildren(el("li", "muted", "The earlier versions could not be read just now."));
      return;
    }
    const rows = [...result.data.versions].sort((a, b) => b.version - a.version);
    list.replaceChildren(...(rows.length ? rows.map(renderVersion) : [el("li", "muted", "Nothing has been saved yet.")]));
  }

  $("answer-write").addEventListener("click", toggleWrite);
  $("answers-versions").addEventListener("toggle", () => { if ($("answers-versions").open) loadVersions(); });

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

  // A plain address start such as /careers/ is saved as the pattern /careers/*, which the sync
  // matches the same way. A pattern that is not of that shape stays under Advanced, untouched.
  const SIMPLE_PATTERN = /^[^*?[\]]+\*$/;
  const isStart = (pattern) => SIMPLE_PATTERN.test(pattern);
  const startOf = (pattern) => pattern.slice(0, -1);

  // Only the path of an address matters to the sync, so a pasted link keeps its path when it is
  // on the site's own host and is dropped when it is not.
  function pathOf(line, host) {
    if (!/^https?:\/\//i.test(line)) return line;
    try {
      const link = new URL(line);
      return link.hostname === host ? link.pathname : "";
    } catch (error) {
      return "";
    }
  }

  function startsField(path, text, hint, host) {
    const id = uid();
    const control = h("textarea", {
      id, rows: 3, spellcheck: "false", placeholder: "/careers/",
      on: {
        input: (event) => {
          const starts = event.target.value.split("\n")
            .map((line) => pathOf(line.trim(), host()).replace(/[*?[\]]/g, ""))
            .filter(Boolean)
            .map((line) => (line.startsWith("/") ? line : `/${line}`));
          const others = (get(path) || []).filter((pattern) => !isStart(pattern));
          put(path, [...starts.map((start) => `${start}*`), ...others]);
          touched();
        },
      },
    }, (get(path) || []).filter(isStart).map(startOf).join("\n"));
    return D.field(id, text, control, hint);
  }

  function otherPatternsField(path, text, hint) {
    const id = uid();
    const control = h("textarea", {
      id, rows: 3, spellcheck: "false",
      on: {
        input: (event) => {
          const others = event.target.value.split("\n").map((line) => line.trim()).filter(Boolean);
          put(path, [...(get(path) || []).filter(isStart), ...others]);
          touched();
        },
      },
    }, (get(path) || []).filter((pattern) => !isStart(pattern)).join("\n"));
    return D.field(id, text, control, hint);
  }

  // Which sources are open for editing, and which websites ask for only some parts, by the
  // source's own object so a rename or a kind change keeps them.
  const editing = new WeakSet();
  const someParts = new WeakSet();
  const keys = new WeakMap();
  const keyOf = (source) => {
    if (!keys.has(source)) keys.set(source, uid());
    return keys.get(source);
  };

  function siteHost(source) {
    try { return new URL(source.url).hostname; } catch (error) { return ""; }
  }

  function websiteParts(source, path) {
    const only = someParts.has(source) || (source.include || []).length > 0 || (source.exclude || []).length > 0;
    const name = uid();
    const choose = (some) => () => {
      if (some) someParts.add(source);
      else {
        someParts.delete(source);
        put([...path, "include"], "");
        put([...path, "exclude"], "");
      }
      if (some) D.redraw(); else touched(true);
    };
    const option = (some, text) => h("label", { class: "choice" },
      h("input", { type: "radio", name, checked: only === some, on: { change: choose(some) } }), text);
    return [
      h("fieldset", { class: "field" },
        h("legend", null, "Pages to read"),
        option(false, "Every page on this site"),
        option(true, "Only some parts")),
      only ? h("div", { class: "grid2" },
        startsField([...path, "include"], "Read only pages whose address starts with",
          "One per line, such as /about/. Leave empty to read every page.", () => siteHost(source)),
        startsField([...path, "exclude"], "Skip pages whose address starts with",
          "One per line, such as /careers/.", () => siteHost(source))) : null,
    ];
  }

  function sourceFields(source, path) {
    const basic = BASIC_FIELDS[source.type] || [];
    const more = (SOURCE_FIELDS[source.type] || []).filter((name) => !basic.includes(name));
    const plain = (name) => {
      if (name === "link_to_source") return checkField([...path, name], "End answers from it with a link to its page");
      if (LIST_SOURCE_FIELDS.includes(name)) return listField([...path, name], fieldName(name), "One per line.");
      if (NUMBER_SOURCE_FIELDS.includes(name)) return numberField([...path, name], fieldName(name), { min: 1 });
      if (name === "model" && source.type === "instagram") {
        return h("div", { class: "field" },
          h("p", null, h("b", null, "Model: "), source.model || "none"),
          h("p", { class: "hint" }, "It runs in the nightly sync, with the sync's own key. ",
            h("button", { type: "button", class: "link", "data-go": "models", on: { click: () => window.InboxConsole.go("models") } }, "Change it on Models")));
      }
      return textField([...path, name], fieldName(name), { max: 300 });
    };
    const patterns = source.type === "website"
      ? [otherPatternsField([...path, "include"], "Other patterns to read", "Shell-style patterns such as /docs/*/intro, one per line. Address starts above are saved as patterns ending in *."),
        otherPatternsField([...path, "exclude"], "Other patterns to skip", "One per line.")]
      : [];
    return [
      basic.map(plain),
      source.type === "website" ? websiteParts(source, path) : null,
      D.fold(`source-advanced:${keyOf(source)}`, "Advanced",
        patterns,
        more.filter((name) => !(source.type === "website" && (name === "include" || name === "exclude"))).map(plain)),
    ];
  }

  function sourceRow(source, index, sources) {
    const path = ["knowledge", "sources", index];
    const known = view && view.sources.find((row) => row.id === source.id);
    const saved = ((get(["knowledge", "sources"], S.live && S.live.settings)) || []).find((entry) => entry.id === source.id);
    const unread = !known || !saved || !D.same(saved, source);
    const open = editing.has(source);
    const facts = [h("p", { class: "source-says" }, known ? known.says.replace("{when}", when(known.last_sync)) : "Not read yet.")];
    if (source.type === "markdown") {
      facts.push(h("p", { class: "hint" },
        source.path
          ? `The file is ${source.path}, beside your organisation's settings file in its repository. It changes by a commit there.`
          : "The file is named in your organisation's settings file, in its repository. It changes by a commit there."));
    }
    if (unread) facts.push(h("p", { class: "hint source-warning" }, sourceNote()));
    return h("li", { class: "category" },
      h("div", { class: "category__head" },
        h("span", { class: "rows__main" },
          h("b", null, sourceTitle(source)),
          h("span", { class: "muted mono code-name" }, source.id || `source ${index + 1}`)),
        h("button", { type: "button", class: "link", "aria-expanded": String(open), "aria-label": `${open ? "Close" : "Edit"} source ${sourceTitle(source)}`,
          on: { click: () => { if (open) editing.delete(source); else editing.add(source); D.redraw(); } } }, open ? "Done" : "Edit"),
        h("button", { type: "button", class: "link", "aria-label": `Remove source ${sourceTitle(source)}`, on: { click: () => { sources.splice(index, 1); if (!sources.length) put(["knowledge", "sources"], ""); touched(true); } } }, "Remove")),
      facts,
      open ? h("div", { class: "stack" },
        textField([...path, "id"], "Name", { max: 60 }),
        kindField(source),
        sourceFields(source, path)) : null);
  }

  function sourcesCard() {
    const sources = get(["knowledge", "sources"]) || [];
    return D.draftCard("Sources", view && view.sync_reads_console
      ? "Where answers are written from, and what the service knows of each. A source added or changed here is read at the next nightly sync once the version is published. What the sync finds still reaches answers only through its pull request and the secret check."
      : "Where answers are written from, and what the service knows of each. A source added or changed here is saved and checked with each version, but this service does not offer the sync its list, so the nightly sync reads only your organisation's file.",
      sources.length ? h("ul", { class: "rows rows--cards" }, sources.map((source, index) => sourceRow(source, index, sources)))
        : h("p", { class: "muted" }, "No knowledge sources are set up."),
      h("div", { class: "row" }, h("button", {
        type: "button",
        on: { click: () => { const list = get(["knowledge", "sources"]) || []; let n = list.length + 1; while (list.some((entry) => entry.id === `source-${n}`)) n += 1; const added = { id: `source-${n}`, type: "website", url: "" }; list.push(added); editing.add(added); put(["knowledge", "sources"], list); touched(true); } },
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
        listField(["knowledge", "deny"], "Deny", "Patterns an answer may never contain, one per line.")));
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
    slices: [["organisation"], ["knowledge"], ["suggestions"]],
    async open(root) {
      D.fill(root, { about: aboutCard, sources: sourcesCard, suggest: suggestCard, advanced: advancedCard });
      await loadView("/tab/assistant/knowledge", renderKnowledge);
      await loadSuggestions();
      await loadAnswers();
    },
  });
})();
