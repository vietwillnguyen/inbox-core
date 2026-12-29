// The Assistant page: who the assistant is and how it sounds. Its name, tone, messages, languages,
// limits and quick replies are part of the one draft that the bar under every page counts. The
// request to change the name or icon is sent to the team at once, and says so. What the running
// version says today is shown read only.
"use strict";

(() => {
  const D = window.InboxDraft;
  const { S, h, get, put, clone, label, isTable, languages, langName, textField, numberField, selectField, checkField, perLanguage, field, secretField, uid, touched } = D;
  const renderSection = D.redraw;
  const C = () => window.InboxConsole;
  const $ = (id) => document.getElementById(id);
  const call = (...args) => C().call(...args);
  const status = (...args) => C().status(...args);
  const expired = (...args) => C().expired(...args);
  const el = (...args) => C().el(...args);
  const when = (...args) => C().when(...args);
  const loadView = (...args) => C().loadView(...args);

  const ICON_GLYPHS = { heart: "\u2665", star: "\u2605", leaf: "\u2766", sun: "\u2600" };
  const MAX_TONE = 400;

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

  function languageName(names, code) {
    return names[code] ? `${names[code]} (${code})` : code;
  }

  // What the running version says today, read only: the tone, every fixed reply, built in ones included,
  // and the AI disclosure lines.
  function renderLive(data) {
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

  // ---- quick replies ------------------------------------------------------------------------
  // Buttons that answer a tap from one knowledge entry. Settings hold the words and the entry's
  // id, never an answer: the entry's own reply is shown read-only, and written in the Knowledge.

  const PERSON = "person";
  const MAX_WORDS = 20;
  const MAX_NEXT = 3;
  const MAX_MENU = 10;
  const PREVIEW_CHANNELS = [
    ["web_widget", "Website chat"], ["messenger", "Messenger"], ["whatsapp", "WhatsApp"], ["instagram", "Instagram"],
  ];

  const Q = { channel: "web_widget", language: "", at: "", open: "" };

  function qrOf() {
    const q = clone(get(["quick_replies"]) || {});
    q.welcome = isTable(q.welcome) ? q.welcome : {};
    q.buttons = Array.isArray(q.buttons) ? q.buttons : [];
    return q;
  }

  // Emptied words, phrases and lists leave the draft, so the service's own defaults apply.
  function writeQr(q) {
    for (const code of Object.keys(q.welcome)) if (!String(q.welcome[code]).trim()) delete q.welcome[code];
    for (const b of q.buttons) {
      b.words = b.words || {};
      for (const code of Object.keys(b.words)) if (!String(b.words[code]).trim()) delete b.words[code];
      for (const key of ["phrases", "next"]) if (!b[key] || !b[key].length) delete b[key];
      if (!b.in_welcome) delete b.in_welcome;
      if (!b.entry) delete b.entry;
    }
    const out = {};
    if (Object.keys(q.welcome).length) out.welcome = q.welcome;
    if (q.buttons.length) out.buttons = q.buttons;
    put(["quick_replies"], Object.keys(out).length ? out : "");
  }

  // ``typed`` keeps focus where it is: only the preview and the outline's labels redraw.
  function qrEdit(change, typed) {
    const q = qrOf();
    change(q);
    writeQr(q);
    touched(!typed);
    if (typed) qrRefresh();
  }

  const qrEntries = () => (S.live && S.live.quick_reply_entries) || [];
  const qrEntry = (id) => qrEntries().find((e) => e.id === id);
  const qrTexts = () => (S.live && S.live.quick_reply_texts) || { person: {}, number_hint: {}, welcome: {} };
  const defaultLanguage = () => get(["triage", "default_language"]) || languages()[0] || "en";
  const previewLanguage = () => (languages().includes(Q.language) ? Q.language : defaultLanguage());

  function wordsOf(button, language) {
    const words = button.words || {};
    if (button.id === PERSON && !Object.keys(words).length) return qrTexts().person[language] || qrTexts().person[defaultLanguage()] || qrTexts().person.en || "Talk to a person";
    return words[language] || words[defaultLanguage()] || Object.values(words)[0] || "";
  }

  function allButtons(q) {
    return q.buttons.some((b) => b.id === PERSON) ? q.buttons : [...q.buttons, { id: PERSON, words: {} }];
  }

  // The entry is there and today's: what the service shows. "Talk to a person" has no entry.
  function visibleButton(button) {
    if (button.id === PERSON) return true;
    const entry = qrEntry(button.entry);
    return Boolean(entry && entry.current);
  }

  function menuOf(q, ids) {
    const all = allButtons(q);
    const listed = ids.map((id) => all.find((b) => b.id === id)).filter(Boolean).filter(visibleButton);
    if (!listed.length) return [];
    const person = all.find((b) => b.id === PERSON);
    return listed.some((b) => b.id === PERSON) ? listed : [...listed, person];
  }

  const welcomeMenu = (q) => (q.buttons.length ? menuOf(q, q.buttons.filter((b) => b.in_welcome).map((b) => b.id)) : []);
  const menuAfter = (q, button) => (button.next && button.next.length ? menuOf(q, button.next) : []);
  const onlyPerson = (menu) => menu.every((b) => b.id === PERSON);

  function uniqueId(q) {
    const taken = new Set(q.buttons.map((b) => b.id));
    for (let n = q.buttons.length + 1; ; n += 1) if (!taken.has(`button-${n}`)) return `button-${n}`;
  }

  // ---- the phone preview, as the service sends each channel ----

  function bubble(who, text) {
    return h("div", { class: `qr-bubble qr-bubble--${who}` }, text);
  }

  function menuView(menu, language, channel) {
    const words = menu.map((b) => wordsOf(b, language));
    if (channel === "instagram") {
      return bubble("bot", `${words.map((w, i) => `${i + 1}. ${w}`).join("\n")}\n${qrTexts().number_hint[language] || qrTexts().number_hint.en || ""}`);
    }
    if (channel === "whatsapp" && menu.length > 3) {
      return h("div", { class: "qr-wa-list", "data-menu": "list" },
        h("span", { class: "qr-chip qr-chip--wide" }, "Choose an item"),
        h("ul", null, menu.map((b) => h("li", { "data-button": b.id, on: { click: () => qrPreviewAt(b.id) } }, wordsOf(b, language)))));
    }
    const kind = channel === "whatsapp" ? "reply buttons" : "chips";
    return h("div", { class: `qr-menu qr-menu--${channel}`, "data-menu": kind },
      menu.map((b) => h("button", { type: "button", class: "qr-chip" + (channel === "whatsapp" ? " qr-chip--wide" : ""), "data-button": b.id, on: { click: () => qrPreviewAt(b.id) } }, wordsOf(b, language))));
  }

  function replyOf(q, button, language) {
    const entry = qrEntry(button.entry);
    if (!entry) return { note: "This button's entry was not found, so the button is hidden." };
    if (!entry.current) return { note: "This button's entry has expired, so the button is hidden." };
    const reply = entry.replies[language];
    if (reply) return { text: reply };
    return { note: `No ${langName(language)} reply is written in ${entry.id}. The model answers from that one entry alone.` };
  }

  function previewBody(q, language, channel) {
    const rows = [];
    const welcome = welcomeMenu(q);
    const at = Q.at ? allButtons(q).find((b) => b.id === Q.at) : null;
    if (at && at.id !== PERSON) {
      rows.push(bubble("visitor", wordsOf(at, language)));
      const reply = replyOf(q, at, language);
      rows.push(reply.text ? bubble("bot", reply.text) : h("p", { class: "qr-note" }, reply.note));
      const next = menuAfter(q, at);
      if (next.length && visibleButton(at)) rows.push(menuView(next, language, channel));
    } else if (at) {
      rows.push(bubble("visitor", wordsOf(at, language)));
      rows.push(h("p", { class: "qr-note" }, "A person takes over the conversation."));
    } else if (!welcome.length || onlyPerson(welcome)) {
      rows.push(h("p", { class: "qr-note" }, "No menu yet. A greeting is answered the usual way until a button with a current entry is in the welcome menu."));
    } else {
      const text = (q.welcome[language] || q.welcome[defaultLanguage()] || Object.values(q.welcome)[0] || qrTexts().welcome[language] || qrTexts().welcome.en || "");
      rows.push(bubble("visitor", language === "vi" ? "Xin chào" : "Hi"));
      rows.push(bubble("bot", text));
      rows.push(menuView(welcome, language, channel));
    }
    return rows;
  }

  function qrRefresh() {
    const q = qrOf();
    const box = S.root.querySelector("#qr-phone-body");
    if (box) box.replaceChildren(...previewBody(q, previewLanguage(), Q.channel));
    for (const node of S.root.querySelectorAll("[data-qr-title]")) {
      const button = allButtons(q).find((b) => b.id === node.dataset.qrTitle);
      if (button) node.textContent = wordsOf(button, previewLanguage()) || "(no words yet)";
    }
    for (const node of S.root.querySelectorAll("[data-qr-menu-count]")) node.textContent = menuCountText(q);
  }

  function qrPreviewAt(id) {
    Q.at = id;
    qrRefresh();
    syncPreviewControls();
  }

  function syncPreviewControls() {
    const back = S.root.querySelector("#qr-phone-back");
    if (back) back.hidden = !Q.at;
  }

  function menuCountText(q) {
    const menu = welcomeMenu(q);
    return q.buttons.length ? `Welcome menu: ${menu.length} of ${MAX_MENU} buttons, Talk to a person included.` : "No buttons yet.";
  }

  function phone(q) {
    const language = previewLanguage();
    return h("aside", { class: "qr-phone", "aria-label": "Preview" },
      h("div", { class: "qr-phone__tabs", role: "group", "aria-label": "Preview channel" },
        PREVIEW_CHANNELS.map(([kind, name]) => h("button", {
          type: "button", "data-channel": kind, "aria-pressed": String(Q.channel === kind),
          on: { click: () => { Q.channel = kind; renderSection(); } },
        }, name))),
      h("div", { class: "qr-phone__lang" },
        h("label", { for: "qr-language" }, "Language"),
        h("select", { id: "qr-language", on: { change: (event) => { Q.language = event.target.value; renderSection(); } } },
          languages().map((code) => h("option", { value: code, selected: code === language }, `${code} ${langName(code) === code ? "" : langName(code)}`.trim())))),
      h("div", { class: "qr-phone__screen", id: "qr-phone-body", "aria-live": "polite" }, previewBody(q, language, Q.channel)),
      h("button", { type: "button", class: "link", id: "qr-phone-back", hidden: !Q.at, on: { click: () => { Q.at = ""; qrRefresh(); syncPreviewControls(); } } }, "Back to the welcome menu"),
      h("p", { class: "hint" }, Q.channel === "instagram"
        ? "Instagram draws no buttons: the menu is numbered lines, and a reply of the number is a tap."
        : Q.channel === "whatsapp"
          ? "WhatsApp draws up to 3 reply buttons, and a list behind \"Choose an item\" past that."
          : Q.channel === "messenger" ? "Messenger quick replies, 20 characters each." : "Website chat buttons. Tap one to see its answer."));
  }

  // ---- the outline and a button's editor ----

  function wordsInput(button, code) {
    const id = uid();
    const count = h("span", { class: "qr-count", "aria-live": "polite" });
    const paint = (text) => {
      const n = [...text].length;
      count.textContent = `${n}/${MAX_WORDS}`;
      count.className = "qr-count" + (n > MAX_WORDS ? " qr-count--over" : "");
      count.title = n > MAX_WORDS ? `${n - MAX_WORDS} over: Messenger shows at most ${MAX_WORDS} characters` : "";
    };
    const current = (button.words || {})[code] || "";
    paint(current);
    return h("div", { class: "field" },
      h("label", { for: id }, `Words in ${langName(code)} (${code})`),
      h("div", { class: "row" },
        h("input", {
          id, type: "text", spellcheck: "false", value: current, "data-words": code,
          on: { input: (event) => { paint(event.target.value); qrEdit((q) => { const own = q.buttons.find((b) => b.id === button.id); own.words = own.words || {}; own.words[code] = event.target.value; }, true); } },
        }),
        count));
  }

  function replyView(button) {
    const entry = qrEntry(button.entry);
    if (!button.entry) return h("p", { class: "hint" }, "Pick the knowledge entry this button answers from.");
    if (!entry) return h("p", { class: "note note--warn", "data-entry-state": "missing" }, `There is no entry ${button.entry}. The button is hidden and the publish check fails until you pick one that exists.`);
    return h("div", { class: "stack", "data-entry": entry.id },
      !entry.current ? h("p", { class: "note note--warn", "data-entry-state": "expired" }, `${entry.id} expired on ${entry.expires}. The button is hidden and the publish check fails.`) : null,
      languages().map((code) => {
        const id = uid();
        const reply = entry.replies[code];
        return h("div", { class: "field" },
          h("label", { for: id }, `Reply in ${langName(code)} (${code}), from the entry`),
          reply
            ? h("textarea", { id, readonly: true, rows: 2, "data-reply": code, "aria-readonly": "true" }, reply)
            : h("p", { id, class: "qr-missing", "data-missing-reply": code },
              h("span", { class: "pill pill--warn" }, `No ${code} reply`),
              ` The model answers ${langName(code)} visitors from this entry alone.`));
      }),
      h("p", { class: "hint" }, "A reply is written in the knowledge, so a fact is kept in one place. ",
        h("button", { type: "button", class: "link", "data-edit-knowledge": entry.id, on: { click: openKnowledge } }, "Edit in Knowledge")));
  }

  function openKnowledge() {
    const tab = document.querySelector('.tab-button[data-view="knowledge"]');
    if (tab) tab.click();
  }

  function buttonEditor(q, button) {
    const idField = uid();
    const offered = new Set(q.buttons.flatMap((b) => b.next || []));
    const isChild = offered.has(button.id);
    const others = q.buttons.filter((b) => b.id !== button.id && b.id !== PERSON);
    const picked = new Set(button.next || []);
    const at = (change, typed) => qrEdit((state) => change(state.buttons.find((b) => b.id === button.id), state), typed);
    return h("div", { class: "qr-editor", "data-editor": button.id },
      h("div", { class: "grid2" },
        languages().map((code) => wordsInput(button, code))),
      languages().length > 1 && languages().some((c) => !(button.words || {})[c]) && Object.keys(button.words || {}).length
        ? h("p", { class: "note note--warn", "data-missing-words": "" }, `Words are missing in ${languages().filter((c) => !(button.words || {})[c]).join(", ")}. Visitors in that language see ${langName(defaultLanguage())} words instead.`)
        : null,
      field(`${button.id}-phrases`, "Phrases that count as a tap", h("textarea", {
        id: `${button.id}-phrases`, rows: 2, spellcheck: "false", "data-phrases": "",
        on: { input: (event) => at((b) => { b.phrases = event.target.value.split("\n").map((l) => l.trim()).filter(Boolean); }, true) },
      }, (button.phrases || []).join("\n")), "One per line, any language. A message that is only one of these gets this button's answer."),
      field(idField, "Knowledge entry", h("select", {
        id: idField, "data-entry-select": "",
        on: { change: (event) => at((b) => { b.entry = event.target.value; }) },
      },
      h("option", { value: "", selected: !button.entry }, "Choose an entry"),
      qrEntries().map((entry) => h("option", { value: entry.id, selected: entry.id === button.entry }, `${entry.id} ${entry.title}${entry.current ? "" : " (expired)"}`)),
      button.entry && !qrEntry(button.entry) ? h("option", { value: button.entry, selected: true }, `${button.entry} (not found)`) : null)),
      replyView(button),
      isChild
        ? h("p", { class: "hint" }, "This button is offered after another answer, so it offers no buttons of its own: at most two levels.")
        : h("fieldset", { class: "group", "data-next": "" },
          h("legend", null, `Buttons to offer after the answer (up to ${MAX_NEXT})`),
          others.length ? others.map((other) => h("label", { class: "choice" }, h("input", {
            type: "checkbox", value: other.id, checked: picked.has(other.id),
            disabled: !picked.has(other.id) && (picked.size >= MAX_NEXT || Boolean((other.next || []).length)),
            on: { change: (event) => at((b) => {
              const set = new Set(b.next || []);
              if (event.target.checked) set.add(other.id); else set.delete(other.id);
              b.next = q.buttons.map((x) => x.id).filter((id) => set.has(id));
            }) },
          }), `${wordsOf(other, previewLanguage()) || other.id}`)) : h("p", { class: "hint" }, "Add another button to offer it here."),
          h("p", { class: "hint" }, "\"Talk to a person\" is added to every menu.")),
      h("label", { class: "choice" }, h("input", {
        type: "checkbox", checked: Boolean(button.in_welcome), "data-in-welcome": "",
        on: { change: (event) => at((b) => { b.in_welcome = event.target.checked; }) },
      }), "Show in the welcome menu"),
      h("div", { class: "row" },
        h("button", { type: "button", on: { click: () => { Q.at = button.id; qrRefresh(); syncPreviewControls(); } } }, "Show it in the preview"),
        h("button", { type: "button", class: "link", "aria-label": `Remove button ${button.id}`, on: { click: () => qrEdit((state) => {
          state.buttons = state.buttons.filter((b) => b.id !== button.id);
          for (const b of state.buttons) if (b.next) b.next = b.next.filter((id) => id !== button.id);
          if (Q.open === button.id) Q.open = "";
          if (Q.at === button.id) Q.at = "";
        }) } }, "Remove")));
  }

  function statusPills(button) {
    const pills = [];
    const entry = qrEntry(button.entry);
    if (!button.entry) pills.push(["no entry", true]);
    else if (!entry) pills.push(["entry not found", true]);
    else if (!entry.current) pills.push(["entry expired", true]);
    else if (languages().some((c) => !entry.replies[c])) pills.push([`no ${languages().filter((c) => !entry.replies[c]).join(", ")} reply`, true]);
    const missing = languages().filter((c) => !(button.words || {})[c]);
    if (Object.keys(button.words || {}).length && missing.length) pills.push([`no ${missing.join(", ")} words`, true]);
    return pills.map(([text, warn]) => h("span", { class: "pill" + (warn ? " pill--warn" : "") }, text));
  }

  function buttonRow(q, button, seen, depth) {
    const open = Q.open === button.id;
    const first = !seen.has(button.id);
    seen.add(button.id);
    return h("li", { class: "qr-row" + (depth ? " qr-row--child" : ""), "data-row": depth ? undefined : button.id, "data-child": depth ? button.id : undefined },
      h("div", { class: "category__head" },
        h("button", {
          type: "button", class: "link qr-row__title", "aria-expanded": String(open && first), "data-qr-title": button.id,
          on: { click: () => { Q.open = open ? "" : button.id; renderSection(); } },
        }, wordsOf(button, previewLanguage()) || "(no words yet)"),
        h("span", { class: "mono muted" }, button.id),
        statusPills(button)),
      open && first ? buttonEditor(q, button) : null);
  }

  function tree(q) {
    const seen = new Set();
    const rows = [];
    const place = (button, depth) => {
      rows.push(buttonRow(q, button, seen, depth));
      if (depth === 0) for (const id of button.next || []) {
        const child = q.buttons.find((b) => b.id === id);
        if (child) place(child, 1);
      }
    };
    // A listed "person" button only replaces the built-in words, so it is the locked row, not an editable one.
    const listed = q.buttons.filter((b) => b.id !== PERSON);
    listed.filter((b) => b.in_welcome).forEach((b) => place(b, 0));
    const elsewhere = listed.filter((b) => !b.in_welcome && !listed.some((o) => (o.next || []).includes(b.id)));
    return { welcome: rows, elsewhere, seen };
  }

  function personRow(q) {
    const own = q.buttons.find((b) => b.id === PERSON);
    return h("li", { class: "qr-row qr-row--built-in", "data-row": PERSON },
      h("div", { class: "category__head" },
        h("span", { class: "qr-row__title", "data-qr-title": PERSON }, wordsOf(own || { id: PERSON, words: {} }, previewLanguage())),
        h("span", { class: "mono muted" }, PERSON),
        h("span", { class: "pill" }, "built in"),
        h("span", { class: "muted" }, "On every menu. It hands the conversation to a person.")));
  }

  function quickSection() {
    const q = qrOf();
    const trees = tree(q);
    const rest = trees.elsewhere.map((b) => buttonRow(q, b, trees.seen, 0));
    for (const b of q.buttons) if (b.id !== PERSON && !trees.seen.has(b.id)) rest.push(buttonRow(q, b, trees.seen, 0));
    return [
      h("p", { class: "hint" }, "Buttons that answer a visitor's tap, or a message that is only the button's words, with the reply written in one knowledge entry and no model. Visitors on every channel see them; Instagram and Zalo get a numbered list."),
      h("div", { class: "qr" },
        h("div", { class: "qr__outline stack" },
          h("fieldset", { class: "group", "data-welcome": "" },
            h("legend", null, "Welcome text, sent when a visitor says hello"),
            languages().map((code) => {
              const id = uid();
              return field(id, `${langName(code)} (${code})`, h("textarea", {
                id, rows: 2, maxlength: 1000, "data-welcome-text": code,
                on: { input: (event) => qrEdit((state) => { state.welcome[code] = event.target.value; }, true) },
              }, q.welcome[code] || ""));
            })),
          h("h3", null, "Menu"),
          h("p", { class: "hint", "data-qr-menu-count": "" }, menuCountText(q)),
          h("ul", { class: "rows rows--cards", "data-outline": "" },
            trees.welcome,
            personRow(q)),
          rest.length ? h("div", { "data-not-offered": "" }, h("h3", null, "Not in the welcome menu or offered after an answer"), h("ul", { class: "rows rows--cards" }, rest)) : null,
          h("div", { class: "row" }, h("button", {
            type: "button", "data-add-button": "",
            on: { click: () => qrEdit((state) => {
              const id = uniqueId(state);
              state.buttons.push({ id, words: {}, entry: "", in_welcome: true });
              Q.open = id;
            }) },
          }, "Add a button"))),
        phone(q)),
    ];
  }


  // ---- the draft's parts ----

  function profileCard() {
    const note = D.chatwootReady()
      ? "Publishing renames Chatwoot's one assistant bot in place; it never makes a second."
      : (S.chatwoot && S.chatwoot.problem) || "The name changes what {agent} says in answers; Chatwoot's own bot keeps the name and icon in the client's file.";
    return D.draftCard("Profile", note,
      textField(["agent", "name"], "Name", { max: 40, hint: "Visitors see it on every answer. A line such as the AI disclosure can say {agent} for it." }),
      selectField(["agent", "icon"], "Icon", ["heart", "star", "leaf", "sun"].map((i) => [i, i]), { blank: "None", hint: D.chatwootReady() ? "None removes the bot's icon in Chatwoot." : undefined }));
  }

  function greetingCard() {
    return D.draftCard("Greeting and sign-off",
      "The words around an answer. The welcome text a visitor gets on saying hello is under Quick replies below, and the sign-off is under Tone.",
      perLanguage(["delivery", "holding"], "Holding message", "Sent when a person will reply."),
      perLanguage(["delivery", "links_label"], "Words before public links", "", { multiline: false }),
      checkField(["delivery", "show_sources"], "End a grounded answer with links to the public pages it used"),
      D.fold("more-messages", "More messages",
        perLanguage(["delivery", "still_waiting"], "Still waiting", "Replaces the built-in note when a visitor writes again after a hand-off nobody answered."),
        perLanguage(["delivery", "identity"], "Are you a bot?", "The answer to that question. Empty uses the built-in one."),
        perLanguage(["delivery", "disclosure"], "AI disclosure line", "Starts the first automatic reply. The default language's is required once any is set."),
        numberField(["delivery", "disclosure_after_hours"], "Disclose again after this many hours", { min: 0 }),
        numberField(["delivery", "reengage_after_hours"], "Step back in after this many hours of silence", { min: 0, hint: "0 is off." })));
  }

  function fixedCard() {
    const templates = get(["templates"]) || {};
    const list = [];
    for (const [category, byLanguage] of Object.entries(templates)) {
      for (const language of Object.keys(byLanguage)) list.push([category, language]);
    }
    return D.draftCard("Fixed replies by topic", "Sent as written, with no model. inbox-core's checks still apply to them.",
      h("ul", { class: "rows" }, list.map(([category, language]) => h(
        "li", { class: "rows__item rows__item--stack" },
        h("span", { class: "rows__main" }, h("span", null, `${D.topicLabel(category)}, ${langName(language)}`), D.codeName(`${category} (${language})`)),
        textField(["templates", category, language], "Text", { multiline: true, rows: 3 }),
        h("button", { type: "button", class: "link", "aria-label": `Remove the ${langName(language)} answer for ${D.topicLabel(category)}`, on: { click: () => { put(["templates", category, language], ""); touched(true); } } }, "Remove")))),
      h("form", {
        class: "row", on: {
          submit: (event) => {
            event.preventDefault();
            const category = event.target.elements.category.value;
            const language = event.target.elements.language.value;
            if (!category || !language) return;
            if (get(["templates", category, language]) === undefined) {
              // Empty on purpose: the code check refuses it until it is written, so no placeholder reaches a visitor.
              if (!D.isTable(S.draft.templates)) S.draft.templates = {};
              if (!D.isTable(S.draft.templates[category])) S.draft.templates[category] = {};
              S.draft.templates[category][language] = "";
            }
            touched(true);
          },
        },
      },
      h("select", { name: "category", "aria-label": "Topic" }, D.categoryNames().map((n) => h("option", { value: n }, D.topicLabel(n)))),
      h("select", { name: "language", "aria-label": "Language" }, languages().map((n) => h("option", { value: n }, `${langName(n)} (${n})`))),
      h("button", { type: "submit" }, "Add an answer")));
  }

  // Every setting that is keyed by a language goes with it, or the next check refuses the draft.
  function removeLanguage(code) {
    put(["triage", "languages", code], "");
    const auto = get(["delivery", "auto_languages"]);
    if (Array.isArray(auto)) put(["delivery", "auto_languages"], auto.filter((c) => c !== code));
    for (const name of ["holding", "still_waiting", "identity", "disclosure", "links_label"]) put(["delivery", name, code], "");
    put(["voice", "languages", code], "");
    for (const category of Object.keys(get(["templates"]) || {})) put(["templates", category, code], "");
    touched(true);
  }

  function languagesCard() {
    const codes = languages();
    const table = get(["triage", "languages"]) || {};
    const auto = get(["delivery", "auto_languages"]) || [];
    const toggle = (path, current, value, on) => {
      const set = new Set(current);
      if (on) set.add(value); else set.delete(value);
      put(path, [...set]);
      touched();
    };
    return D.draftCard("Languages", "The first language is the default.",
      h("ul", { class: "rows" }, codes.map((code) => h(
        "li", { class: "rows__item" },
        h("input", {
          type: "text", maxlength: 40, "aria-label": `Name of ${code}`, value: table[code],
          on: { input: (event) => { table[code] = event.target.value; touched(); } },
        }),
        D.codeName(code),
        h("label", { class: "choice" }, h("input", {
          type: "checkbox", checked: auto.includes(code),
          on: { change: (event) => toggle(["delivery", "auto_languages"], auto, code, event.target.checked) },
        }), "answers on its own"),
        h("button", { type: "button", class: "link", disabled: codes.length === 1, "aria-label": `Remove language ${langName(code)}`, on: { click: () => removeLanguage(code) } }, "Remove"))),
      ),
      h("form", {
        class: "row", on: {
          submit: (event) => {
            event.preventDefault();
            const code = event.target.elements.code.value.trim();
            const name = event.target.elements.name.value.trim();
            if (!code || !name) return;
            put(["triage", "languages", code], name);
            touched(true);
          },
        },
      },
      h("input", { name: "code", type: "text", maxlength: 12, placeholder: "code, such as fr", "aria-label": "New language code" }),
      h("input", { name: "name", type: "text", maxlength: 40, placeholder: "name, such as French", "aria-label": "New language name" }),
      h("button", { type: "submit" }, "Add a language")));
  }

  function voiceFields(prefix, inherit) {
    const choice = (name, text, values) => selectField([...prefix, name], text, values.map((v) => [v, v.replace("_", " ")]), { blank: inherit });
    return [
      textField([...prefix, "tone"], "Tone, in your own words", { multiline: true, max: MAX_TONE, hint: `Such as "cheerful and down to earth, short sentences". At most ${MAX_TONE} characters.` }),
      h("div", { class: "grid2" },
        choice("formality", "Formality", ["casual", "neutral", "formal"]),
        choice("warmth", "Warmth", ["reserved", "warm", "very_warm"]),
        choice("emoji", "Emoji", ["none", "few", "many"]),
        textField([...prefix, "sign_off"], "Sign-off", { max: 60 })),
    ];
  }

  function toneCard() {
    return D.draftCard("Tone", null,
      voiceFields(["voice"], "Not set"),
      h("h3", null, "By language"),
      h("p", { class: "hint" }, "A language inherits whatever it leaves empty."),
      languages().map((code) => {
        const key = `voice:${code}`;
        const open = S.opened.has(key) || Boolean(get(["voice", "languages", code]));
        return h("div", { class: "cases" },
          h("button", {
            type: "button", class: "link", "aria-expanded": String(open),
            on: { click: () => { if (S.opened.has(key)) S.opened.delete(key); else S.opened.add(key); renderSection(); } },
          }, `${langName(code)}${open ? "" : ": inherits all five"}`),
          open ? voiceFields(["voice", "languages", code], "Inherit") : null);
      }));
  }

  function limitsCard() {
    return D.draftCard("Limits", "How much the assistant may send. The delivery mode of each channel is on the Channels page.",
      h("div", { class: "grid2" },
        numberField(["delivery", "daily_send_cap"], "Replies a day, at most", { min: 0 }),
        numberField(["delivery", "per_sender_daily_cap"], "Replies a day to one person", { min: 0 }),
        numberField(["delivery", "max_bot_replies_per_conversation"], "Assistant replies in one conversation", { min: 1 }),
        textField(["delivery", "timezone"], "Time zone", { max: 60, hint: "Such as Europe/London." })),
      D.fold("history-reading", "Reading earlier messages in a conversation",
        h("p", { class: "hint" }, "Earlier messages in a conversation go to the model provider too, so the privacy wording must say so first. Reading them needs an agent's token, because a bot's may not list messages; a publish that turns it on without one is refused."),
        h("div", { class: "grid2" },
          numberField(["history", "turns"], "Earlier messages read", { min: 0, max: 20, hint: "0 or empty is off." }),
          numberField(["history", "max_chars"], "Characters of each", { min: 50, max: 2000 })),
        secretField("CHATWOOT_HISTORY_TOKEN", "History reader's token", D.chatwootReady() ? "" : "Typing it needs the host's step broker.")));
  }

  function quickCard() {
    return D.draftCard("Quick replies", null, quickSection());
  }

  // ---- the request to the team, and what the running version says ----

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

  D.define("assistant", {
    changed: () => Object.prototype.hasOwnProperty.call(S.secrets, "CHATWOOT_HISTORY_TOKEN"),
    slices: [["history"],
      ["agent"], ["voice"], ["templates"], ["quick_replies"], ["triage", "languages"], ["delivery", "auto_languages"],
      ["delivery", "holding"], ["delivery", "still_waiting"], ["delivery", "identity"], ["delivery", "disclosure"],
      ["delivery", "disclosure_after_hours"], ["delivery", "links_label"], ["delivery", "show_sources"],
      ["delivery", "reengage_after_hours"], ["delivery", "daily_send_cap"], ["delivery", "per_sender_daily_cap"],
      ["delivery", "max_bot_replies_per_conversation"], ["delivery", "timezone"],
    ],
    async open(root) {
      D.fill(root, { profile: profileCard, greeting: greetingCard, languages: languagesCard, tone: toneCard, limits: limitsCard, fixed: fixedCard, quick: quickCard });
      await loadView("/tab/assistant/identity", renderIdentity);
      await loadView("/tab/assistant/responses", renderLive);
    },
  });
})();
