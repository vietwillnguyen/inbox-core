// The Models page: which model route answers first, the keys, and what they cost. Everything
// here acts at once, through the host, and says so; none of it is part of the draft, so none of it
// counts in the publish bar.
"use strict";

(() => {
  const D = window.InboxDraft;
  const { label } = D;
  const C = () => window.InboxConsole;
  const $ = (id) => document.getElementById(id);
  const call = (...args) => C().call(...args);
  const status = (...args) => C().status(...args);
  const expired = (...args) => C().expired(...args);
  const el = (...args) => C().el(...args);
  const when = (...args) => C().when(...args);
  const loadView = (...args) => C().loadView(...args);

  // Models page. The order the page shows is local until "Apply this order";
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

  // The model that reads Instagram posts is a setting of its source, so it is a draft field here,
  // saved with the version through the one publish bar. It runs in the nightly sync, not here.
  function jobsCard() {
    const { h, get, textField } = D;
    const sources = get(["knowledge", "sources"]) || [];
    const rows = sources.flatMap((source, index) => source.type !== "instagram" ? [] : [
      h("li", { class: "category" },
        h("span", { class: "rows__main" },
          h("b", null, `Reading posts from Instagram account ${source.account_id || ""}`.trim()),
          h("span", { class: "muted mono code-name" }, source.id || `source ${index + 1}`)),
        textField(["knowledge", "sources", index, "model"], "Model", {
          max: 300,
          hint: "Reads which posts are events; empty means every post that names a date is an event. It runs in the nightly sync with the sync's own key, never in this service.",
        })),
    ]);
    return D.draftCard("What each job uses",
      "The routes above answer visitors. Other jobs name their own model where they are set up.",
      rows.length ? h("ul", { class: "rows rows--cards" }, rows) : h("p", { class: "muted" }, "No other job names a model yet."));
  }

  // The draft's models against the running version's, for the page's changed mark.
  const jobModels = (settings) => ((D.get(["knowledge", "sources"], settings) || [])
    .filter((source) => source.type === "instagram").map((source) => `${source.id}=${source.model || ""}`)).join("|");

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

  D.define("models", {
    slices: [],
    changed: () => Boolean(D.S.live) && jobModels(D.S.draft) !== jobModels(D.S.live.settings),
    async open(root) {
      D.fill(root, { jobs: jobsCard });
      await loadView("/tab/assistant/models", renderModels);
    },
  });
})();
