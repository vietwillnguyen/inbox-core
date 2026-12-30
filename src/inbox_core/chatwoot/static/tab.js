// The inbox-core tab: the console shell. Plain script, no dependencies, no innerHTML.
//
// "This conversation" shows the held draft and why the conversation's messages were answered as
// they were. The seven administrator pages (Home, Knowledge, Assistant, Who answers, Channels, Test,
// Models) are for Chatwoot administrators: the server refuses them to anyone else, so hiding their
// buttons is only a courtesy. Each page is its own script, page-*.js, and registers with the one
// draft in draft.js, which keeps a single draft and a single publish bar under every page. This
// file keeps the sign-in, the tabs and the conversation view, and gives the pages `InboxConsole`.
// No view shows message text a person did not open.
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

  const VIEWS = ["conversation", "home", "knowledge", "assistant", "who", "channels", "test", "models"];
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
    // One draft and one bar sit under every administrator page, and under nothing else.
    $("dock").hidden = !inApp || view === "conversation" || !(session() && session().administrator);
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
    view = CONSOLE ? "home" : "conversation";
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
      } finally {
        token = null;
      }
      if (result && result.ok) {
        autoLastSuccess = Date.now();
        return true;
      }
      showSignIn(false);
      if (result && result.status === 0) {
        status("Could not reach inbox-core to sign you in. Paste your access token, or reload.", "error");
      } else if (result) {
        status((result.data && result.data.error) || `Sign-in failed (HTTP ${result.status}).`, "error");
      }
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

  // A request that never got an answer (offline, reset) comes back as status 0 with this sentence,
  // so every caller's own refusal branch tells the person and frees its buttons.
  const UNREACHABLE = "Could not reach inbox-core. Try again.";

  async function call(method, path, body) {
    const current = session();
    const headers = { Accept: "application/json" };
    if (current) headers.Authorization = "Bearer " + current.token;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    let response;
    try {
      response = await fetch(path, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        credentials: "omit",
        cache: "no-store",
      });
    } catch (_) {
      return { ok: false, status: 0, data: { error: UNREACHABLE } };
    }
    let data = null;
    try { data = await response.json(); } catch (_) { data = null; }
    return { ok: response.ok, status: response.status, data };
  }

  // Fetches a file with the session and offers it as a download; a page never reads the token.
  async function download(path, filename) {
    const current = session();
    let response;
    try {
      response = await fetch(path, {
        headers: current ? { Authorization: "Bearer " + current.token } : {},
        credentials: "omit",
        cache: "no-store",
      });
    } catch (_) {
      return { ok: false, status: 0, error: UNREACHABLE };
    }
    if (!response.ok) return { ok: false, status: response.status };
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    // Safari starts reading the blob after click() returns, so the link is released later.
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    return { ok: true, status: response.status };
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
    $("draft-request").hidden = CONSOLE || list.can_draft !== true;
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

  // One press is one model call, so the button stays down until the answer is in.
  async function draftReply() {
    const button = $("draft-reply");
    const note = $("draft-reply-result");
    note.hidden = true;
    button.disabled = true;
    status("Writing a draft...");
    const result = await call("POST", `/tab/conversations/${conversationId}/draft-reply`);
    button.disabled = false;
    if (result.status === 401) { expired(true); return; }
    if (!result.ok) {
      status((result.data && result.data.error) || `That did not work (HTTP ${result.status}).`, "error");
      return;
    }
    if (result.data.outcome === "drafted") {
      await load();
      status("Draft ready. Nothing is sent until you send it.", "ok");
      return;
    }
    status("");
    note.textContent = "No draft was written. " + result.data.reason;
    note.hidden = false;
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
    if (view === "conversation") view = "home";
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


  // Every administrator page is its own file (page-*.js) that registers with the one draft; this
  // opens the chosen page and keeps the draft's bar under it.
  async function loadActive() {
    if (!session() && !(await autoSignIn())) { showWho(); return; }
    showWho();
    if (view === "conversation") { await load(); if (session()) await loadWhy(); return; }
    if (!session().administrator) return;
    await window.InboxDraft.enter(view, consoleApi, $("view-" + view));
  }

  function go(name) {
    view = name;
    show(screen === "empty" || screen === "drafts" ? screen : "empty");
    loadActive();
  }

  function refreshNav() {
    for (const button of document.querySelectorAll(".tab-button[data-view]")) {
      const changed = button.dataset.view !== "conversation" && window.InboxDraft.pageChanged(button.dataset.view);
      let dot = button.querySelector(".dot");
      if (changed && !dot) {
        dot = el("span", "dot");
        dot.setAttribute("role", "img");
        dot.setAttribute("aria-label", "changed");
        button.appendChild(dot);
      } else if (!changed && dot) {
        dot.remove();
      }
    }
  }

  // What the page files may use of the shell. A page never reads the session itself.
  const consoleApi = { call, download, status, expired, el, when, loadView, renderSteps, go, refreshNav, signOut };
  window.InboxConsole = consoleApi;

  for (const button of document.querySelectorAll(".tab-button")) {
    button.addEventListener("click", () => go(button.dataset.view));
  }

  $("draft-reply").addEventListener("click", draftReply);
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
    view = "home";
    enterConsole();
  } else {
    showWho();
    if (session()) show("drafts");
    else autoSignIn().then((signedIn) => { if (signedIn && !conversationId) { showWho(); show("drafts"); } });
    window.parent.postMessage("chatwoot-dashboard-app:fetch-info", CHATWOOT_ORIGIN);
  }
})();