// The Settings entry's script (deploy/chatwoot/seed_common.rb, DashboardEntry) run in jsdom
// against markup copied from Chatwoot v4.20.3's sidebar (SidebarGroupLeaf.vue): the link after
// "Agent bots", the frame over <main>, the way back through #inbox-core, and every case where
// it must add nothing. Usage: node dashboard_entry_dom.mjs SCRIPT_HTML_FILE
import { readFileSync } from "node:fs";
import { JSDOM, VirtualConsole } from "jsdom";

const html = readFileSync(process.argv[2], "utf8");
const source = html.replace(/^<script>\n/, "").replace(/<\/script>$/, "");
const CONSOLE_3 = "https://bot.example/tab?console=1";

const leaf = (path, label, icon) =>
  `<li class="py-0.5 ps-2 ms-3 relative"><a href="/app/accounts/3/settings/${path}" title="${label}" class="flex h-8 items-center">` +
  `<span class="size-4 grid place-content-center rounded-full"><span class="${icon} size-4 inline-block"></span></span>` +
  `<div class="flex-1 truncate min-w-0 text-sm">${label}</div></a></li>`;
const settings = () =>
  `<ul id="settings">${leaf("automation/list", "Automation", "i-lucide-repeat")}${leaf("agent-bots", "Agent bots", "i-lucide-bot")}` +
  `${leaf("macros", "Macros", "i-lucide-toy-brick")}</ul>`;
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
check("the link comes after Agent bots, before Macros", JSON.stringify(labels(dom)) === JSON.stringify(["Automation", "Agent bots", "inbox-core settings", "Macros"]));
const entry = dom.window.document.getElementById("inbox-core-entry");
const link = entry.querySelector("a");
check("it points at #inbox-core with its own title", link.getAttribute("href") === "#inbox-core" && link.title === "inbox-core settings");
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

// 5. a reload on #inbox-core returns to the frame, even when the list draws late.
dom = open("https://chat.example/app/accounts/3/dashboard#inbox-core", page(""));
check("no list yet: no link, no frame", !dom.window.document.getElementById("inbox-core-entry"));
dom.window.document.querySelector("aside").innerHTML = settings();
await wait(250);
check("when the list appears, the link and the frame are there", Boolean(dom.window.document.querySelector("main #inbox-core-console")) && labels(dom).includes("inbox-core settings"));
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

check("no script error in any case", errors.length === 0);
if (errors.length) console.log(errors.join("\n"));
process.exit(failures ? 1 : 0);
