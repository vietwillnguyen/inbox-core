// The Channels page: each inbox by its Chatwoot name, whether the assistant answers there, and in
// which mode, plus who is told. All of it is part of the one draft that the bar under every page
// counts; the list of inboxes as they stand is read only. A host override is shown as a sentence
// and cannot be edited here.
"use strict";

(() => {
  const D = window.InboxDraft;
  const { S, h, get, put, textField, numberField, selectField, listField, secretField, touched, MODES } = D;
  const C = () => window.InboxConsole;
  const $ = (id) => document.getElementById(id);
  const el = (...args) => C().el(...args);
  const loadView = (...args) => C().loadView(...args);

  const CHANNEL_KINDS = [
    ["web_widget", "Website chat"],
    ["messenger", "Messenger"],
    ["instagram", "Instagram"],
    ["whatsapp", "WhatsApp"],
    ["email", "Email"],
    ["zalo", "Zalo"],
  ];
  const EVENTS = [["hand_off", "Hand-offs"], ["draft_held", "Held drafts"], ["reminder", "Reminders"]];

  function effective(kind, inbox) {
    const o = D.hostOverrides();
    const d = get(["delivery"]) || {};
    if (o.mode === "off") return ["off", "the host's mode"];
    const layers = [
      [o.inboxes[inbox], "the host, for this inbox"], [o.channels[kind], "the host, for this channel"], [o.mode, "the host's mode"],
      [(d.inboxes || {})[inbox], "this version, for this inbox"], [(d.channels || {})[kind], "this version, for this channel"],
      [d.mode, "this version's mode"],
    ];
    for (const [mode, from] of layers) if (mode) return [mode, from];
    return ["off", "the default"];
  }

  function answersCard() {
    const rows = (S.chatwoot && S.chatwoot.inboxes) || [];
    return D.draftCard("Where the assistant answers",
      "Turning an inbox off detaches the bot in Chatwoot, so nobody is answered there until a person is. It happens when you publish.",
      rows.length
        ? h("ul", { class: "rows" }, rows.map((row) => {
          const on = Object.prototype.hasOwnProperty.call(S.inboxes, String(row.id)) ? S.inboxes[String(row.id)] : row.on;
          return h("li", { class: "rows__item" },
            D.inboxLabel(row.id),
            h("label", { class: "choice" }, h("input", {
              type: "checkbox", checked: on, "aria-label": `Assistant answers ${D.inboxName(row.id)}`,
              on: { change: (event) => { S.inboxes[String(row.id)] = event.target.checked; touched(true); } },
            }), on ? "Assistant answers" : "Assistant off"));
        }))
        : h("p", { class: "hint" }, D.chatwootReady() ? "This account has no inbox yet." : "The inboxes are not shown while the host's step broker is out of reach."));
  }

  function modesCard() {
    const inboxes = get(["delivery", "inboxes"]) || {};
    const free = ((S.chatwoot && S.chatwoot.inboxes) || []).filter((row) => inboxes[String(row.id)] === undefined);
    return D.draftCard("Delivery mode",
      "A mode for every channel, for one kind of channel or for one Chatwoot inbox. An inbox wins over its channel, and the host's override wins over both.",
      D.overrideNote(),
      selectField(["delivery", "mode"], "Mode for every channel", MODES.map((m) => [m, m]), { hint: "Off sends and drafts nothing. Draft holds each answer for a person. Auto sends it." }),
      h("h3", null, "By kind of channel"),
      h("ul", { class: "rows" }, CHANNEL_KINDS.map(([kind, name]) => {
        const [mode, from] = effective(kind, "");
        return h("li", { class: "rows__item" }, h("span", { class: "rows__main" }, h("span", null, name), h("span", { class: "muted" }, `Now ${mode}, from ${from}`)),
          selectField(["delivery", "channels", kind], `Mode for ${name}`, MODES.map((m) => [m, m]), { blank: "Use the global mode", redraw: true }));
      })),
      h("h3", null, "By inbox"),
      h("ul", { class: "rows" }, Object.keys(inboxes).map((id) => {
        const host = D.hostOverrides().inboxes[id];
        return h("li", { class: "rows__item" },
          h("span", { class: "rows__main" }, h("span", null, D.inboxName(id)), h("span", { class: "muted mono code-name" }, `Inbox ${id}`),
            host ? h("span", { class: "muted" }, `The host sets this inbox to ${host}, which wins`) : null),
          selectField(["delivery", "inboxes", id], `Mode for ${D.inboxName(id)}`, MODES.map((m) => [m, m]), { redraw: true }),
          h("button", { type: "button", class: "link", "aria-label": `Remove the mode for ${D.inboxName(id)}`, on: { click: () => { put(["delivery", "inboxes", id], ""); touched(true); } } }, "Remove"));
      })),
      h("form", {
        class: "row", on: {
          submit: (event) => {
            event.preventDefault();
            const id = event.target.elements.inbox.value.trim();
            if (!/^[1-9][0-9]*$/.test(id)) { S.api.status("Pick an inbox, or give its number as Chatwoot shows it in the inbox's address.", "error"); return; }
            if (get(["delivery", "inboxes", id]) === undefined) put(["delivery", "inboxes", id], "draft");
            touched(true);
          },
        },
      },
      free.length
        ? h("select", { name: "inbox", "aria-label": "Chatwoot inbox" }, free.map((row) => h("option", { value: String(row.id) }, `${row.name || "Unnamed inbox"} (inbox ${row.id})`)))
        : h("input", { name: "inbox", type: "text", inputmode: "numeric", maxlength: 12, placeholder: "inbox number", "aria-label": "Chatwoot inbox number" }),
      h("button", { type: "submit" }, "Set a mode for an inbox")));
  }

  function notificationsCard() {
    const events = get(["notifications", "events"]) || ["hand_off", "draft_held"];
    return D.draftCard("Tell the team", null,
      listField(["notifications", "urls"], "Where to send them", "One per line. Write a secret address as ${VARIABLE}, never the address itself; type what it stands for below.", false, true),
      D.notificationVariables().map((name) => secretField(name, `Secret for \${${name}}`, "")),
      h("fieldset", { class: "group" },
        h("legend", null, "Tell the team about"),
        EVENTS.map(([name, text]) => h("label", { class: "choice" }, h("input", {
          type: "checkbox", checked: events.includes(name),
          on: {
            change: (event) => {
              const set = new Set(get(["notifications", "events"]) || ["hand_off", "draft_held"]);
              if (event.target.checked) set.add(name); else set.delete(name);
              put(["notifications", "events"], EVENTS.map(([n]) => n).filter((n) => set.has(n)), true);
              touched();
            },
          },
        }), text))),
      numberField(["notifications", "remind_after_minutes"], "Remind after this many minutes", { min: 1 }),
      h("div", { class: "grid2" },
        textField(["notifications", "quiet_hours", "start"], "Quiet hours start", { max: 5, hint: "Such as 22:00. Both or neither." }),
        textField(["notifications", "quiet_hours", "end"], "Quiet hours end", { max: 5 })),
      textField(["notifications", "link"], "Link to put in each", { max: 300 }));
  }

  function renderInboxes(data) {
    const inboxes = $("overview-channels");
    inboxes.replaceChildren();
    for (const inbox of data.inboxes) {
      const row = el("li", "rows__item");
      const name = el("div", "rows__main");
      name.appendChild(el("b", "", inbox.name));
      name.appendChild(el("span", "muted", `${inbox.channel}, ${inbox.origin}`));
      name.appendChild(el("span", "muted mono code-name", `Inbox ${inbox.inbox_id}`));
      row.appendChild(name);
      row.appendChild(el("span", "pill pill--mode-" + inbox.mode, inbox.mode));
      inboxes.appendChild(row);
    }
    if (!data.inboxes.length) inboxes.appendChild(el("li", "muted", "No inboxes were listed when you signed in."));
  }

  D.define("channels", {
    slices: [["delivery", "mode"], ["delivery", "channels"], ["delivery", "inboxes"], ["notifications"]],
    changed: () => Object.keys(D.changedInboxes()).length > 0 ||
      Object.keys(S.secrets).some((name) => D.notificationVariables().includes(name)),
    async open(root) {
      D.fill(root, { answers: answersCard, modes: modesCard, notify: notificationsCard });
      await loadView("/tab/assistant/overview", renderInboxes);
    },
  });
})();
