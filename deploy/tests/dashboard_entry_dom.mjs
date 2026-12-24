// The Settings entry's script (deploy/chatwoot/seed_common.rb, DashboardEntry) run in jsdom
// against markup copied from Chatwoot v4.20.3's sidebar (SidebarGroupLeaf.vue): the link after
// "Agent bots", the frame over <main>, the way back through #inbox-core, and every case where
// it must add nothing. Usage: node dashboard_entry_dom.mjs SCRIPT_HTML_FILE
import { readFileSync } from "node:fs";
import { JSDOM, VirtualConsole } from "jsdom";

const html = readFileSync(process.argv[2], "utf8");
const source = html.replace(/^<script>\n/, "").replace(/<\/script>$/, "");
const CONSOLE_3 = "https://bot.example/tab?console=1";

// hidden: a closed Settings group (Chatwoot's v-show writes display:none on every leaf);
// active: the leaf of the page shown, with the classes Chatwoot gives it.
const leaf = (path, label, icon, { hidden = false, active = false } = {}) =>
  `<li class="py-0.5 ps-2 ms-3 relative"${hidden ? ' style="display: none;"' : ""}>` +
  `<a href="/app/accounts/3/settings/${path}" title="${label}" class="flex h-8 items-center${active ? " text-n-slate-12 bg-n-alpha-2 active" : ""}">` +
  `<span class="size-4 grid place-content-center rounded-full"><span class="${icon} size-4 inline-block"></span></span>` +
  `<div class="flex-1 truncate min-w-0 text-sm">${label}</div></a></li>`;
const settings = (state = {}) =>
  `<ul id="settings">${leaf("automation/list", "Automation", "i-lucide-repeat", state)}` +
  `${leaf("agent-bots", "Agent bots", "i-lucide-bot", state)}${leaf("macros", "Macros", "i-lucide-toy-brick", state)}</ul>`;
const page = (inner) => `<!doctype html><body><div id="app"><aside>${inner}</aside><main class="relative"><p>Chatwoot</p></main></div></body>`;

let failures = 0;
const errors = [];
function check(name, condition) {
  if (condition) console.log(`ok   ${name}`);
  else { failures += 1; console.log(`FAIL ${name}`); }
}
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function open(url, body) {
  const virtualConsole = new VirtualConsole();
  virtualConsole.on("jsdomError", (error) => errors.push(error.message));
  const dom = new JSDOM(body, { url, runScripts: "outside-only", pretendToBeVisual: true, virtualConsole });
  dom.window.addEventListener("error", (event) => errors.push(String(event.message)));
  dom.window.eval(source);
  return dom;
}
const labels = (dom) => [...dom.window.document.querySelectorAll("#settings li")].map((li) => li.textContent.trim());

// 1. the link follows Agent bots, and is not a copy of its destination.
let dom = open("https://chat.example/app/accounts/3/settings/agent-bots", page(settings()));
await wait(50);
check("the link comes after Agent bots, before Macros", JSON.stringify(labels(dom)) === JSON.stringify(["Automation", "Agent bots", "inbox-core", "Macros"]));
const entry = dom.window.document.getElementById("inbox-core-entry");
const link = entry.querySelector("a");
check("it points at #inbox-core with its own title", link.getAttribute("href") === "#inbox-core" && link.title === "inbox-core");
check("it has its own icon, not the bot's", entry.querySelector("span span").className.includes("i-lucide-inbox") && !entry.innerHTML.includes("i-lucide-bot"));
check("Agent bots is untouched", dom.window.document.querySelector('a[href$="/agent-bots"]').textContent.trim() === "Agent bots");

// 2. a click frames the console over the main area.
link.click();
const frame = dom.window.document.querySelector("main #inbox-core-console");
check("a click puts the console frame inside the main area", Boolean(frame) && frame.src === CONSOLE_3);
check("the address ends #inbox-core", dom.window.location.hash === "#inbox-core");
check("the entry is marked active", link.classList.contains("active"));

// 3. another sidebar link closes it.
const other = dom.window.document.querySelector('a[href$="/macros"]');
other.addEventListener("click", (event) => event.preventDefault());
other.click();
check("clicking another sidebar link removes the frame", !dom.window.document.getElementById("inbox-core-console"));

// 4. the sidebar is redrawn: the link comes back.
dom.window.document.getElementById("settings").innerHTML = leaf("agent-bots", "Agent bots", "i-lucide-bot");
await wait(250);
check("a redrawn sidebar gets the link again", dom.window.document.querySelectorAll("#inbox-core-entry").length === 1);
dom.window.close();

// 4b. Chatwoot's state is not copied: a page loaded at Agent bots, with its leaf highlighted.
dom = open("https://chat.example/app/accounts/3/settings/agent-bots", page(settings({ active: true })));
await wait(50);
const highlighted = (document) => ["text-n-slate-12", "bg-n-alpha-2", "active"].some((name) => document.querySelector("#inbox-core-entry a").classList.contains(name));
check("the entry does not inherit Agent bots' highlight", !highlighted(dom.window.document));
dom.window.document.querySelector("#inbox-core-entry a").click();
check("an open console highlights the entry as Chatwoot does", ["text-n-slate-12", "bg-n-alpha-2", "active"].every((name) => dom.window.document.querySelector("#inbox-core-entry a").classList.contains(name)));
dom.window.location.hash = "";
await wait(150);
check("a closed console takes the highlight off", !highlighted(dom.window.document));
dom.window.close();

// 4c. A page loaded outside Settings: the list is drawn and hidden, and opening Settings shows the entry too.
dom = open("https://chat.example/app/accounts/3/dashboard", page(settings({ hidden: true })));
await wait(50);
const entryRow = () => dom.window.document.getElementById("inbox-core-entry");
check("while the Settings group is closed the entry is hidden with it", Boolean(entryRow()) && entryRow().style.display === "none");
for (const li of dom.window.document.querySelectorAll("#settings li:not(#inbox-core-entry)")) li.style.display = "";
await wait(250);
check("when Settings opens the entry shows", entryRow().style.display === "");
for (const li of dom.window.document.querySelectorAll("#settings li:not(#inbox-core-entry)")) li.style.display = "none";
await wait(250);
check("when Settings closes the entry hides again", entryRow().style.display === "none");
dom.window.close();

// 5. a reload on #inbox-core returns to the frame, even when the list draws late.
dom = open("https://chat.example/app/accounts/3/dashboard#inbox-core", page(""));
check("no list yet: no link, no frame", !dom.window.document.getElementById("inbox-core-entry"));
dom.window.document.querySelector("aside").innerHTML = settings();
await wait(250);
check("when the list appears, the link and the frame are there", Boolean(dom.window.document.querySelector("main #inbox-core-console")) && labels(dom).includes("inbox-core"));
dom.window.location.hash = "";
await wait(20);
dom.window.dispatchEvent(new dom.window.HashChangeEvent("hashchange"));
check("leaving the hash closes the frame", !dom.window.document.getElementById("inbox-core-console"));
dom.window.close();

// 6. nothing is added where it should not be.
for (const [name, url, body] of [
  ["an account without inbox-core", "https://chat.example/app/accounts/9/settings/agent-bots", page(settings())],
  ["the sign-in page", "https://chat.example/app/login", page("<form></form>")],
  ["a page with no Settings list", "https://chat.example/app/accounts/3/dashboard", page("<ul id='settings'></ul>")],
]) {
  const quiet = open(url, body);
  await wait(250);
  check(`${name}: no link and no frame`, !quiet.window.document.getElementById("inbox-core-entry") && !quiet.window.document.getElementById("inbox-core-console"));
  quiet.window.close();
}

// 7. no main area: the link is there, a click does nothing and throws nothing.
dom = open("https://chat.example/app/accounts/3/settings/agent-bots", `<!doctype html><body><aside>${settings()}</aside></body>`);
await wait(50);
dom.window.document.querySelector("#inbox-core-entry a").click();
check("without a main area a click adds no frame", !dom.window.document.getElementById("inbox-core-console"));
dom.window.close();

// 8. a page with no body at all is no reason to throw.
open("https://chat.example/app/accounts/3/dashboard", "").window.close();

// 9. the signed-in agent's own token goes to the console frame, at its exact origin, when it asks.
const TOKEN = "own-token-0123456789";
const SESSION = { "access-token": "s1", "token-type": "Bearer", client: "c1", expiry: "9999999999", uid: "agent@example.com" };
function asking({ account = 3, cookie = SESSION, profile = { access_token: TOKEN }, status = 200, fail = false } = {}) {
  const live = open(`https://chat.example/app/accounts/${account}/dashboard`, page(settings()));
  const { document } = live.window;
  const calls = [];
  live.window.fetch = (path, init) => {
    calls.push({ path, init });
    if (fail) return Promise.reject(new Error("network"));
    return Promise.resolve({ ok: status === 200, status, json: () => Promise.resolve(profile) });
  };
  if (cookie) document.cookie = `cw_d_session_info=${encodeURIComponent(JSON.stringify(cookie))}`;
  const frame = document.createElement("iframe");
  document.body.appendChild(frame);
  const sent = [];
  Object.defineProperty(frame.contentWindow, "postMessage", { value: (message, target) => sent.push({ message, target }) });
  const ask = (origin, { source = frame.contentWindow, data = { type: "inbox-core:token-request" } } = {}) =>
    live.window.dispatchEvent(new live.window.MessageEvent("message", { data, origin, source }));
  return { live, calls, sent, ask, frame };
}
let probe = asking();
probe.ask("https://bot.example");
await wait(50);
check("the console frame gets the agent's own token, aimed at its own origin only",
  probe.sent.length === 1 && probe.sent[0].message.type === "inbox-core:token" && probe.sent[0].message.token === TOKEN && probe.sent[0].target === "https://bot.example");
check("the token is read from the profile with the dashboard's session",
  probe.calls.length === 1 && probe.calls[0].path === "/api/v1/profile" && probe.calls[0].init.credentials === "same-origin"
  && probe.calls[0].init.headers["access-token"] === "s1" && probe.calls[0].init.headers.uid === "agent@example.com");
check("the answer carries nothing but the type and the token", JSON.stringify(Object.keys(probe.sent[0].message).sort()) === JSON.stringify(["token", "type"]));
probe.live.window.close();

// A request from any other origin, or from anything but a frame of this page, gets nothing at all.
for (const origin of ["https://chat.example", "null", "http://bot.example", "https://bot.example:8443", "https://bot.example.evil.example", "https://evil.example", ""]) {
  probe = asking();
  probe.ask(origin);
  await wait(30);
  check(`a request from origin "${origin}" gets no answer and reads no profile`, probe.sent.length === 0 && probe.calls.length === 0);
  probe.live.window.close();
}
probe = asking();
probe.ask("https://bot.example", { source: probe.live.window });
probe.ask("https://bot.example", { source: null });
probe.ask("https://bot.example", { data: { type: "other" } });
probe.ask("https://bot.example", { data: "inbox-core:token-request" });
await wait(30);
check("a request that is not from a frame of this page, or not the request, gets no answer", probe.sent.length === 0 && probe.calls.length === 0);
probe.live.window.close();
probe = asking({ account: 9 });
probe.ask("https://bot.example");
await wait(30);
check("an account without inbox-core answers nothing", probe.sent.length === 0 && probe.calls.length === 0);
probe.live.window.close();

// Whatever goes wrong, the frame is told there is no token, so it shows the paste form without waiting.
for (const [name, options] of [
  ["no session cookie", { cookie: null }],
  ["a session cookie missing a header", { cookie: { ...SESSION, client: "" } }],
  ["Chatwoot refusing the profile", { status: 401 }],
  ["a profile with no access token", { profile: { id: 4 } }],
  ["a token too short to be one", { profile: { access_token: "short" } }],
  ["the request failing", { fail: true }],
]) {
  probe = asking(options);
  probe.ask("https://bot.example");
  await wait(50);
  check(`${name}: the frame is refused and no token is sent`, probe.sent.length === 1 && probe.sent[0].message.type === "inbox-core:token-unavailable" && !("token" in probe.sent[0].message));
  probe.live.window.close();
}

check("no script error in any case", errors.length === 0);
if (errors.length) console.log(errors.join("\n"));
process.exit(failures ? 1 : 0);
