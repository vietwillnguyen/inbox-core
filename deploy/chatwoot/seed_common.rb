# Helpers shared by seed_installation.rb, seed_account.rb and account_destroy.rb. stack.sh
# and demo.sh run the first two as one script (cat), the hosted stack runs the
# installation seed once and the account seed once per client, and removes a client with
# account_destroy.rb, each with this file in front; the definitions are the same either way.
def person(email, password, name, type = nil)
  user = User.find_by(email: email)
  return user if user

  user = User.new(name: name, email: email, password: password)
  user.type = type if type
  user.skip_confirmation!
  user.save!
  user
end

# Writes installation settings where GlobalConfigService.load reads them, as
# Super Admin > Settings would. Whether Super Admin may edit one (locked) is
# left as Chatwoot made it.
def install_settings(values)
  values.each do |name, value|
    config = InstallationConfig.find_or_initialize_by(name: name)
    config.value = value
    config.locked = false if config.new_record?
    config.save!
  end
  GlobalConfig.clear_cache
end

# inbox-core's entry in Chatwoot's Settings list, put there by the one script
# Chatwoot's DASHBOARD_SCRIPTS installation setting adds to every dashboard page
# (app/views/layouts/vueapp.html.erb in v4.20.3; its Super Admin page does not list
# the setting, so it is written here, as the other installation settings are).
# It adds a link after "Agent bots", and a click frames the account's console over the main
# area. It also signs the agent in to the drafts tab and the console without a paste: when a
# frame at exactly the account's console origin asks, it reads the signed-in agent's own access
# token from Chatwoot's GET /api/v1/profile, with the session cookie the dashboard keeps, and
# posts it to that frame at that origin and nowhere else. It never logs or stores the token. It holds
# one console address for each account that has inbox-core, so accounts added later
# are merged into what is stored and an account removed is taken out, never replacing
# the others. deploy/tests/dashboard_entry_test.sh evaluates this file and runs SCRIPT in a DOM.
module DashboardEntry
  NAME = 'DASHBOARD_SCRIPTS'.freeze
  ENTRIES = %r{/\*inbox-core-entries\*/(.*?)/\*end-inbox-core-entries\*/}m
  ADDRESS = %r{\Ahttps?://[^\s"'<>\\]+\z}

  SCRIPT = <<~'JS'.freeze
    // inbox-core: a link to the console in Chatwoot's Settings list, after "Agent bots", and the
    // signed-in agent's own access token for the inbox-core frame that asks for it. It adds the link,
    // a frame and that answer, and nothing else, and adds nothing when the account has no console.
    (function () {
      "use strict";
      try {
        var ENTRIES = /*inbox-core-entries*/{}/*end-inbox-core-entries*/;
        var HASH = "#inbox-core";
        var ITEM = "inbox-core-entry";
        var FRAME = "inbox-core-console";

        function address() {
          var found = /^\/app\/accounts\/(\d+)(\/|$)/.exec(window.location.pathname);
          if (!found || !Object.prototype.hasOwnProperty.call(ENTRIES, found[1])) return null;
          return ENTRIES[found[1]];
        }

        function agentBots() {
          var side = document.querySelector("aside");
          return side ? side.querySelector('a[href$="/settings/agent-bots"]') : null;
        }

        function area() {
          var main = document.querySelector("main");
          if (!main) return null;
          if (window.getComputedStyle(main).position === "static") main.style.position = "relative";
          return main;
        }

        // Chatwoot's own classes for the open leaf, which its sidebar puts on the row of the
        // page shown and which a copy of a row must not keep.
        var STATE = ["text-n-slate-12", "bg-n-alpha-2", "active", "router-link-active", "router-link-exact-active"];

        function highlight(on) {
          var link = document.querySelector("#" + ITEM + " a");
          if (!link) return;
          for (var i = 0; i < STATE.length; i++) {
            if (on) link.classList.add(STATE[i]);
            else link.classList.remove(STATE[i]);
          }
        }

        // Chatwoot hides every leaf of a closed Settings group with an inline display:none; the
        // entry shows and hides with the Agent bots row it follows.
        function follow() {
          var item = document.getElementById(ITEM);
          var anchor = agentBots();
          var row = anchor && anchor.closest("li");
          if (item && row && item.style.display !== row.style.display) item.style.display = row.style.display;
        }

        function close() {
          var frame = document.getElementById(FRAME);
          if (frame) frame.remove();
          highlight(false);
        }

        function open() {
          var where = address();
          var main = area();
          if (!where || !main) return;
          var frame = document.getElementById(FRAME);
          if (frame && frame.parentNode === main) return;
          if (frame) frame.remove();
          frame = document.createElement("iframe");
          frame.id = FRAME;
          frame.title = "inbox-core";
          frame.src = where;
          frame.setAttribute("referrerpolicy", "no-referrer");
          frame.style.cssText = "position:absolute;inset:0;width:100%;height:100%;border:0;z-index:20;background:Canvas";
          main.appendChild(frame);
          highlight(true);
        }

        function sync() {
          if (window.location.hash === HASH && address()) open();
          else close();
        }

        function addLink() {
          if (!address() || document.getElementById(ITEM)) return;
          var anchor = agentBots();
          var row = anchor && anchor.closest("li");
          if (!row || !row.parentNode) return;
          var item = row.cloneNode(true);
          item.id = ITEM;
          item.removeAttribute("style");
          var link = item.querySelector("a");
          link.setAttribute("href", HASH);
          link.setAttribute("title", "inbox-core");
          for (var s = 0; s < STATE.length; s++) link.classList.remove(STATE[s]);
          link.removeAttribute("aria-current");
          var label = link.querySelector("div");
          if (label) label.textContent = "inbox-core";
          var icons = link.querySelectorAll("span");
          for (var i = 0; i < icons.length; i++) {
            icons[i].className = icons[i].className.replace(/\bi-[\w-]+/g, "i-lucide-inbox");
          }
          link.addEventListener("click", function (event) {
            event.preventDefault();
            window.location.hash = HASH;
            sync();
          });
          row.parentNode.insertBefore(item, row.nextSibling);
          follow();
          sync();
        }

        var ASK = "inbox-core:token-request";
        var GIVE = "inbox-core:token";
        var REFUSE = "inbox-core:token-unavailable";

        function consoleOrigin() {
          var where = address();
          if (!where) return null;
          try { return new URL(where).origin; } catch (_) { return null; }
        }

        // Chatwoot's own sign-in state: the cookie its dashboard keeps for the headers every API call carries.
        function sessionHeaders() {
          var found = /(?:^|;\s*)cw_d_session_info=([^;]*)/.exec(document.cookie);
          if (!found) return null;
          var info = JSON.parse(decodeURIComponent(found[1]));
          var names = ["access-token", "token-type", "client", "expiry", "uid"];
          var headers = { Accept: "application/json" };
          for (var i = 0; i < names.length; i++) {
            if (typeof info[names[i]] !== "string" || !info[names[i]]) return null;
            headers[names[i]] = info[names[i]];
          }
          return headers;
        }

        // The signed-in agent's own access token, from Chatwoot's profile; null for anything else.
        function ownToken() {
          return Promise.resolve().then(function () {
            var headers = sessionHeaders();
            if (!headers) return null;
            return window.fetch("/api/v1/profile", { headers: headers, credentials: "same-origin", cache: "no-store" });
          }).then(function (response) {
            return response && response.ok ? response.json() : null;
          }).then(function (profile) {
            var token = profile && profile.access_token;
            return typeof token === "string" && token.length >= 8 && token.length <= 256 ? token : null;
          }).catch(function () { return null; });
        }

        function inFrame(source) {
          var frames = document.querySelectorAll("iframe");
          for (var i = 0; i < frames.length; i++) if (frames[i].contentWindow === source) return true;
          return false;
        }

        // Only a frame of this dashboard page whose origin is exactly the open account's console
        // address is answered, and the answer goes to that origin: a request from anywhere else
        // gets nothing, not even a refusal.
        window.addEventListener("message", function (event) {
          try {
            var origin = consoleOrigin();
            var data = event.data;
            if (!origin || event.origin !== origin || !event.source || !inFrame(event.source)) return;
            if (!data || typeof data !== "object" || data.type !== ASK) return;
            var source = event.source;
            ownToken().then(function (token) {
              try {
                source.postMessage(token ? { type: GIVE, token: token } : { type: REFUSE }, origin);
              } catch (_) { /* the frame went away */ }
            });
          } catch (_) { /* leave Chatwoot as it is */ }
        });

        document.addEventListener("click", function (event) {
          var link = event.target && event.target.closest ? event.target.closest("aside a") : null;
          if (link && !link.closest("#" + ITEM)) close();
        }, true);
        window.addEventListener("hashchange", sync);
        window.addEventListener("popstate", sync);

        var timer = null;
        new MutationObserver(function () {
          if (timer) return;
          timer = window.setTimeout(function () {
            timer = null;
            try {
              addLink();
              follow();
              if (window.location.hash !== HASH) close();
            } catch (_) { /* leave Chatwoot as it is */ }
          }, 100);
        }).observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ["style"] });
        addLink();
      } catch (_) {
        // Whatever went wrong, Chatwoot's page is left as it was.
      }
    })();
  JS

  # The console address of each account, as the stored script holds them.
  def self.stored(value)
    match = ENTRIES.match(value.to_s)
    match ? JSON.parse(match[1]) : {}
  rescue JSON::ParserError
    {}
  end

  def self.script(entries)
    return '' if entries.empty?

    # "<" never appears raw inside the script element's text.
    json = JSON.generate(entries.sort.to_h).gsub('<', '\u003c')
    "<script>\n#{SCRIPT.sub(ENTRIES) { "/*inbox-core-entries*/#{json}/*end-inbox-core-entries*/" }}</script>"
  end

  # address nil or empty takes the account's entry out.
  def self.set(account_id, address)
    raise "the console address must be an http(s) address: #{address}" unless address.to_s.empty? || address.match?(ADDRESS)

    config = InstallationConfig.find_or_initialize_by(name: NAME)
    entries = stored(config.value)
    if address.to_s.empty?
      entries.delete(account_id.to_s)
    else
      entries[account_id.to_s] = address
    end
    install_settings(NAME => script(entries))
  end
end
