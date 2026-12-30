// What Home says about the client: the six setup steps and what needs an administrator.
// A pure function of what the console's own views already return, so it can be tested without a
// browser. A view that could not be read arrives as null: its step stays open with a fact saying
// so, and nothing is listed as needing the administrator on the strength of a read that failed.
"use strict";

(() => {
  const SOON_DAYS = 30;
  const DAY_MS = 86400000;

  const plural = (count, one, many) => `${count} ${count === 1 ? one : many}`;
  const text = (value) => (typeof value === "string" ? value.trim() : "");
  const list = (value) => (Array.isArray(value) ? value : []);

  // The last run's scored tests and how many of them failed; null when nothing was scored.
  function scored(tests) {
    const run = tests && tests.last_run;
    const check = run && run.check;
    if (!check) return null;
    const cases = list(check.cases);
    const checks = list(check.answer_checks).filter((c) => c.status !== "skipped");
    const total = cases.length + checks.length;
    if (!total) return null;
    const failed = cases.filter((c) => !c.ok).length + checks.filter((c) => c.status === "failed").length;
    return { total, failed };
  }

  function stepFacts(input) {
    const { settings, identity, voice, knowledge, tests, overview, cases } = input;
    const unread = "Could not be read just now";
    const steps = [];

    // The organisation is named in every client's file, so only the assistant's own name says
    // whether anyone has told it who it is.
    const named = identity ? text(identity.name) : "";
    steps.push({
      key: "identity",
      title: "Say who you are",
      page: "assistant",
      done: Boolean(named),
      fact: !identity ? unread : named ? `Your assistant is ${named}` : "Your assistant has no name yet",
    });

    const sources = knowledge ? list(knowledge.sources) : null;
    steps.push({
      key: "knowledge",
      title: "Add what it should know",
      page: "knowledge",
      done: Boolean(sources && sources.length),
      fact: !sources ? unread : sources.length ? plural(sources.length, "source", "sources") : "No sources yet",
    });

    steps.push({
      key: "voice",
      title: "Choose how it speaks",
      page: "assistant",
      done: Boolean(voice && voice.enabled),
      fact: !voice ? unread : voice.enabled ? "A tone is set" : "Plain default voice",
    });

    const topics = settings && settings.triage ? list(settings.triage.categories) : null;
    const answered = topics ? topics.filter((t) => t.auto_answer).length : 0;
    steps.push({
      key: "who",
      title: "Decide who answers what",
      page: "who",
      done: answered > 0,
      fact: !topics ? unread : answered ? `The assistant answers ${answered} of ${plural(topics.length, "topic", "topics")}` : "No topic is answered by the assistant",
    });

    const result = scored(tests);
    const kept = list(cases).length;
    steps.push({
      key: "try",
      title: "Try it on real questions",
      page: "test",
      done: Boolean(result),
      fact: !tests ? unread : result
        ? `${plural(result.total, "test", "tests")}, ${result.failed ? `${result.failed} failed` : "all as expected"}`
        : kept ? `${plural(kept, "test", "tests")} kept, not run yet` : "No tests yet",
    });

    const inboxes = overview ? list(overview.inboxes) : null;
    const live = inboxes ? inboxes.filter((i) => i.mode === "auto") : [];
    const drafting = inboxes ? inboxes.filter((i) => i.mode === "draft") : [];
    steps.push({
      key: "live",
      title: "Go live in one channel",
      page: "channels",
      done: live.length > 0,
      fact: !inboxes ? unread
        : live.length ? `Answering in ${live[0].name}${live.length > 1 ? ` and ${plural(live.length - 1, "other", "others")}` : ""}`
        : drafting.length ? "Drafting only, nothing is answered yet" : "Every inbox is off",
    });
    return steps;
  }

  // Dates arrive as ISO dates or times; a bad one is never a reason to bother anyone.
  function daysLeft(iso, now) {
    const at = Date.parse(iso);
    return Number.isNaN(at) ? null : Math.floor((at - now) / DAY_MS);
  }

  function needs(input) {
    const { knowledge, tests, suggestions, models, now } = input;
    const out = [];
    const waiting = suggestions ? list(suggestions.suggestions).length : 0;
    if (waiting) out.push({ key: "suggestions", page: "knowledge", text: `${plural(waiting, "suggested answer", "suggested answers")} waiting for you` });

    // A source's result is a sync result, so it is listed only where sync results reach the service.
    for (const source of knowledge && knowledge.status_kept ? list(knowledge.sources) : []) {
      const label = text(source.provides) || "A source";
      if (source.result === "failed") out.push({ key: `source-${source.id}`, page: "knowledge", text: `${label} could not be read` });
      else if (source.result === "gate_refused") out.push({ key: `source-${source.id}`, page: "knowledge", text: `${label} was stopped by the secret check` });
    }

    const run = scored(tests);
    if (run && run.failed) out.push({ key: "tests", page: "test", text: `${plural(run.failed, "test", "tests")} failed in the last run` });

    for (const source of knowledge ? list(knowledge.sources) : []) {
      if (source.token_state === "expired") out.push({ key: `token-${source.id}`, page: "knowledge", text: `The access token for ${text(source.provides) || "a source"} expired ${source.token_expires}` });
      else if (source.token_state === "soon") out.push({ key: `token-${source.id}`, page: "knowledge", text: `The access token for ${text(source.provides) || "a source"} expires ${source.token_expires}` });
    }
    for (const route of models ? list(models.routes) : []) {
      if (!route.expires) continue;
      const left = daysLeft(route.expires, now);
      if (left === null || left > SOON_DAYS) continue;
      out.push({ key: `key-${route.route}`, page: "models", text: left < 0 ? `The allowance for the ${route.route} model ended ${route.expires}` : `The allowance for the ${route.route} model ends ${route.expires}` });
    }
    return out;
  }

  // The six pages as status cards, for the layout that opens each page from Home. The Models page
  // has no setup step, so its card speaks for itself.
  function cards(steps, models) {
    const fact = (key) => steps.find((s) => s.key === key).fact;
    const routes = models ? list(models.routes) : null;
    return [
      { page: "knowledge", title: "Knowledge", fact: fact("knowledge") },
      { page: "assistant", title: "Assistant", fact: fact("voice") },
      { page: "who", title: "Who answers", fact: fact("who") },
      { page: "channels", title: "Channels", fact: fact("live") },
      { page: "test", title: "Test", fact: fact("try") },
      { page: "models", title: "Models", fact: !routes ? "Could not be read just now" : routes.length ? `${plural(routes.length, "model", "models")} in order` : "No models listed" },
    ];
  }

  function compute(input) {
    const steps = stepFacts(input);
    return { steps, done: steps.filter((s) => s.done).length, needs: needs(input), cards: cards(steps, input.models) };
  }

  const api = { compute };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else window.InboxHomeState = api;
})();
