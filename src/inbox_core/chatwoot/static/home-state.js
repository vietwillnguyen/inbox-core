// What Home says about the client: the six setup steps and what needs an administrator. It also
// holds how a source is named (sourceTitle), which the Knowledge page uses so both read alike.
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

  // The newest run was of a draft, or of a version that is no longer the running one: its digest is
  // not the running version's, which the tests view returns beside it.
  function ranDraft(tests) {
    const run = tests && tests.last_run;
    return Boolean(run && tests.digest && run.digest !== tests.digest);
  }

  const KIND_NAMES = { website: "Website", google_drive: "Google Drive folder", markdown: "Your organisation's answers file", instagram: "Instagram account" };

  // How a source is named wherever it is shown: its kind and address, never its id or description.
  function sourceTitle(source, humanize = (type) => type) {
    const address = source.url || source.folder || source.path || source.account_id || "";
    return `${KIND_NAMES[source.type] || humanize(source.type)}${address ? ` · ${address}` : ""}`;
  }

  const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  // The Knowledge view's own form of a date: 8 Jan 2027.
  function niceDate(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || "");
    return m ? `${Number(m[3])} ${MONTHS[Number(m[2]) - 1]} ${m[1]}` : iso;
  }

  function stepFacts(input) {
    const { settings, identity, voice, knowledge, tests, overview, cases, chatwoot } = input;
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

    // A sign-off alone is not a tone: it sits under Greeting and sign-off, not under Tone.
    const toned = Boolean(voice && list(voice.styles).some((st) => ["tone", "formality", "warmth", "emoji"].some((k) => text(st[k]))));
    steps.push({
      key: "voice",
      title: "Choose how it speaks",
      page: "assistant",
      done: toned,
      fact: !voice ? unread : toned ? "A tone is set" : "Plain default voice",
    });

    const topics = settings && settings.triage ? list(settings.triage.categories) : null;
    const answered = topics ? topics.filter((t) => t.auto_answer).length : 0;
    // A topic goes to a person unless the assistant answers it or Nobody does (escalates_to skip).
    const toPerson = topics ? topics.filter((t) => !t.auto_answer && t.escalates_to !== "skip").length : 0;
    steps.push({
      key: "who",
      title: "Say what needs a person",
      page: "who",
      done: answered > 0,
      fact: !topics ? unread : answered ? `${toPerson} of ${plural(topics.length, "topic", "topics")} go to a person` : "Every topic goes to a person",
    });

    const result = scored(tests);
    const kept = list(cases).length;
    const draftRun = ranDraft(tests);
    steps.push({
      key: "try",
      title: "Try it on real questions",
      page: "test",
      done: Boolean(result),
      fact: !tests ? unread : result
        ? `${plural(result.total, "test", "tests")}, ${result.failed ? `${result.failed} failed` : "all as expected"}${draftRun ? " (not a run of the version running now)" : ""}`
        : kept ? `${plural(kept, "test", "tests")} kept, not run yet` : "No tests yet",
    });

    const inboxes = overview ? list(overview.inboxes) : null;
    // The saved mode stays Draft or Auto when the Assistant switch on Channels detaches the bot, so
    // an inbox whose bot Chatwoot reports as detached answers nobody. Where no step broker lists
    // inboxes (the demo bundle, a single-client host, or a read that failed), the mode alone is all there is to go on.
    const detached = new Set(
      list(chatwoot && chatwoot.available ? chatwoot.inboxes : []).filter((row) => row.on === false).map((row) => String(row.id)),
    );
    const answering = inboxes ? inboxes.filter((i) => !detached.has(String(i.inbox_id))) : [];
    const live = answering.filter((i) => i.mode === "auto");
    const drafting = answering.filter((i) => i.mode === "draft");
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
    const { settings, knowledge, tests, suggestions, models, now } = input;
    const configured = settings && settings.knowledge ? list(settings.knowledge.sources) : [];
    const nameOf = (source) => {
      const own = configured.find((c) => c.id === source.id);
      return own ? sourceTitle(own) : "A source";
    };
    const out = [];
    const waiting = suggestions ? list(suggestions.suggestions).length : 0;
    if (waiting) out.push({ key: "suggestions", page: "knowledge", text: `${plural(waiting, "suggested answer", "suggested answers")} waiting for you` });

    // A source's result is a sync result, so it is listed only where sync results reach the service.
    for (const source of knowledge && knowledge.status_kept ? list(knowledge.sources) : []) {
      const label = nameOf(source);
      if (source.result === "failed") out.push({ key: `source-${source.id}`, page: "knowledge", text: `${label} could not be read` });
      else if (source.result === "gate_refused") out.push({ key: `source-${source.id}`, page: "knowledge", text: `${label} was stopped by the secret check` });
    }

    const run = scored(tests);
    if (run && run.failed) out.push({ key: "tests", page: "test", text: `${plural(run.failed, "test", "tests")} failed in the last run${ranDraft(tests) ? ", not of the version running now" : ""}` });

    for (const source of knowledge ? list(knowledge.sources) : []) {
      if (source.token_state === "expired") out.push({ key: `token-${source.id}`, page: "knowledge", text: `The access token for ${nameOf(source)} expired ${niceDate(source.token_expires)}` });
      else if (source.token_state === "soon") out.push({ key: `token-${source.id}`, page: "knowledge", text: `The access token for ${nameOf(source)} expires ${niceDate(source.token_expires)}` });
    }
    for (const route of models ? list(models.routes) : []) {
      if (!route.expires) continue;
      const left = daysLeft(route.expires, now);
      if (left === null || left > SOON_DAYS) continue;
      out.push({ key: `key-${route.route}`, page: "models", text: left < 0 ? `The allowance for the ${route.route} model ended ${niceDate(route.expires)}` : `The allowance for the ${route.route} model ends ${niceDate(route.expires)}` });
    }
    return out;
  }

  function compute(input) {
    const steps = stepFacts(input);
    return { steps, done: steps.filter((s) => s.done).length, needs: needs(input) };
  }

  const api = { compute, sourceTitle, KIND_NAMES };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else window.InboxHomeState = api;
})();
