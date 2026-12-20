// The inbox-core tab: the console. Plain script, no dependencies, no innerHTML.
//
// "This conversation" shows the held draft and why the conversation's messages
// were answered as they were. "Overview" and "Knowledge" are for Chatwoot
// administrators: the server refuses them to anyone else, so hiding their
// buttons is only a courtesy. No view shows message text a person did not open.
//
// Chatwoot posts this frame the conversation and the "current agent", unsigned
// and to any origin. The conversation id is used only to choose what to ask
// for; the server decides what this signed-in agent may see and do. The
// agent's identity comes from the session the server minted after checking
// their own Chatwoot token with Chatwoot.
"use strict";

(() => {
  const CHATWOOT_ORIGIN = document.documentElement.dataset.chatwootOrigin;
  const SESSION_KEY = "inbox-core-tab-session";
  const $ = (id) => document.getElementById(id);
  let conversationId = null;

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

  function status(text, kind) {
    const el = $("status");
    el.textContent = text || "";
    el.className = "status" + (kind ? " " + kind : "");
  }

  const VIEWS = ["conversation", "overview", "knowledge"];
  let view = "conversation";
  let screen = "outside";

  function show(id) {
    screen = id;
    $("outside").hidden = id !== "outside";
    $("sign-in").hidden = id !== "sign-in";
    const inApp = id === "drafts" || id === "empty";
    $("tabs").hidden = !inApp;
    for (const name of VIEWS) $("view-" + name).hidden = !inApp || name !== view;
    $("drafts").hidden = id !== "drafts";
    $("empty").hidden = id !== "empty";
    // The conversation's delivery mode belongs with its drafts, or with having none.
    $("mode").hidden = !inApp || !$("mode").textContent;
    const admin = Boolean(session() && session().administrator);
    for (const button of document.querySelectorAll(".tab-button")) {
      button.hidden = button.hasAttribute("data-admin") && !admin;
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
    view = "conversation";
    showWho();
    show("sign-in");
    status(message || "", message ? "error" : "");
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
    if (result.status === 401) { signOut("Your session ended. Sign in again."); return; }
    await load();
    if (result.ok) status(success, "ok");
    else status((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`, "error");
  }

  async function load() {
    if (!conversationId) return;
    if (!session()) { showWho(); show("sign-in"); return; }
    showWho();
    const result = await call("GET", `/tab/conversations/${conversationId}/drafts`);
    if (result.status === 401) { signOut("Your session ended. Sign in again."); return; }
    if (!result.ok) {
      show("empty");
      status((result.data && result.data.error) || `Could not load drafts (HTTP ${result.status}).`, "error");
      return;
    }
    render(result.data);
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
    if (result.status === 401) { signOut("Your session ended. Sign in again."); return; }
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
      for (const step of message.steps) {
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
        steps.appendChild(item);
      }
      card.appendChild(steps);
      list.appendChild(card);
    });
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
  }

  const RESULT_TEXT = {
    ok: "Synced",
    gate_refused: "Secret gate refused the sync",
    failed: "Last sync failed",
    held_back: "Read, but not written: another source was refused",
    never_synced: "Not synced yet",
  };

  function renderKnowledge(data) {
    $("knowledge-note").textContent = data.status_kept
      ? (data.detail ? "The last sync failed: " + data.detail : "")
      : "No sync result is kept here yet, so last sync times are not available.";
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

  async function loadActive() {
    if (!session()) { showWho(); show("sign-in"); return; }
    if (view === "overview") await loadView("/tab/assistant/overview", renderOverview);
    else if (view === "knowledge") await loadView("/tab/assistant/knowledge", renderKnowledge);
    else { await load(); await loadWhy(); }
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
    if (result.status === 401) { signOut("Your session ended. Sign in again."); return; }
    if (!result.ok) {
      status((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`, "error");
      return;
    }
    input.value = "";
    await loadView("/tab/assistant/knowledge", renderKnowledge);
    status("Recorded for the team that runs inbox-core. It is not in your knowledge yet.", "ok");
  });

  $("sign-in-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("token");
    const button = $("sign-in-button");
    button.disabled = true;
    status("Checking with Chatwoot...");
    const result = await call("POST", "/tab/session", { chatwoot_token: input.value.trim() });
    input.value = "";
    button.disabled = false;
    if (!result.ok) {
      status((result.data && result.data.error) || `Sign-in failed (HTTP ${result.status}).`, "error");
      return;
    }
    const current = {
      token: result.data.session_token,
      agent_id: result.data.agent_id,
      agent_name: result.data.agent_name,
      administrator: result.data.administrator === true,
      expires_at: result.data.expires_at,
    };
    memorySession = current;
    storage.set(current);
    status("");
    await loadActive();
  });

  $("sign-out").addEventListener("click", () => signOut(""));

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
  } else {
    show(session() ? "drafts" : "sign-in");
    showWho();
    window.parent.postMessage("chatwoot-dashboard-app:fetch-info", CHATWOOT_ORIGIN);
  }
})();
