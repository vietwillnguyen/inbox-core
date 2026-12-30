// The Channels page: one table of every Chatwoot inbox by its name and kind of channel, whether the
// assistant answers there and in which mode, then who is told. All of it is part of the one draft
// that the bar under every page counts. An inbox the host keeps on a mode says so in words and
// cannot be changed here.
"use strict";

(() => {
  const D = window.InboxDraft;
  const { S, h, get, put, textField, numberField, listField, secretField, touched } = D;
  const C = () => window.InboxConsole;
  const loadView = (...args) => C().loadView(...args);

  const CHANNEL_KINDS = [
    ["web_widget", "Website chat"],
    ["messenger", "Messenger"],
    ["instagram", "Instagram"],
    ["whatsapp", "WhatsApp"],
    ["email", "Email"],
    ["zalo", "Zalo"],
  ];
  const MODE_NAMES = { off: "Off", draft: "Draft", auto: "Auto" };
  const EVENTS = [["hand_off", "Hand-offs"], ["draft_held", "Held drafts"], ["reminder", "Reminders"]];
  const HANDOFF_RULE = "inbox-core hand-off";

  // The inboxes the sign-in listed, with the mode they run in now; the table adds to them what the
  // step broker knows (whether the bot is attached) and what the draft holds for inboxes neither lists.
  let signedInList = [];
  // "loading" until the sign-in list answers, then "loaded" or "failed": an inbox is called unlisted,
  // or the account empty, only against a list that was read.
  let listState = "loading";

  const kindName = (kind) => (CHANNEL_KINDS.find(([k]) => k === kind) || [, ""])[1];
  const modeName = (mode) => MODE_NAMES[mode] || mode;

  function rows() {
    const found = new Map();
    for (const inbox of (S.chatwoot && S.chatwoot.inboxes) || []) {
      found.set(String(inbox.id), {
        id: String(inbox.id), name: inbox.name || `Inbox ${inbox.id}`, kind: inbox.kind,
        label: kindName(inbox.kind) || String(inbox.channel).replace(/^Channel::/, "") || "Other channel", attached: inbox.on,
      });
    }
    for (const inbox of signedInList) {
      const id = String(inbox.inbox_id);
      if (found.has(id)) continue;
      found.set(id, { id, name: inbox.name, kind: inbox.kind, label: inbox.channel, attached: null });
    }
    for (const id of Object.keys(get(["delivery", "inboxes"]) || {})) {
      if (found.has(id)) continue;
      found.set(id, listState === "loaded"
        ? { id, name: "An inbox Chatwoot does not list", kind: "", label: "Unknown", attached: null, stale: true }
        : { id, name: `Inbox ${id}`, kind: "", label: "Not read yet", attached: null });
    }
    return [...found.values()];
  }

  // The mode this version gives an inbox, and in words where it comes from; the host is not counted.
  function versionMode(row) {
    const d = get(["delivery"]) || {};
    const layers = [
      [(d.inboxes || {})[row.id], "set for this inbox"],
      [(d.channels || {})[row.kind], `this version's setting for ${row.label}`],
      [d.mode, "this version's setting for every channel"],
    ];
    for (const [mode, from] of layers) if (mode) return [mode, from];
    return ["off", "the default, off"];
  }

  // What the host keeps this inbox on, most specific first, or null. The host's off for every channel
  // wins over the rest, as the service resolves it.
  function heldByHost(row) {
    const o = D.hostOverrides();
    if (o.mode === "off") return ["off", "every inbox"];
    if (o.inboxes[row.id]) return [o.inboxes[row.id], "this inbox"];
    if (row.kind && o.channels[row.kind]) return [o.channels[row.kind], `every ${row.label} inbox`];
    if (o.mode) return [o.mode, "every inbox"];
    return null;
  }

  const isOn = (row) => {
    if (Object.prototype.hasOwnProperty.call(S.inboxes, row.id)) return S.inboxes[row.id];
    return row.attached;
  };

  function setOn(row, on) {
    S.inboxes[row.id] = on;
    // An inbox with no mode would be on and still send nothing, so it starts as the safe one; the
    // mode of an inbox the host keeps on one is not this version's to set.
    if (on && !heldByHost(row) && versionMode(row)[0] === "off") put(["delivery", "inboxes", row.id], "draft");
    touched(true);
  }

  function setMode(row, mode) {
    put(["delivery", "inboxes", row.id], mode);
    touched(true);
  }

  function inboxCell(row) {
    return h("th", { scope: "row", class: "table__name" },
      h("span", null, row.name), h("span", { class: "muted mono code-name" }, `Inbox ${row.id}`));
  }

  function assistantCell(row) {
    const on = isOn(row);
    if (row.stale) return h("td", null, h("span", { class: "muted" }, "Not listed"));
    if (on === null || on === undefined) {
      return h("td", null, h("span", { class: "muted" }, "Not shown"));
    }
    return h("td", null, h("label", { class: "choice" }, h("input", {
      type: "checkbox", checked: on, "aria-label": `Assistant answers ${row.name}`,
      on: { change: (event) => setOn(row, event.target.checked) },
    }), on ? "On" : "Off"));
  }

  function modeCell(row, held) {
    if (held) {
      const [mode, scope] = held;
      return h("td", null, h("span", { class: "pill pill--mode-" + mode }, modeName(mode)),
        h("p", { class: "hint" }, `The host keeps ${scope} on ${modeName(mode)}. Only the team that runs inbox-core can change that mode.`));
    }
    const [mode, from] = versionMode(row);
    const on = isOn(row);
    const choices = ["draft", "auto"];
    // With no switch to detach the bot, Off is the way to stop an inbox.
    if (mode === "off" || on === null || on === undefined) choices.unshift("off");
    const own = Boolean(((get(["delivery", "inboxes"]) || {})[row.id]));
    return h("td", null,
      h("select", {
        "aria-label": `Mode for ${row.name}`, disabled: on === false ? true : undefined,
        on: { change: (event) => setMode(row, event.target.value) },
      }, choices.map((choice) => h("option", { value: choice, selected: choice === mode }, modeName(choice)))),
      row.stale ? h("button", { type: "button", class: "link", "aria-label": `Remove the mode saved for inbox ${row.id}`, on: { click: () => { put(["delivery", "inboxes", row.id], ""); touched(true); } } }, "Remove") : null,
      !own && !row.stale ? h("p", { class: "hint" }, `From ${from}.`) : null,
      mode === "off" && on ? h("p", { class: "hint" }, "Answers nothing until you pick Draft or Auto.") : null);
  }

  function answersCard() {
    const list = rows();
    const note = D.chatwootReady()
      ? "Turning an inbox off detaches the bot in Chatwoot, so nobody is answered there until a person is. It happens when you publish. Draft holds each answer for a person to send; Auto sends it."
      : "The host's step broker is out of reach, so whether the assistant is attached to each inbox is not shown and not changed here. Each inbox's mode still is.";
    return D.draftCard("Where the assistant answers", note,
      list.length
        ? h("table", { class: "table", "data-list": listState },
          h("thead", null, h("tr", null, ["Inbox", "Channel", "Assistant", "Mode"].map((name) => h("th", { scope: "col" }, name)))),
          h("tbody", null, list.map((row) => {
            const held = row.stale ? null : heldByHost(row);
            return h("tr", { "data-inbox": row.id },
              inboxCell(row), h("td", null, row.label), assistantCell(row), modeCell(row, held));
          })))
        : h("p", { class: "hint" }, {
          loading: "Reading the inboxes.", failed: "The list of inboxes could not be read.", loaded: "This account has no inbox yet.",
        }[listState]));
  }

  // Chatwoot's own page for the rules that decide who a hand-off or a held draft is assigned to.
  function automationLink() {
    const origin = document.documentElement.dataset.chatwootOrigin;
    const account = S.chatwoot && S.chatwoot.account;
    if (!origin || !account) return null;
    return h("a", { href: `${origin}/app/accounts/${account}/settings/automation/list`, target: "_blank", rel: "noopener" }, "Open Chatwoot's Automation page");
  }

  function toldCard() {
    const events = get(["notifications", "events"]) || ["hand_off", "draft_held"];
    const places = get(["notifications", "urls"]) || [];
    return D.draftCard("Who is told", null,
      h("p", null, "Chatwoot tells whoever its automation rules assign a hand-off or a held draft to. A row of Who answers with its own rule goes to that rule's agent or team; otherwise the agent the deploy names (INBOX_CORE_ASSIGNEE_ID) gets it, or, with none set, the rule ",
        h("b", null, HANDOFF_RULE), " assigns one that nobody has to the person on call, and Chatwoot then notifies them. An agent is told when assigned. A team on a row is told only when Chatwoot gives the conversation to a team member who is online; with nobody online, nobody is told. Change who that is on Chatwoot's Automation page, not here."),
      h("p", null, automationLink()),
      D.fold("notify-outside", ["Also tell a place outside Chatwoot ", h("span", { class: "pill" }, places.length ? "On" : "Off")],
        h("p", { class: "hint" }, "These announce the same hand-offs and held drafts as the rule above, so a team that lives in Chatwoot needs only the first. Add a place, such as a team chat, to be told there as well, to be reminded of what still waits, or to keep quiet at night."),
        listField(["notifications", "urls"], "Where to send them", "One per line. Write a secret address as ${VARIABLE}, never the address itself; type what it stands for below.", false, true),
        D.notificationVariables().map((name) => secretField(name, `Secret for \${${name}}`, "")),
        h("fieldset", { class: "group" },
          h("legend", null, "Tell them about"),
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
        numberField(["notifications", "remind_after_minutes"], "Remind after this many minutes", { min: 1, hint: "Reminders for what still waits." }),
        h("div", { class: "grid2" },
          textField(["notifications", "quiet_hours", "start"], "Quiet hours start", { max: 5, hint: "Such as 22:00. Both or neither." }),
          textField(["notifications", "quiet_hours", "end"], "Quiet hours end", { max: 5 })),
        textField(["notifications", "link"], "Link to put in each", { max: 300 })));
  }

  D.define("channels", {
    slices: [["delivery", "inboxes"], ["notifications"]],
    changed: () => Object.keys(D.changedInboxes()).length > 0 ||
      Object.keys(S.secrets).some((name) => D.notificationVariables().includes(name)),
    async open(root) {
      D.fill(root, { answers: answersCard, told: toldCard });
      listState = "loading";
      await loadView("/tab/assistant/overview", (data) => { signedInList = data.inboxes || []; listState = "loaded"; });
      if (listState === "loading") listState = "failed";
      // The person may have left for another page while the list was read.
      if (S.page === "channels") D.redraw();
    },
  });
})();
