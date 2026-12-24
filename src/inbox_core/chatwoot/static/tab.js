// The inbox-core tab: the console. Plain script, no dependencies, no innerHTML.
//
// "This conversation" shows the held draft and why the conversation's messages
// were answered as they were. "Knowledge" also holds the suggested answers an administrator
// reviews and the approved answers the assistant uses. "Overview", "Knowledge", "Responses",
// "Identity", "Model and cost" and "Settings" are for Chatwoot administrators: the server
// refuses them to anyone else, so hiding their buttons is only a courtesy. No view shows
// message text a person did not open.
//
// The same page also opens from the "inbox-core" entry in Chatwoot's Settings list
// (DashboardEntry in deploy/chatwoot/seed_common.rb), framed over the main area with ?console=1. It then
// opens on the administrator views, has no conversation to show, and tells anyone who is not
// an administrator that the console is for administrators; the server refuses them either way.
//
// Chatwoot posts this frame the conversation and the "current agent", unsigned
// and to any origin. The conversation id is used only to choose what to ask
// for; the server decides what this signed-in agent may see and do. The
// agent's identity comes from the session the server minted after checking
// their own Chatwoot token with Chatwoot.
//
// The token comes without a paste when the dashboard script (DashboardEntry in
// deploy/chatwoot/seed_common.rb) answers: this page asks its parent, the script reads the signed-in
// agent's own token from Chatwoot's profile and posts it back to this page's exact origin, and it is
// exchanged at /tab/session as a pasted one is. The token is held in a variable only for that
// exchange, never kept and never logged. Without an answer the paste form below is the way in.
"use strict";

(() => {
  const CHATWOOT_ORIGIN = document.documentElement.dataset.chatwootOrigin;
  const SESSION_KEY = "inbox-core-tab-session";
  const $ = (id) => document.getElementById(id);
  let conversationId = null;
  const CONSOLE = new URLSearchParams(window.location.search).get("console") === "1";
  if (CONSOLE) $("sign-in-title").textContent = "Sign in to the inbox-core console";

  const storage = {
    get() {
      try {
        const raw = window.sessionStorage.getItem(SESSION_KEY);
        if (!raw) return null;
        const session = JSON.parse(raw);
        if (!session.token || Date.parse(session.expires_at) <= Date.now()) return null;
        return session;
      } catch (_) {
        return null;
      }
    },
    set(session) {
      try { window.sessionStorage.setItem(SESSION_KEY, JSON.stringify(session)); } catch (_) { /* private mode */ }
    },
    clear() {
      try { window.sessionStorage.removeItem(SESSION_KEY); } catch (_) { /* private mode */ }
    },
  };
  let memorySession = null;
  const session = () => storage.get() || memorySession;

  // Wire format shared with the dashboard script; changing a name here changes it there.
  const TOKEN_REQUEST = "inbox-core:token-request";
  const TOKEN_ANSWER = "inbox-core:token";
  const TOKEN_REFUSED = "inbox-core:token-unavailable";
  // A parent without the script never answers; this is how long that is waited for.
  const AUTO_WAIT_MS = 4000;
  // A session the server refuses straight after a sign-in must not loop through signing in again.
  const AUTO_RETRY_AFTER_MS = 10000;
  let autoOff = false;
  let autoRunning = null;
  let autoLastSuccess = 0;

  function status(text, kind) {
    const el = $("status");
    el.textContent = text || "";
    el.className = "status" + (kind ? " " + kind : "");
  }

  const VIEWS = ["conversation", "overview", "knowledge", "responses", "identity", "models", "settings"];
  let view = "conversation";
  let screen = "outside";

  function show(id) {
    screen = id;
    $("outside").hidden = id !== "outside";
    $("sign-in").hidden = id !== "sign-in";
    $("not-admin").hidden = id !== "not-admin";
    const inApp = id === "drafts" || id === "empty";
    $("tabs").hidden = !inApp;
    for (const name of VIEWS) $("view-" + name).hidden = !inApp || name !== view;
    $("drafts").hidden = id !== "drafts";
    $("empty").hidden = id !== "empty" || CONSOLE;
    // The conversation's delivery mode belongs with its drafts, or with having none.
    $("mode").hidden = !inApp || !$("mode").textContent;
    const admin = Boolean(session() && session().administrator);
    for (const button of document.querySelectorAll(".tab-button")) {
      button.hidden = (button.hasAttribute("data-admin") && !admin) || (CONSOLE && button.dataset.view === "conversation");
      if (button.dataset.view === view) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    }
  }

  function showWho() {
    const current = session();
    $("who").hidden = !current;
    $("who-name").textContent = current ? "Signed in as " + (current.agent_name || "agent " + current.agent_id) : "";
  }

  function signOut(message) {
    storage.clear();
    memorySession = null;
    view = CONSOLE ? "overview" : "conversation";
    showWho();
    showSignIn(false);
    status(message || "", message ? "error" : "");
  }

  // The sign-in card: while Chatwoot is asked for the token the paste form waits out of sight.
  function showSignIn(waiting) {
    show("sign-in");
    $("sign-in-auto").hidden = !waiting;
    $("sign-in-paste").hidden = waiting;
  }

  // A session that ended: ask the dashboard again, and fall back to the form with the reason.
  // Several requests can see the 401 together; they share one renewal. A renewal after a person's
  // action says the action did not happen, because the server refused it and nothing was retried.
  let renewing = null;
  function expired(afterAction) {
    if (renewing) return renewing;
    renewing = (async () => {
      signOut("Your session ended. Sign in again.");
      if (await autoSignIn()) {
        await refresh();
        status(afterAction ? "Your session ended and you were signed in again. That did not go through: try it again." : "", afterAction ? "error" : "");
      } else {
        status("Your session ended. Sign in again.", "error");
      }
    })().finally(() => { renewing = null; });
    return renewing;
  }

  const refresh = () => (CONSOLE ? enterConsole() : loadActive());

  function requestAgentToken() {
    return new Promise((resolve) => {
      let timer = null;
      const finish = (token) => {
        window.removeEventListener("message", onAnswer);
        window.clearTimeout(timer);
        resolve(token);
      };
      function onAnswer(event) {
        if (event.origin !== CHATWOOT_ORIGIN || event.source !== window.parent) return;
        const data = event.data;
        if (!data || typeof data !== "object") return;
        if (data.type === TOKEN_ANSWER && typeof data.token === "string" && data.token) finish(data.token);
        else if (data.type === TOKEN_REFUSED) finish(null);
      }
      window.addEventListener("message", onAnswer);
      timer = window.setTimeout(() => finish(null), AUTO_WAIT_MS);
      window.parent.postMessage({ type: TOKEN_REQUEST }, CHATWOOT_ORIGIN);
    });
  }

  // True when the dashboard's own sign-in gave a session. Every other outcome leaves the paste form.
  function autoSignIn() {
    if (autoRunning) return autoRunning;
    if (autoOff || window.parent === window || Date.now() - autoLastSuccess < AUTO_RETRY_AFTER_MS) {
      showSignIn(false);
      return Promise.resolve(false);
    }
    showSignIn(true);
    status("");
    autoRunning = (async () => {
      let token = await requestAgentToken();
      let result = null;
      try {
        result = token ? await createSession(token) : null;
      } catch (_) {
        showSignIn(false);
        status("Could not reach inbox-core to sign you in. Paste your access token, or reload.", "error");
        return false;
      } finally {
        token = null;
      }
      if (result && result.ok) {
        autoLastSuccess = Date.now();
        return true;
      }
      showSignIn(false);
      if (result) status((result.data && result.data.error) || `Sign-in failed (HTTP ${result.status}).`, "error");
      return false;
    })().finally(() => { autoRunning = null; });
    return autoRunning;
  }

  // Exchanges a Chatwoot access token, pasted or from the dashboard, for this tab's session.
  async function createSession(chatwootToken) {
    const result = await call("POST", "/tab/session", { chatwoot_token: chatwootToken });
    if (!result.ok) return result;
    const current = {
      token: result.data.session_token,
      agent_id: result.data.agent_id,
      agent_name: result.data.agent_name,
      administrator: result.data.administrator === true,
      expires_at: result.data.expires_at,
    };
    memorySession = current;
    storage.set(current);
    return result;
  }

  async function call(method, path, body) {
    const current = session();
    const headers = { Accept: "application/json" };
    if (current) headers.Authorization = "Bearer " + current.token;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetch(path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "omit",
      cache: "no-store",
    });
    let data = null;
    try { data = await response.json(); } catch (_) { data = null; }
    return { ok: response.ok, status: response.status, data };
  }

  function formatWhen(iso) {
    const at = new Date(iso);
    if (Number.isNaN(at.getTime())) return "";
    return "Held " + at.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  }

  function label(value) {
    return String(value || "").replace(/_/g, " ");
  }

  function render(list) {
    $("mode").textContent = list.mode
      ? `Delivery mode here: ${list.mode}` + (list.mode_from ? ` (${list.mode_from})` : "")
      : "";
    const container = $("drafts");
    container.replaceChildren();
    if (!list.drafts.length) {
      show("empty");
      return;
    }
    for (const draft of list.drafts) container.appendChild(renderDraft(draft));
    show("drafts");
  }

  function renderDraft(draft) {
    const node = $("draft-template").content.firstElementChild.cloneNode(true);
    const field = (name) => node.querySelector(`[data-field="${name}"]`);
    field("kind").textContent = draft.kind === "holding" ? "Holding message" : "Proposed answer";
    field("when").textContent = formatWhen(draft.created_at);
    field("category").textContent = label(draft.category) || "-";
    field("tier").textContent = label(draft.tier) || "-";
    field("confidence").textContent =
      typeof draft.confidence === "number" ? Math.round(draft.confidence * 100) + "%" : "-";
    field("held").textContent = draft.held_because || "-";
    const sources = field("sources");
    for (const source of draft.sources) {
      const item = document.createElement("li");
      item.textContent = source.title ? `${source.id} ${source.title}` : source.id;
      sources.appendChild(item);
    }
    field("sources-wrap").hidden = draft.sources.length === 0;
    const text = node.querySelector("textarea");
    const textId = `draft-${draft.id}`;
    text.id = textId;
    node.querySelector(".draft__label").htmlFor = textId;
    text.value = draft.text;
    text.addEventListener("input", () => {
      field("edited").hidden = text.value.trim() === draft.text.trim();
    });
    const buttons = node.querySelectorAll("button");
    const busy = (on) => buttons.forEach((b) => { b.disabled = on; });
    node.querySelector('[data-action="send"]').addEventListener("click", async () => {
      if (!text.value.trim()) { status("A reply cannot be empty.", "error"); return; }
      busy(true);
      status("Sending...");
      const result = await call("POST", `/tab/conversations/${conversationId}/drafts/${draft.id}/send`, {
        text: text.value,
        action_token: draft.action_token,
      });
      afterAction(result, result.data && result.data.outcome === "sent_edited" ? "Sent, with your edits." : "Sent to the visitor.");
      busy(false);
    });
    node.querySelector('[data-action="discard"]').addEventListener("click", async () => {
      busy(true);
      const result = await call("POST", `/tab/conversations/${conversationId}/drafts/${draft.id}/discard`, {
        action_token: draft.action_token,
      });
      afterAction(result, "Draft discarded. Nothing was sent.");
      busy(false);
    });
    return node;
  }

  async function afterAction(result, success) {
    if (result.status === 401) { expired(true); return; }
    await load();
    if (result.ok) status(success, "ok");
    else status((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`, "error");
  }

  async function load() {
    if (!conversationId) return;
    if (!session() && !(await autoSignIn())) { showWho(); return; }
    showWho();
    const result = await call("GET", `/tab/conversations/${conversationId}/drafts`);
    if (result.status === 401) { expired(); return; }
    if (!result.ok) {
      show("empty");
      status((result.data && result.data.error) || `Could not load drafts (HTTP ${result.status}).`, "error");
      return;
    }
    render(result.data);
  }

  // The console opened from Chatwoot's Settings: administrator views only.
  async function enterConsole() {
    if (!session() && !(await autoSignIn())) { showWho(); return; }
    showWho();
    if (!session().administrator) { show("not-admin"); return; }
    if (view === "conversation") view = "overview";
    show("empty");
    await loadActive();
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function when(iso) {
    const at = new Date(iso);
    if (!iso || Number.isNaN(at.getTime())) return "";
    return at.toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  }

  async function loadView(path, onData, noteId) {
    const result = await call("GET", path);
    if (result.status === 401) { expired(); return; }
    if (!result.ok) {
      status((result.data && result.data.error) || `Could not load this view (HTTP ${result.status}).`, "error");
      return;
    }
    status("");
    onData(result.data);
  }

  function renderWhy(data) {
    const list = $("why-list");
    list.replaceChildren();
    $("why-note").textContent = !data.kept
      ? "This service keeps no audit record, so there is nothing to explain here."
      : data.messages.length ? "" : "inbox-core has not handled a message in this conversation yet.";
    data.messages.forEach((message, index) => {
      const card = el("details", "card why");
      card.open = index === 0;
      const summary = el("summary", "why__head");
      summary.appendChild(el("span", "pill pill--kind", message.decision || "handled"));
      summary.appendChild(el("span", "muted", when(message.at ? message.at + "Z" : "")));
      card.appendChild(summary);
      if (message.reason) card.appendChild(el("p", "muted why__reason", message.reason));
      const steps = el("ol", "steps");
      renderSteps(steps, message.steps);
      card.appendChild(steps);
      list.appendChild(card);
    });
  }

  function renderSteps(list, steps) {
    list.replaceChildren();
    for (const step of steps) {
      const item = el("li", "step step--" + (step.tone || "plain"));
      const head = el("div", "step__head");
      head.appendChild(el("b", "", step.title));
      head.appendChild(el("span", "pill pill--" + step.decided_by, step.decided_by === "record" ? "record" : step.decided_by));
      item.appendChild(head);
      item.appendChild(el("p", "step__result", step.result));
      if (step.items.length) {
        const sub = el("ul", "step__items");
        for (const entry of step.items) sub.appendChild(el("li", "", describeItem(step.key, entry)));
        item.appendChild(sub);
      }
      list.appendChild(item);
    }
  }

  function describeItem(key, entry) {
    if (key === "knowledge") {
      const name = entry.title ? `${entry.id} ${entry.title}` : entry.id;
      const score = typeof entry.score === "number" ? `, score ${entry.score}` : "";
      return `${name} (${entry.used ? "used" : "not used"}${score})`;
    }
    return `${entry.label}: ${entry.value}`;
  }

  async function loadWhy() {
    if (!conversationId) return;
    await loadView(`/tab/conversations/${conversationId}/why`, renderWhy);
  }

  function renderOverview(data) {
    const inboxes = $("overview-channels");
    inboxes.replaceChildren();
    for (const inbox of data.inboxes) {
      const row = el("li", "rows__item");
      const name = el("div", "rows__main");
      name.appendChild(el("b", "", inbox.name));
      name.appendChild(el("span", "muted", `${inbox.channel}, ${inbox.origin}`));
      row.appendChild(name);
      row.appendChild(el("span", "pill pill--mode-" + inbox.mode, inbox.mode));
      inboxes.appendChild(row);
    }
    if (!data.inboxes.length) inboxes.appendChild(el("li", "muted", "No inboxes were listed when you signed in."));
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
      head.appendChild(el("b", "", source.id));
      head.appendChild(el("span", "pill pill--result-" + source.result, RESULT_TEXT[source.result] || source.result));
      card.appendChild(head);
      card.appendChild(el("p", "muted", source.provides));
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

  const ICON_GLYPHS = { heart: "\u2665", star: "\u2605", leaf: "\u2766", sun: "\u2600" };

  function languageName(languages, code) {
    return languages[code] ? `${languages[code]} (${code})` : code;
  }

  function renderResponses(data) {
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
        main.appendChild(el("b", "", label(category.name)));
        main.appendChild(el("span", "muted", category.description));
        row.appendChild(main);
        list.appendChild(row);
      }
      if (!group.categories.length) list.appendChild(el("li", "muted", "No category."));
      card.appendChild(list);
      groups.appendChild(card);
    }
    const threshold = data.confidence_threshold;
    if (typeof threshold === "number") {
      groups.appendChild(el("p", "muted", `The assistant answers only when the model is at least ${Math.round(threshold * 100)}% sure of the category, and only in a language this client lists.`));
    }
    $("responses-prices").textContent = data.money.prices_text;
    $("responses-senior").textContent = data.money.always_senior;
    const topics = $("responses-topics");
    topics.replaceChildren();
    for (const topic of data.money.topics) topics.appendChild(el("li", "rows__item", topic));
    if (!data.money.topics.length) topics.appendChild(el("li", "muted", "None. Every mention of money goes to a person."));
    const voice = $("responses-voice");
    voice.replaceChildren();
    $("responses-voice-note").textContent = data.voice.enabled
      ? "How replies should sound. It shapes the wording only; every check in code still runs."
      : "No tone is set, so replies use the assistant's plain default.";
    for (const style of data.voice.styles) {
      const where = style.language ? ` in ${languageName(data.languages, style.language)}` : "";
      for (const [name, value] of [["Tone", style.tone], ["Formality", style.formality], ["Warmth", style.warmth], ["Emoji", style.emoji], ["Sign-off", style.sign_off]]) {
        if (!value) continue;
        const cell = el("div");
        cell.appendChild(el("dt", "", name + where));
        cell.appendChild(el("dd", "", value));
        voice.appendChild(cell);
      }
    }
    const fixed = $("responses-fixed");
    fixed.replaceChildren();
    for (const reply of data.fixed_replies) {
      const row = el("li", "rows__item");
      const main = el("div", "rows__main");
      main.appendChild(el("b", "", reply.label));
      main.appendChild(el("span", "muted", languageName(data.languages, reply.language) + (reply.built_in ? ", built in" : "")));
      main.appendChild(el("span", "", reply.text));
      row.appendChild(main);
      fixed.appendChild(row);
    }
    if (!data.fixed_replies.length) fixed.appendChild(el("li", "muted", "None."));
    const disclosure = $("responses-disclosure");
    disclosure.replaceChildren();
    $("responses-disclosure-note").textContent = data.disclosure.on
      ? "Said at the start of a stretch of automatic replies" + (data.disclosure.after_hours ? `, and again after ${data.disclosure.after_hours} hours of quiet.` : ".")
      : "Off. Replies do not say they are automated unless a visitor asks.";
    for (const line of data.disclosure.lines) {
      const row = el("li", "rows__item");
      const main = el("div", "rows__main");
      main.appendChild(el("span", "muted", languageName(data.languages, line.language)));
      main.appendChild(el("span", "", line.text));
      row.appendChild(main);
      disclosure.appendChild(row);
    }
  }

  async function fillTryInboxes() {
    const select = $("try-inbox");
    if (select.dataset.filled) return;
    const result = await call("GET", "/tab/assistant/overview");
    if (!result.ok) return;
    select.dataset.filled = "yes";
    for (const inbox of result.data.inboxes) {
      const option = el("option", "", `${inbox.name} (${inbox.mode})`);
      option.value = String(inbox.inbox_id);
      select.appendChild(option);
    }
  }

  function renderTrial(data) {
    $("try-result").hidden = false;
    $("try-outcome").textContent = data.outcome_text;
    renderSteps($("try-steps"), data.steps);
    $("try-reply-wrap").hidden = !data.reply;
    $("try-reply").textContent = data.reply;
    $("try-disclosure").hidden = !data.disclosure;
    $("try-disclosure").textContent = data.disclosure ? "It would open with: " + data.disclosure : "";
  }

  function renderIdentity(data) {
    const facts = $("identity-facts");
    facts.replaceChildren();
    const add = (name, value) => {
      const cell = el("div");
      cell.appendChild(el("dt", "", name));
      cell.appendChild(el("dd", "", value));
      facts.appendChild(cell);
    };
    add("Name", data.name || "Not set");
    add("Icon", data.icon ? `${ICON_GLYPHS[data.icon] || ""} ${data.icon}` : "Not set");
    add("The seed would name Chatwoot's bot", data.in_chatwoot_as);
    const line = $("identity-disclosure");
    line.hidden = !data.disclosure_example;
    line.textContent = data.disclosure_example ? "Disclosure line: " + data.disclosure_example : "";
    $("identity-change").hidden = !data.can_request;
    $("identity-name").maxLength = data.name_max;
    $("identity-name").value = data.name || "";
    const icons = $("identity-icons");
    icons.replaceChildren(el("legend", "", "Icon"));
    for (const icon of data.icons) {
      const wrap = el("label", "choice");
      const input = el("input");
      input.type = "radio";
      input.name = "icon";
      input.value = icon;
      input.checked = icon === data.icon;
      wrap.appendChild(input);
      wrap.appendChild(el("span", "", ` ${ICON_GLYPHS[icon] || ""} ${icon}`));
      icons.appendChild(wrap);
    }
    const list = $("identity-requests");
    list.replaceChildren();
    if (!data.requests.length) list.appendChild(el("li", "muted", "Nothing is waiting."));
    for (const request of data.requests) {
      const row = el("li", "rows__item");
      const parts = [];
      if (request.name) parts.push(`name ${request.name}`);
      if (request.icon) parts.push(`icon ${request.icon}`);
      row.appendChild(el("span", "rows__main", parts.join(", ")));
      row.appendChild(el("span", "muted", when(request.at)));
      list.appendChild(row);
    }
  }

  // Model and cost. The order the page shows is local until "Apply this order";
  // the key field is cleared as soon as it is sent, whatever the answer.
  let routeOrder = [];
  let savedOrder = [];
  let modelData = null;

  const money = (value) => "$" + Number(value).toFixed(4);

  function renderRoutes() {
    const list = $("models-routes");
    list.replaceChildren();
    const byName = new Map(modelData.routes.map((route) => [route.route, route]));
    routeOrder.forEach((name, index) => {
      const route = byName.get(name);
      const row = el("li", "rows__item");
      const main = el("div", "rows__main");
      const head = el("b", "", `${index + 1}. ${name}`);
      main.appendChild(head);
      const details = [];
      if (route.needs_key) {
        details.push(route.present ? "key ending " + route.last_four : "no key");
        if (route.credit) details.push(route.credit);
        if (route.expires) details.push("allowance ends " + route.expires);
      } else {
        details.push("no key needed");
      }
      main.appendChild(el("span", "muted", details.join(", ")));
      row.appendChild(main);
      const side = el("div", "row");
      if (route.answered) side.appendChild(el("span", "pill pill--mode-auto", "answered last"));
      if (route.needs_key) side.appendChild(el("span", "pill pill--tier-" + (route.tier || "unknown"), route.tier || "tier unknown"));
      for (const [text, step] of [["Up", -1], ["Down", 1]]) {
        const button = el("button", "", text);
        button.type = "button";
        button.disabled = !modelData.can_change || index + step < 0 || index + step >= routeOrder.length;
        button.setAttribute("aria-label", `${text}: ${name}`);
        button.addEventListener("click", () => {
          [routeOrder[index], routeOrder[index + step]] = [routeOrder[index + step], routeOrder[index]];
          renderRoutes();
        });
        side.appendChild(button);
      }
      row.appendChild(side);
      list.appendChild(row);
    });
    const changed = routeOrder.join() !== savedOrder.join();
    $("models-save").disabled = !changed || !modelData.can_change || modelData.change.state === "pending";
    $("models-reset").disabled = !changed;
  }

  function changeText(change) {
    const what = change.what || "the last change";
    switch (change.state) {
      case "pending": return `Changing ${what}: the host is restarting the model gateway and checking every channel.`;
      case "applied": return `Changed ${what}: applied, and every channel passed its check.`;
      case "reverted": return `Changing ${what} failed a channel check, so the old settings are back.`;
      case "revert-failed": return `Changing ${what} failed a channel check, and the old settings did not pass either. Tell the team that runs inbox-core.`;
      case "failed": return `Changing ${what} could not be applied; nothing was changed.`;
      case "lost": return `Changing ${what} has not been picked up by the host. You can try again.`;
      default: return "";
    }
  }

  function table(title, rows) {
    const wrap = el("div");
    wrap.appendChild(el("h3", "", title));
    if (!rows.length) { wrap.appendChild(el("p", "muted", "No calls.")); return wrap; }
    const grid = el("table", "grid");
    const head = el("tr");
    for (const name of ["", "Calls", "Failed", "Fell back", "Cost"]) head.appendChild(el("th", "", name));
    grid.appendChild(head);
    for (const row of rows) {
      const tr = el("tr");
      tr.appendChild(el("td", "", label(row.name)));
      for (const value of [row.calls, row.failed, row.fallbacks]) tr.appendChild(el("td", "num", String(value)));
      tr.appendChild(el("td", "num", money(row.cost)));
      grid.appendChild(tr);
    }
    wrap.appendChild(grid);
    return wrap;
  }

  function renderModels(data) {
    modelData = data;
    const notes = [];
    if (data.store_error) notes.push("The secret store could not be read, so routes and keys are not shown.");
    else if (!data.can_change) notes.push("This service has no secret store, so routes and keys can be read here but not changed.");
    const change = changeText(data.change);
    if (change) notes.push(change);
    $("models-note").textContent = notes.join(" ");
    savedOrder = data.routes.map((route) => route.route);
    routeOrder = savedOrder.slice();
    renderRoutes();
    const spend = data.spend;
    const bar = $("models-bar");
    if (!spend.kept) {
      $("models-spend").textContent = "No spend record is kept here yet.";
      $("models-fallbacks").textContent = "";
      bar.hidden = true;
      $("models-tables").replaceChildren();
    } else {
      const percent = spend.budget > 0 ? Math.round((100 * spend.spent) / spend.budget) : 0;
      $("models-spend").textContent = `${money(spend.spent)} of ${money(spend.budget)} a day spent (${percent}%)` +
        (spend.renews ? `, renewing ${when(spend.renews)}` : "") + `. Today: ${spend.today.calls} calls.`;
      bar.hidden = false;
      bar.value = Math.min(100, percent);
      $("models-fallbacks").textContent = (spend.fresh ? "" : "This record is old: the spend watch may not be running. ") +
        `${spend.fallbacks} calls fell back to the next route in the last 7 days.`;
      const tables = $("models-tables");
      tables.replaceChildren(table("By route", spend.by.route), table("By channel", spend.by.channel), table("By purpose", spend.by.purpose));
    }
    const select = $("key-route");
    select.replaceChildren();
    for (const name of ["gemini", "openrouter"]) {
      const option = el("option", "", name);
      option.value = name;
      select.appendChild(option);
    }
    $("models-key-card").hidden = !data.can_change;
  }

  async function sendModelChange(path, body, done) {
    const result = await call("POST", path, body);
    if (result.status === 401) { expired(true); return false; }
    if (!result.ok) {
      status((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`, "error");
      return false;
    }
    await loadView("/tab/assistant/models", renderModels);
    status(done, "ok");
    return true;
  }

  async function loadActive() {
    if (!session() && !(await autoSignIn())) { showWho(); return; }
    showWho();
    if (view === "overview") await loadView("/tab/assistant/overview", renderOverview);
    else if (view === "knowledge") {
      await loadView("/tab/assistant/knowledge", renderKnowledge);
      await loadSuggestions();
      await loadAnswers();
    }
    else if (view === "responses") { await loadView("/tab/assistant/responses", renderResponses); await fillTryInboxes(); }
    else if (view === "identity") await loadView("/tab/assistant/identity", renderIdentity);
    else if (view === "models") await loadView("/tab/assistant/models", renderModels);
    else if (view === "settings") await window.InboxSettings.open({ call, status, expired, root: $("view-settings") });
    else { await load(); if (session()) await loadWhy(); }
  }

  for (const button of document.querySelectorAll(".tab-button")) {
    button.addEventListener("click", () => {
      view = button.dataset.view;
      show(screen === "empty" || screen === "drafts" ? screen : "empty");
      loadActive();
    });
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

  $("identity-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("identity-button");
    button.disabled = true;
    const chosen = document.querySelector('#identity-icons input[name="icon"]:checked');
    const name = $("identity-name").value.trim();
    const result = await call("POST", "/tab/assistant/identity/requests", {
      name: name || null,
      icon: chosen ? chosen.value : null,
    });
    button.disabled = false;
    if (result.status === 401) { expired(true); return; }
    if (!result.ok) {
      status((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`, "error");
      return;
    }
    await loadView("/tab/assistant/identity", renderIdentity);
    status("Recorded for the team that runs inbox-core. Nothing has changed yet.", "ok");
  });

  $("models-save").addEventListener("click", async () => {
    $("models-save").disabled = true;
    await sendModelChange("/tab/assistant/models/order", { routes: routeOrder }, "Sent. The host applies the new order in about a minute.");
    if (modelData) renderRoutes();
  });
  $("models-reset").addEventListener("click", () => { routeOrder = savedOrder.slice(); renderRoutes(); });

  $("key-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("key-value");
    const body = { route: $("key-route").value, key: input.value, tier: $("key-tier").value };
    if ($("key-expires").value) body.expires = $("key-expires").value;
    input.value = "";
    $("key-button").disabled = true;
    const result = await call("POST", "/tab/assistant/models/key", body);
    $("key-button").disabled = false;
    if (result.status === 401) { expired(true); return; }
    if (!result.ok) {
      status((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`, "error");
      return;
    }
    await loadView("/tab/assistant/models", renderModels);
    status(`Key ending ${result.data.last_four} sent. It is not shown again; the host applies it in about a minute.`, "ok");
  });

  $("sign-in-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("token");
    const button = $("sign-in-button");
    button.disabled = true;
    status("Checking with Chatwoot...");
    const result = await createSession(input.value.trim());
    input.value = "";
    button.disabled = false;
    if (!result.ok) {
      status((result.data && result.data.error) || `Sign-in failed (HTTP ${result.status}).`, "error");
      return;
    }
    status("");
    if (CONSOLE) await enterConsole();
    else await loadActive();
  });

  $("sign-out").addEventListener("click", () => {
    // A person who signs out asked not to be signed in again until the page is opened anew.
    autoOff = true;
    signOut("");
  });

  window.addEventListener("message", (event) => {
    if (event.origin !== CHATWOOT_ORIGIN || event.source !== window.parent) return;
    let message;
    try { message = JSON.parse(event.data); } catch (_) { return; }
    if (!message || message.event !== "appContext" || !message.data) return;
    const data = message.data;
    if (data.theme === "dark" || data.theme === "light") document.documentElement.dataset.theme = data.theme;
    const id = data.conversation && Number(data.conversation.id);
    if (!Number.isInteger(id) || id < 1) return;
    if (id !== conversationId) {
      conversationId = id;
      status("");
      loadActive();
    }
  });

  if (window.parent === window) {
    show("outside");
  } else if (CONSOLE) {
    view = "overview";
    enterConsole();
  } else {
    showWho();
    if (session()) show("drafts");
    else autoSignIn().then((signedIn) => { if (signedIn && !conversationId) { showWho(); show("drafts"); } });
    window.parent.postMessage("chatwoot-dashboard-app:fetch-info", CHATWOOT_ORIGIN);
  }
})();
