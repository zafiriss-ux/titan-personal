// Pure logic of the coach cards (static/cards.js). cards.js imports ui.js; its
// token bootstrap catches the missing `location` itself. `renderCard` needs NO
// DOM (a pure string function) and is therefore tested too — the escaping
// invariant from the module header would otherwise rest on reading alone.
import test from "node:test";
import assert from "node:assert/strict";
import {
  truncate, modelShort, metaParts, avgDurationSec, fmtExpectation, groupCards,
  classify409, todayCard, splitBullets, textPlain, jobsForStrip, isActive, renderCard,
} from "../src/runspector/web/static/cards.js";

test("truncate", () => {
  assert.equal(truncate("short", 10), "short");
  const k = truncate("This is a long sentence with many words in it", 20);
  assert.ok(k.endsWith("…") && k.length <= 20, k);
  assert.ok(!/\s…$/.test(k), "no space before the ellipsis");
  assert.equal(truncate(null, 5), "", "null becomes empty, not 'null'");
});

test("modelShort", () => {
  assert.equal(modelShort("claude-opus-5"), "opus-5");
  assert.equal(modelShort("claude-sonnet-5-20260901"), "sonnet-5", "date suffix is dropped");
  assert.equal(modelShort(""), "");
  assert.equal(modelShort(undefined), "");
});

test("metaParts", () => {
  const fmt = { day: d => "D:" + d, ago: a => "A:" + a, num: (n, dig) => n.toFixed(dig) };
  let m = metaParts({ data_through: "2026-09-06", generated_at: "2026-09-06T07:45:01+02:00",
                      model: "claude-opus-5", cost_usd: 1.7 }, fmt);
  assert.equal(m[0], "data up to D:2026-09-06", "meta starts with the data status, not with '3 h ago'");
  assert.equal(m[1], "generated A:2026-09-06T07:45:01+02:00");
  // No price on the card: `cost_usd` is in the input above and must NOT appear;
  // nor the model's name - a word without a meaning to the reader (it is in
  // "How this card was made").
  assert.deepEqual(m.slice(2), []);
  m = metaParts({ day: "2026-08-13", written: "2026-08-13T08:16:23" }, fmt);
  assert.equal(m.join("|"), "D:2026-08-13|generated A:2026-08-13T08:16:23",
               "card without stamps: day/written as fallback, no model");
  assert.equal(metaParts({ cost_usd: null, model: "" }, fmt).length, 0, "nothing invented for an empty card");
});

test("avgDurationSec / fmtExpectation", () => {
  const J = (status, started, finished) => ({ id: "j", status, started, finished });
  const jobs = [
    J("done", "2026-09-06T07:45:00+02:00", "2026-09-06T07:47:00+02:00"),   // 120 s
    J("done", "2026-09-06T08:00:00+02:00", "2026-09-06T08:04:00+02:00"),   // 240 s
    J("failed", "2026-09-06T09:00:00+02:00", "2026-09-06T09:30:00+02:00"), // does not count
    J("running", "2026-09-06T10:00:00+02:00", null),
    J("done", null, "2026-09-06T11:00:00+02:00"),                          // no `started`
  ];
  assert.equal(avgDurationSec(jobs), 180, "average only over finished runs with both stamps");
  assert.equal(avgDurationSec([]), null);
  assert.equal(avgDurationSec(null), null);
  assert.equal(fmtExpectation(180), "~3 min");
  assert.equal(fmtExpectation(44), "~40 s", "seconds rounded to tens");
  assert.equal(fmtExpectation(3), "~10 s", "never below 10 s");
  assert.equal(fmtExpectation(null), "");
});

test("groupCards", () => {
  const C = (id, extra = {}) => ({ id, job_id: id, kind: "train-today", ...extra });
  const cards = [C("j-3", { parent: "j-1" }), C("j-2", { parent: "j-1" }), C("j-1"),
                 C("j-0", { parent: "j-gone" })];          // orphan: parent not in the list
  let g = groupCards(cards);
  assert.equal(g.main.map(c => c.id).join(), "j-1,j-0", "main list: parent + orphan, source order");
  assert.equal(g.children.get("j-1").map(c => c.id).join(), "j-2,j-3", "children oldest first");
  assert.ok(!g.children.has("j-gone"), "unknown parents create no entry");
  g = groupCards([C("j-5", { parent: "j-5" })]);
  assert.equal(g.main.length, 1, "a self reference lands in the main list");
  assert.equal(groupCards([]).main.length, 0);
  assert.equal(groupCards(null).main.length, 0);
});

test("classify409 switches on the code, never on the message", () => {
  let k = classify409({ code: "already_running", ref: "j-20260906-074501-a44a", message: "whatever" });
  assert.deepEqual(k, { type: "running", ref: "j-20260906-074501-a44a" });
  k = classify409({ code: "card_current", ref: "c-1" });
  assert.deepEqual(k, { type: "current", ref: "c-1" });
  assert.equal(classify409({ code: "queue_full" }).type, "queue_full");
  // The thrown error carries the raw body in `data` as well.
  assert.equal(classify409({ data: { code: "card_current", ref: "c-2" } }).ref, "c-2");
  assert.equal(classify409({ message: "already running (j-1)" }).type, "other",
               "message text alone decides nothing");
  assert.deepEqual(classify409(undefined), { type: "other", ref: null });
});

test("todayCard", () => {
  const H = (id, day, gen, extra = {}) => ({ id, job_id: id, kind: "train-today", day,
                                             generated_at: gen, ...extra });
  const cards = [
    H("j-b", "2026-09-06", "2026-09-06T07:45:01+02:00"),
    H("j-c", "2026-09-06", "2026-09-06T09:00:00+02:00", { parent: "j-b" }),   // an answer does not count
    H("j-a", "2026-09-05", "2026-09-05T07:45:01+02:00"),
    { id: "j-x", job_id: "j-x", kind: "week-review", day: "2026-09-06" },
  ];
  let h = todayCard(cards, "2026-09-06");
  assert.ok(h && h.card.id === "j-b" && h.current === true);
  h = todayCard(cards, "2026-09-07");
  assert.ok(h && h.card.id === "j-b" && h.current === false, "next day: same card, but not current");
  assert.equal(todayCard([cards[3]], "2026-09-06"), null, "other kind → null");
  assert.equal(todayCard([], "2026-09-06"), null);
  h = todayCard([H("j-old", "2026-09-06", "2026-09-06T06:00:00+02:00"),
                 H("j-new", "2026-09-06", "2026-09-06T12:00:00+02:00")], "2026-09-06");
  assert.equal(h.card.id, "j-new", "same day: the later generated_at wins");
});

test("splitBullets", () => {
  const bl = ["a", "b", "c", "d", "e", "f", "g", 7, ""];
  let t = splitBullets(bl);
  assert.equal(t.visible.length, 2);
  assert.equal(t.rest.join(""), "cdefg", "non-strings and empties are dropped");
  t = splitBullets(bl, 5);
  assert.equal(t.rest.join(""), "fg");
  assert.equal(splitBullets(["a", "b"]).rest.length, 0);
  assert.equal(splitBullets(null).visible.length, 0);
});

test("textPlain", () => {
  assert.equal(textPlain("# Briefing\r\n\r\n**Sessions:** 3 today\n\n\n\n- point"),
               "Briefing\n\nSessions: 3 today\n\n- point");
  assert.equal(textPlain("<b>x</b>"), "<b>x</b>", "textPlain does NOT escape — esc() does that on render");
  assert.equal(textPlain(null), "");
  assert.equal(textPlain("*Briefing* · Wednesday"), "Briefing · Wednesday", "single-asterisk bold goes");
  assert.equal(textPlain("_34 items in total_"), "34 items in total", "underscore italics go");
  assert.equal(textPlain(["```", "Unclear: X  -182.75", "```"].join("\n")), "Unclear: X  -182.75");
  // The more important group: what must NOT be touched.
  assert.equal(textPlain("3 * 4 = 12"), "3 * 4 = 12", "a single asterisk stays (multiplication)");
  assert.equal(textPlain("snake_case_name stays"), "snake_case_name stays");
});

test("jobsForStrip / isActive", () => {
  const now = new Date("2026-09-06T12:00:00+02:00").getTime();
  const jl = [
    { id: "r", status: "running", started: "2026-09-06T11:58:00+02:00" },
    { id: "q", status: "queued", created: "2026-09-06T11:59:00+02:00" },
    { id: "f-new", status: "failed", finished: "2026-09-06T03:10:00+02:00" },   // 9 h old
    { id: "f-old", status: "failed", finished: "2026-09-04T03:10:00+02:00" },   // >24 h
    { id: "c", status: "cancelled", finished: "2026-09-05T13:00:00+02:00" },    // 23 h old
    { id: "d-new", status: "done", finished: "2026-09-06T08:00:00+02:00" },
    { id: "d-old", status: "done", finished: "2026-09-01T08:00:00+02:00" },
    { status: "running" },                                                       // no id
  ];
  assert.equal(jobsForStrip(jl, { now }).map(j => j.id).join(), "r,q,f-new,c");
  assert.equal(jobsForStrip(jl, { now, finished: true }).map(j => j.id).join(), "r,q,f-new,c,d-new");
  assert.equal(jobsForStrip(jl, { now, max: 2 }).length, 2);
  assert.ok(isActive({ status: "queued" }) && !isActive({ status: "done" }) && !isActive(null));
});

test("renderCard escapes everything that comes from a model, a user or Garmin", () => {
  const EVIL = "<img src=x onerror=alert(1)>";
  const card = {
    id: "c-1", job_id: "j-1", kind: "train-today", day: "2026-09-07",
    generated_at: "2026-09-07T07:46:00+02:00", model: "claude-opus-5",
    headline: EVIL, verdict: EVIL, bullets: [EVIL, "second " + EVIL],
    delta: EVIL, ref: EVIL,
    feedback: { value: "good", text: EVIL, ts: "2026-09-07T08:00:00+02:00" },
  };
  const openHtml = renderCard(card, { open: true });
  assert.ok(typeof openHtml === "string" && openHtml.length > 0, "renderCard works without a DOM");
  assert.ok(!openHtml.includes("<img src=x"));
  // NOT a check for "onerror=alert": after escaping that legitimately stands in
  // the card as PLAIN TEXT. The invariant is that no `<` of the payload
  // arrives as markup.
  const known = /<(?:\/?)(?:article|button|span|h3|div|p|details|summary|input)[^>]*>/gi;
  assert.ok(!/<img|<script|<\/?[a-z]+ [a-z-]*=/i.test(openHtml.replace(known, "")), "no foreign markup");
  assert.ok(openHtml.includes("&lt;img"), "the text is there, only escaped");
  assert.ok(openHtml.includes('aria-pressed="true"'), "feedback value 'good' marks its button");

  const closedHtml = renderCard(card, { open: false });
  assert.ok(!closedHtml.includes("<img src=x") && closedHtml.includes("&lt;img"));
  const withChild = renderCard({ ...card, feedback: null },
                               { open: true, children: [{ ...card, id: "c-2", parent: "c-1" }] });
  assert.ok(!withChild.includes("<img src=x"), "child cards escape as well");
  const withRef = renderCard(card, { open: false, refText: () => EVIL });
  assert.ok(!withRef.includes("<img src=x"), "a refText result is escaped");
});

test("renderProposal: the preview is escaped, the button is the only write, and it says why it is off", async () => {
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const p = { id: "p-20260922-101010-abcd", day: "2026-09-24", status: "open",
              preview: "VO2max 4x4 min <img src=x onerror=alert(1)>\n  warmup  2.6 km  no target",
              warnings: [] };
  const html = renderProposal(p, {});
  assert.ok(html.includes("&lt;img"), "the preview is escaped, not rendered");
  assert.ok(html.includes('data-apply="p-20260922-101010-abcd"'), "the apply button carries the id");
  assert.ok(!html.includes("disabled"), "with a session the button is live");

  const off = renderProposal(p, { canApply: false, applyHint: "demo data - no Garmin account" });
  assert.ok(off.includes("disabled") && off.includes("demo data"), "off, and it says why");

  const done = renderProposal({ ...p, status: "applied", workouts: [900001] }, {});
  assert.ok(!done.includes("data-apply") && done.includes("On Garmin"), "applied: no button, a pill");
  assert.ok(done.includes("workout 900001"));
  assert.equal(renderProposal(null, {}), "");

  const week = renderProposal({ ...p, days: 4 }, {});
  assert.ok(week.includes("Proposed week") && week.includes("4 sessions"), "a package says so");
  assert.ok(week.includes("The whole week goes"), "the arm label names the scale of the write");
  const weekDone = renderProposal({ ...p, days: 4, status: "applied", workouts: [1, 2, 3, 4] }, {});
  assert.ok(weekDone.includes("4 workouts"));
  // Applied is not the end of the story: taking it back off is the other half,
  // and a write that cannot be undone is a write nobody makes the first time.
  assert.ok(done.includes('data-undo="p-20260922-101010-abcd"'), "applied offers the way back");
  // R1-01A P2-04: a capable adapter (can_undo not false) offers the
  // cancellation under the name the hardening gave it.
  assert.ok(done.includes("Cancel on Garmin"));
  const offNoSession = renderProposal({ ...p, status: "applied", workouts: [900001] },
                                      { canApply: false });
  assert.ok(/data-undo[^>]*disabled/s.test(offNoSession), "and it is off without a login too");

  // "applied" is not "finished": three of four uploaded means one is still
  // waiting, and the pill used to take away the only button that could add it.
  const half = renderProposal(
    { ...p, days: 4, status: "applied", workouts: [1, 2, 3], pending: 1 }, {});
  assert.ok(half.includes("data-apply"), "a half-applied package keeps its button");
  assert.ok(half.includes("Put the remaining 1 on watch"));
  assert.ok(half.includes("3 of 4 on Garmin"), "and says how far it got");
});

test("renderProposal: a half-applied week can still come back off", async () => {
  // A package with two of four sessions on Garmin showed only "put the
  // remaining 2 on watch": the two that were already there had no way back
  // from the app, only from Claude Code.
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const p = { id: "p-20260921-090000-ab12", status: "applied", days: 4, pending: 2,
              day: "2026-09-21", preview: "…", workouts: [900001, 900002] };
  const html = renderProposal(p, {});
  assert.match(html, /data-apply="p-20260921-090000-ab12"/, "the rest can still be added");
  assert.match(html, /data-undo="p-20260921-090000-ab12"/, "and what is on can come off");
});

test("renderProposal: the button that writes says what changes and that it can be undone", async () => {
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const open = renderProposal({ id: "p-20260921-090000-ab12", status: "open", days: 1,
                                day: "2026-09-21", preview: "…" }, {});
  assert.match(open, /nothing else on your calendar changes/);
  // R1-01A P2-04: with a capable adapter the note promises the removal.
  assert.match(open, /"Cancel on Garmin" removes it again/);
  const done = renderProposal({ id: "p-20260921-090000-ab12", status: "applied", days: 1,
                                pending: 0, workouts: [900001], preview: "…" }, {});
  assert.doesNotMatch(done, /proposal-net/, "nothing left to write, nothing to reassure about");
  assert.match(done, /data-undo="p-20260921-090000-ab12"/, "applied offers the cancellation");
});

test("renderProposal: an incomplete undo says which day may still hold a session (review J)", async () => {
  // R1-01A review J: `uncertain_days` is its own line, before the warnings,
  // so five apply warnings can never push it off the card.
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const flat = s => s.split(/\s+/).join(" ");
  const p = { id: "p-20260921-090000-ab12", status: "applied", days: 4, pending: 3,
              day: "2026-09-21", preview: "…", workouts: [900002],
              uncertain_days: ["2026-09-22"],
              warnings: ["w1", "w2", "w3", "w4", "w5"] };
  const html = flat(renderProposal(p, {}));
  assert.match(html, /Not complete: 2026-09-22 may still hold a session - check Garmin Connect/);
  assert.ok(html.indexOf("Not complete") < html.indexOf("w1"), "said before the warnings");
  assert.match(html, /Put the remaining 3 on watch/, "only the confirmed-free days are offered");
  const esc = flat(renderProposal({ ...p, uncertain_days: ["<b>x</b>"] }, {}));
  assert.ok(esc.includes("&lt;b&gt;x") && !esc.includes("<b>x"), "escaped");
  const none = flat(renderProposal({ ...p, uncertain_days: [] }, {}));
  assert.doesNotMatch(none, /Not complete/);
  const old = flat(renderProposal({ ...p, uncertain_days: undefined }, {}));
  assert.doesNotMatch(old, /Not complete/, "a view without the field renders as before");
});

test("renderProposal: an adapter that cannot cancel safely promises no undo (P2-04)", async () => {
  // R1-01A P2-04: can_undo === false (the real pinned adapter) - before the
  // approval and after the apply there is no undo button and no promise of
  // one; the athlete is told to remove it in Garmin Connect.
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const base = { id: "p-20260921-090000-ab12", days: 1, day: "2026-09-21", preview: "…",
                 can_undo: false };
  const flat = s => s.split(/\s+/).join(" ");
  const open = flat(renderProposal({ ...base, status: "open" }, {}));
  assert.doesNotMatch(open, /data-undo/);
  assert.doesNotMatch(open, /Cancel on Garmin/);
  assert.doesNotMatch(open, /removes it again/);
  assert.match(open, /you can remove it in Garmin Connect/);
  const done = flat(renderProposal({ ...base, status: "applied", pending: 0,
                                     workouts: [900001] }, {}));
  assert.doesNotMatch(done, /data-undo/);
  assert.doesNotMatch(done, /Cancel on Garmin/);
  assert.match(done, /use Garmin Connect/);
  const half = flat(renderProposal({ ...base, days: 2, status: "applied", pending: 1,
                                     workouts: [900001] }, {}));
  assert.doesNotMatch(half, /data-undo/);
  assert.doesNotMatch(half, /Cancel on Garmin/);
  assert.match(half, /use Garmin Connect/);
  const undone = flat(renderProposal({ ...base, status: "undone", undone_at: "2026-09-21T10:00:00" }, {}));
  assert.doesNotMatch(undone, /data-undo|data-apply|Cancel on Garmin/);
});

test("todayCard: a card made before the athlete checked in is out of date", () => {
  const card = { kind: "train-today", day: "2026-06-10", snapshot_generated_at: "2026-06-10T05:00:00+00:00" };
  assert.equal(todayCard([card], "2026-06-10").outdated, false);
  assert.equal(todayCard([card], "2026-06-10", "train-today", "2026-06-10T06:00:00+00:00").outdated, true);
  assert.equal(todayCard([card], "2026-06-10", "train-today", "2026-06-10T04:00:00+00:00").outdated, false);
  assert.equal(todayCard([card], "2026-06-11", "train-today", "2026-06-10T06:00:00+00:00").outdated, false);
});

/* ── where a point comes from, and how a card was made ───────────────────── */

test("bulletItems: each point keeps its own source, also past an empty one", async () => {
  const { bulletItems } = await import("../src/runspector/web/static/cards.js");
  const items = bulletItems({ bullets: ["a", "", "c"],
                              sources: [{ kind: "measured" }, { kind: "you" }, { kind: "derived" }] });
  assert.deepEqual(items.map(x => [x.text, x.src?.kind]), [["a", "measured"], ["c", "derived"]]);
  assert.deepEqual(bulletItems({ bullets: ["old card"] }), [{ text: "old card", src: null }]);
});

test("sourceBadge: plain words, and the reason when 'your data' is not backed", async () => {
  const { sourceBadge } = await import("../src/runspector/web/static/cards.js");
  assert.equal(sourceBadge(null), null);
  assert.equal(sourceBadge({ kind: "opinion" }), null);
  const ok = sourceBadge({ kind: "measured", from: "today's readiness", called: true, unmatched: [] });
  assert.equal(ok.label, "your data");
  assert.equal(ok.warn, false);
  assert.match(ok.tip, /today's readiness/);
  assert.equal(sourceBadge({ kind: "you" }).label, "you said");
  assert.equal(sourceBadge({ kind: "derived" }).label, "coach's reading");
  const bad = sourceBadge({ kind: "measured", ref: "get_trend", called: false, unmatched: ["93.4"] });
  assert.equal(bad.warn, true);
  assert.match(bad.why, /get_trend, which the coach did not look at/);
  assert.match(bad.why, /93\.4 is not in the data the coach read - probably worked out by the coach/);
  // a derived point may hold a number of its own making - no warning
  assert.equal(sourceBadge({ kind: "derived", unmatched: ["13.7"] }).warn, false);
});

test("evidenceSummary: what the coach looked at, and how many numbers it backs", async () => {
  const { evidenceSummary } = await import("../src/runspector/web/static/cards.js");
  assert.equal(evidenceSummary(null), "");
  assert.equal(evidenceSummary({ recorded: false }), "not recorded for this card");
  assert.equal(evidenceSummary({ recorded: true, reads: 1, numbers: 0, unmatched: [] }), "looked at 1 thing");
  assert.equal(evidenceSummary({ recorded: true, reads: 6, numbers: 16, unmatched: [{}, {}] }),
               "looked at 6 things · 14 of 16 numbers found in your data");
  assert.equal(evidenceSummary({ recorded: true, reads: 6, numbers: 9, unmatched: [] }),
               "looked at 6 things · all 9 numbers found in your data");
});

test("renderEvidence: every value from the record is escaped, and it says what it is", async () => {
  const { renderEvidence } = await import("../src/runspector/web/static/cards.js");
  const evil = "<img src=x onerror=alert(1)>";
  const html = renderEvidence({
    recorded: true, complete: true, model: "claude-opus-5",
    calls: [{ tool: evil, label: evil, args: evil, result: evil, changed: false, error: false },
            { tool: "apply_workout", label: "a session put on your watch", changed: true, result: "" }],
    inputs: { about_you: evil, task: evil, rules_sha256: "abcdef01feedbeef", app_version: "0.8.0" },
    check: { numbers: 3, in_data: 2, unmatched: [{ where: "headline", value: evil }] },
  });
  assert.doesNotMatch(html, /<img/, "no tag from the record reaches the page");
  assert.match(html, /&lt;img/);
  assert.match(html, /only through this app's own tools/);
  // The count is in the summary line beside "How this card was made"; inside,
  // only what was not found.
  assert.doesNotMatch(html, /2 of 3 numbers on this card/);
  assert.match(html, /Not found in your data: <b>&lt;img/);
  assert.match(html, /\(the headline\)/);
  assert.match(html, /A session put on your watch|a session put on your watch/);
  assert.match(html, /opus-5 · rules abcdef01 · app 0\.8\.0/);
  assert.match(renderEvidence({ recorded: false, old: true }), /before the app kept a record/);
  assert.match(renderEvidence("loading"), /Loading/);
  assert.match(renderEvidence({ error: "<b>x</b>" }), /&lt;b&gt;/);
  assert.doesNotMatch(renderEvidence({ recorded: true, calls: [], check: { numbers: 2, unmatched: [] } }),
                     /Every number on this card/);
});

test("renderEvidence: a step in words, its tool's name only as a tooltip", async () => {
  const { renderEvidence } = await import("../src/runspector/web/static/cards.js");
  const html = renderEvidence({ recorded: true, calls: [
    { tool: "get_intensity_distribution", label: "your time in heart-rate zones",
      args: '{"period_days": 84}', result: "x" }] });
  assert.match(html, /Read your time in heart-rate zones · last 84 days/);
  assert.doesNotMatch(html, />get_intensity_distribution/);
  assert.match(html, /title="get_intensity_distribution"/);
});

test("renderCard: the data date once, at the top", () => {
  const html = renderCard({ id: "j-7", kind: "train-today", headline: "h", verdict: "v", bullets: ["a"],
    data_through: "2026-09-06", generated_at: "2026-09-06T07:45:01+02:00" }, { open: true });
  assert.equal((html.match(/data up to/g) || []).length, 1);
  assert.match(html, /card-metaline">generated /);
});

test("renderCard: only the exceptions are marked; the check lives in How this card was made", () => {
  const html = renderCard({
    id: "j-1", kind: "train-today", headline: "h", verdict: "v",
    bullets: ["HRV <b>38</b>", "sleep 93.4", "I would keep it easy"],
    sources: [{ kind: "measured", from: "today's readiness", called: true, unmatched: [] },
              { kind: "measured", ref: "get_trend", called: false, unmatched: ["93.4"] },
              { kind: "derived" }],
    evidence: { recorded: true, reads: 1, numbers: 2, in_data: 1, unmatched: [{ where: "point 2", value: "93.4" }] },
  }, { open: true });
  // "your data" on nearly every line said nothing: points without a mark are data.
  assert.match(html, /<p class="card-text">HRV &lt;b&gt;38/);
  assert.doesNotMatch(html, />your data</);
  assert.doesNotMatch(html, /class="src-why"/, "the audit line is not in the reading flow");
  assert.match(html, /How this card was made · looked at 1 thing · 1 of 2 numbers found in your data/);
  assert.match(html, /data-evidence="j-1"/);
  const old = renderCard({ id: "j-2", kind: "train-today", headline: "h", bullets: ["b"] }, { open: true });
  assert.doesNotMatch(old, /class="src |How this card was made/, "an old card looks as it did");
});

test("evidenceSummary: counts every number not found, not only the listed ones", async () => {
  const { evidenceSummary } = await import("../src/runspector/web/static/cards.js");
  const listed = Array.from({ length: 12 }, (_, i) => ({ where: "point 1", value: String(i) }));
  assert.equal(evidenceSummary({ recorded: true, reads: 2, numbers: 30, missing: 18, unmatched: listed }),
               "looked at 2 things · 12 of 30 numbers found in your data");
});

test("renderEvidence: a record that was deleted is not called older than the record", async () => {
  const { renderEvidence } = await import("../src/runspector/web/static/cards.js");
  assert.match(renderEvidence({ recorded: false, gone: true }), /no longer there/);
  assert.doesNotMatch(renderEvidence({ recorded: false, gone: true }), /before the app kept/);
});

test("evidence: an incomplete record checks nothing, and says why a card has none", async () => {
  const { evidenceSummary, renderEvidence } = await import("../src/runspector/web/static/cards.js");
  assert.equal(evidenceSummary({ recorded: true, checked: false, reads: 3, numbers: 9, missing: 0 }),
               "looked at 3 things · record incomplete, numbers not checked");
  const cut = renderEvidence({ recorded: true, calls: [], check: { checked: false, numbers: 9 } });
  assert.match(cut, /too long to\s+keep whole/);
  assert.doesNotMatch(cut, /Every number|Not found there/);
  assert.match(renderEvidence({ recorded: false, old: true }), /before the app kept a record/);
  assert.match(renderEvidence({ recorded: false }), /could not record/);
});

test("evidenceToggle: a failed load is tried again only when the section is opened again", async () => {
  // A re-render inserts the section already open, and the browser fires
  // `toggle` for it: loading on an open toggle with a failed record in the
  // cache looped - fetch, fail, redraw, toggle, fetch - without end.
  const { evidenceToggle } = await import("../src/runspector/web/static/cards.js");
  assert.equal(evidenceToggle(true, undefined), "load", "opened, never tried");
  assert.equal(evidenceToggle(true, "loading"), null);
  assert.equal(evidenceToggle(true, { recorded: true }), null);
  assert.equal(evidenceToggle(true, { error: "server gone" }), null, "the redraw after a failure");
  assert.equal(evidenceToggle(false, { error: "server gone" }), "forget", "closed: the next opening tries again");
  assert.equal(evidenceToggle(false, { recorded: true }), null, "a loaded record is kept");
});

test("evidenceBody: a loaded record is in its section open or closed", async () => {
  // Live use: opened, closed, the page drawn again (the job poll, an Apply),
  // opened again - an empty section until a reload. The record was drawn only
  // into an OPEN section, and the second opening loads nothing: it is cached.
  const { evidenceBody } = await import("../src/runspector/web/static/cards.js");
  const rec = { recorded: true, calls: [{ tool: "get_training_readiness", result: "HRV 52 ms" }],
                check: { checked: true, numbers: 0 } };
  assert.match(evidenceBody(rec), /What came back/);
  assert.match(evidenceBody("loading"), /\S/, "a load on its way says so");
  assert.equal(evidenceBody(undefined), "", "never tried: the opening loads it");
});

test("renderCard: a closed section keeps the record it loaded", async () => {
  // The sequence from live use, as the page draws it: the record was loaded
  // when the section was opened; it is closed, and the poll draws the card
  // again - the section must still hold the record, or opening it again
  // shows nothing (a second opening loads nothing: it is cached).
  const { evidenceCache, renderCard: draw } = await import("../src/runspector/web/static/cards.js");
  evidenceCache.set("j-ev", { recorded: true, calls: [{ tool: "get_trend", result: "HRV 52 ms" }],
                              check: { checked: true, numbers: 0 } });
  const html = draw({ id: "j-ev", kind: "train-today", headline: "h", bullets: ["b"],
                      evidence: { recorded: true, reads: 1, numbers: 0 } }, { open: true });
  assert.match(html, /data-det="j-ev\|evidence"(?! open)/, "the section is drawn closed");
  assert.match(html, /What came back/);
  evidenceCache.delete("j-ev");
});

test("runningFor: a running job's clock, by the second", async () => {
  const { runningFor } = await import("../src/runspector/web/static/cards.js");
  const t0 = Date.parse("2026-11-01T14:00:00Z");
  assert.equal(runningFor("2026-11-01T14:00:00Z", t0 + 24_000), "for 24 s");
  assert.equal(runningFor("2026-11-01T14:00:00Z", t0 + 25_400), "for 25 s");
  assert.equal(runningFor("2026-11-01T14:00:00Z", t0 + 125_000), "for 2 min 05 s");
  assert.equal(runningFor("2026-11-01T14:00:00Z", t0 + 3_725_000), "for 1 h 2 min");
  assert.equal(runningFor("not a time", t0), "");
});

test("jobClock: stops when the strip has not been refreshed for a while", async () => {
  const { jobClock } = await import("../src/runspector/web/static/cards.js");
  const t0 = Date.parse("2026-11-01T14:00:00Z");
  assert.equal(jobClock("2026-11-01T14:00:00Z", " · expect ~50 s", t0 + 5_000, t0 + 30_000),
               "for 30 s · expect ~50 s");
  // the poll stopped (hidden tab): the job may long be done - the clock stands still
  assert.equal(jobClock("2026-11-01T14:00:00Z", "", t0 + 5_000, t0 + 3_600_000), null);
});


test("renderCard: the coach's conclusion stands whole, as a block", () => {
  const long = "Rest today. ".repeat(30).trim();
  const html = renderCard({ id: "j-9", kind: "train-today", headline: "h", verdict: long }, { open: false });
  assert.match(html, /class="card-verdict"/);
  assert.ok(html.includes(long), "not cut");
});

test("renderCard: what changed since the last card sits with the further points", () => {
  const html = renderCard({ id: "j-8", kind: "train-today", headline: "h", verdict: "v",
    bullets: ["a", "b", "c"], delta: "Sleep is better than yesterday." }, { open: true });
  assert.doesNotMatch(html, /<summary>Since the last card<\/summary>/);
  assert.match(html, /1 more point · what changed since the last card/);
});

/* ── A card as a conversation (roadmap 25) ─────────────────────────────── */

import { renderCheckIn, renderNext, renderTold, NEXT_TITLE, CHECK_IN_TITLE } from "../src/runspector/web/static/cards.js";

test("a next step is a button with the app's own title, the coach's why beside it", () => {
  const html = renderNext("j-1", [{ action: "plan-week", why: "for your <b>return</b> week" },
                                  { action: "apply_workout", why: "x" }]);
  assert.match(html, /data-next="plan-week"[^>]*data-next-from="j-1"/);
  assert.match(html, />→ Plan my week</);
  assert.match(html, /for your &lt;b&gt;return&lt;\/b&gt; week/);
  assert.doesNotMatch(html, /apply_workout/, "a step off the menu is no button");
  assert.equal(renderNext("j-1", null), "");
  assert.deepEqual(Object.keys(NEXT_TITLE).sort(), ["plan-week", "train-today", "week-review", "why-vo2max"]);
});

test("what a card noted says so, with a way to let go", () => {
  const html = renderTold([{ id: "deadbeef", text: "Has <45> minutes on weekdays", instead: "Has <30>" }]);
  assert.match(html, /Noted for later<\/span> Has &lt;45&gt; minutes on weekdays/);
  assert.match(html, /\(instead of: Has &lt;30&gt;\)/);
  assert.doesNotMatch(renderTold([{ id: "a", text: "x y z" }]), /instead of/);
  assert.match(html, /data-forget="deadbeef"/);
  assert.equal(renderTold(null), "");
});

test("an answer whose card is gone still has a field to ask on", () => {
  const loose = { id: "j-5", kind: "why-vo2max", parent: "j-gone", question: "q", headline: "h",
                  verdict: "v", bullets: ["b"] };
  assert.match(renderCard(loose, { open: true }), /data-fu-card="j-5"/);
});

test("a next step on an answer is pending on the conversation's card", () => {
  assert.match(renderNext("j-2", [{ action: "plan-week" }], "j-1"), /data-next-from="j-2" data-next-root="j-1"/);
});

test("an answer shows the question; the question field stands under the thread", () => {
  const root = { id: "j-1", kind: "why-vo2max", headline: "h", verdict: "v", bullets: ["a"] };
  const reply = { id: "j-2", kind: "why-vo2max", parent: "j-1", question: "And the <weight>?",
                  headline: "h2", verdict: "v2", bullets: ["b"] };
  const html = renderCard(root, { open: true, children: [reply] });
  assert.match(html, /class="card-question">You asked: And the &lt;weight&gt;\?/);
  assert.equal((html.match(/data-fu-card=/g) || []).length, 1, "one field, for the whole thread");
  assert.ok(html.indexOf("data-fu-card") > html.indexOf("You asked"), "under the answers");
  assert.doesNotMatch(html, /<summary>Feedback or a follow-up question/);
  assert.match(html, /placeholder="Ask on…"/);
});

test("Should I train today? started from a card is the day's card", () => {
  const c = { id: "j-3", kind: "train-today", parent: "j-1", via: "next", day: "2026-11-01" };
  assert.equal(todayCard([c], "2026-11-01")?.card.id, "j-3");
  assert.equal(todayCard([{ ...c, via: null }], "2026-11-01"), null, "an answer in a thread is not");
});

test("the You tab lists each fact with the question it comes from and a way to let go", async () => {
  const { toldCard } = await import("../src/runspector/web/static/you.js");
  const html = toldCard({ told: [{ id: "deadbeef", text: "Runs <early>", day: "2026-11-01",
                                   said: "I run <early>, can I add a second run?" }] });
  assert.match(html, /What you told the coach/);
  assert.match(html, /Runs &lt;early&gt;<\/div>.*from what you asked on 2026-11-01: "I run &lt;early&gt;, can I add a second run\?".*data-forget="deadbeef"/s);
  assert.match(toldCard({ told: [] }), /Nothing yet/);
});

test("a card offers the check-in the athlete named as the Today tab's own button", () => {
  const html = renderCheckIn("pain");
  assert.match(html, /data-check-in="pain" data-check-in-do="say">Pain</);
  assert.match(html, /no run while it lasts/);
  assert.equal(renderCheckIn("fever"), "");
  assert.equal(renderCheckIn("__proto__"), "");
  assert.equal(renderCheckIn(null), "");
  assert.deepEqual(Object.keys(CHECK_IN_TITLE).sort(), ["ill", "pain", "sore", "stressed"]);
  // The server lists it only on the day the card was written (`jobs.public_cards`).
  const card = { id: "j-1", kind: "ask", question: "q", headline: "h", verdict: "v", bullets: ["b"],
                 check_in: "sore", day: "2026-08-20" };
  assert.match(renderCard(card, { open: true }), /data-check-in="sore"/);
  assert.doesNotMatch(renderCard({ ...card, check_in: null }, { open: true }), /data-check-in=/);
});

test("the athlete's question shows as they typed it - 5*3 min is no emphasis", () => {
  const card = { id: "j-1", kind: "ask", question: "Can I do 5*3 min and 4*4 min this week?",
                 headline: "h", verdict: "v", bullets: ["b"] };
  assert.match(renderCard(card, { open: true }), /You asked: Can I do 5\*3 min and 4\*4 min this week\?/);
});

test("the question field says to wait for an answer on its way, and stays open", async () => {
  const { renderFollowUp } = await import("../src/runspector/web/static/cards.js");
  const waiting = renderFollowUp("j-1", { job_id: "j-2" }, 1);
  assert.match(waiting, /ask on when it is here/);
  assert.doesNotMatch(waiting, /disabled/, "the server turns a question away - the field never stays shut");
});

test("a card says when the list for the coach is full", () => {
  assert.match(renderTold([], true), /Not noted<\/span>\s*your list for the coach is full/);
  assert.equal(renderTold([], false), "");
});

test("renderProposal: the athlete's change puts the coach's word next to the button", async () => {
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const note = "Wed 4 Nov Threshold is 24 hours from the hard session on Tue 3 Nov - hard days sit 48 hours apart.";
  const p = { id: "p-20261102-120000-abcd", day: "2026-11-04", days: 1, status: "open", change: true,
              notes: [note], preview: "Wed 2026-11-04: Threshold 3x10 min\n  coach: " + note };
  const html = renderProposal(p);
  assert.match(html, /Your change/);
  assert.match(html, /The coach/);
  assert.match(html, /hard days sit 48 hours apart/);
  assert.doesNotMatch(html.split("proposal-steps")[1].split("</pre>")[0], /coach:/,
                      "said once, next to the button - not again in the steps");
  assert.match(html, /Put the change on watch/);
  const fine = renderProposal({ ...p, notes: [], preview: "Fri 2026-11-06: Easy run 24 min" });
  assert.match(fine, /nothing against it/);
  const out = renderProposal({ ...p, days: 0, notes: [], preview: "Takes off the calendar: Mon 2026-11-02 \"Easy\"" });
  assert.match(out, /Take it off the watch/);
  const done = renderProposal({ ...p, status: "applied", pending: 0, workouts: [] });
  assert.match(done, /Undo the change/);
});

test("renderProposal: a change the coach filed is not called the athlete's own", async () => {
  // Security review: a change the coach filed from a card read "Your change ...
  // the change stands as you made it".
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const p = { id: "p-20261102-120000-abcd", day: "2026-11-04", days: 0, status: "open", change: true,
              filed_by: "coach", notes: [], preview: "Takes off the calendar: Wed 2026-11-04 \"Race\"" };
  const html = renderProposal(p);
  assert.doesNotMatch(html, /Your change|as you made it/);
  assert.match(html, /The coach's change/);
  assert.match(html, /check what it takes off/i);
  assert.match(renderProposal({ ...p, filed_by: "athlete" }), /Your change/);
});

test("renderProposal: a change half done offers both the retry and the way back", async () => {
  // Review: Saturday came off, Friday's upload failed - the card had no undo.
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const p = { id: "p-20261102-120000-abcd", day: "2026-11-06", days: 1, status: "open", change: true,
              filed_by: "athlete", notes: [], taken_off: 1, pending: 1, workouts: [],
              preview: "Fri 2026-11-06: Easy run 24 min" };
  const half = renderProposal(p);
  assert.match(half, /data-apply=/);
  assert.match(half, /data-undo=/);
  const done = renderProposal({ ...p, status: "applied", pending: 0, workouts: [9001], taken_off: 1 });
  assert.match(done, /Changed on Garmin/);
  assert.match(done, /Undo the change/);
});

test("renderProposal: an old day Garmin would not take off gets its own button", async () => {
  // Round 2: Friday's session was up, Saturday's removal refused - no button
  // could try again.
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const html = renderProposal({ id: "p-20261102-120000-abcd", day: "2026-11-06", days: 1,
    status: "applied", change: true, filed_by: "athlete", notes: [], pending: 0, retry_off: 1,
    taken_off: 0, workouts: [9001], preview: "Fri 2026-11-06: Easy run 24 min" });
  assert.match(html, /data-apply=/);
  assert.match(html, /Take the old day off/);
  assert.match(html, /Undo the change/);
});

test("renderProposal: a change reads as what happens to each day, the watch's details folded", async () => {
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const html = renderProposal({ id: "p-20261102-120000-abcd", day: "2026-11-05", days: 1, status: "open",
    change: true, filed_by: "athlete", notes: [],
    lines: ["Thu 5 Nov: Easy run 24 min - moved from Fri 6 Nov", "Mon 2 Nov: \"<b>Run</b>\" - taken out"],
    preview: "Thu 2026-11-05: Easy run 24 min\nreplaces on the calendar: 2026-11-06 (schedule 4471209)" });
  assert.match(html, /<li>Thu 5 Nov: Easy run 24 min - moved from Fri 6 Nov<\/li>/);
  assert.match(html, /&lt;b&gt;Run&lt;\/b&gt;/);
  assert.match(html, /<details[^>]*><summary>What goes to Garmin<\/summary><pre class="proposal-steps">/);
});

test("renderProposal: one plain line per held session (R3 final review F-7)", async () => {
  const { renderProposal, heldLines } = await import("../src/runspector/web/static/cards.js");
  const flat = s => s.split(/\s+/).join(" ");
  const p = { id: "p-20260921-090000-ab12", status: "open", days: 1, pending: 1, change: true,
              day: "2026-09-22", preview: "…", workouts: [], warnings: ["w1"],
              held: [{ day: "2026-09-22", name: "Easy run 30 min",
                       by: [{ proposal: "p-a", schedule_id: 501, state: "unsettled",
                              title: "Tempo 45 min", day: "2026-09-22" }] }] };
  const html = flat(renderProposal(p, {}));
  assert.match(html, /2026-09-22 Easy run 30 min: waits until Tempo 45 min \(2026-09-22\) is confirmed off/);
  assert.ok(html.indexOf("waits until") < html.indexOf("w1"), "said before the warnings");
  assert.equal((html.match(/proposal-held/g) || []).length, 1, "one line per held session");
  const two = flat(heldLines({ held: [p.held[0], { ...p.held[0], day: "2026-09-23", name: "Long" }] }));
  assert.equal((two.match(/proposal-held/g) || []).length, 2);
  const esc = flat(heldLines({ held: [{ ...p.held[0], name: "<b>x</b>" }] }));
  assert.ok(esc.includes("&lt;b&gt;x") && !esc.includes("<b>x"), "escaped");
  assert.equal(heldLines({ held: [] }), "");
  assert.equal(heldLines({}), "", "a view without the field renders as before");
  assert.doesNotMatch(flat(renderProposal({ ...p, held: undefined }, {})), /waits until/);
});

test("renderProposal: a session refused by a NOT_REMOVED removal is not offered again (RV4-04)", async () => {
  const { renderProposal, heldLines, NOT_REMOVED } = await import("../src/runspector/web/static/cards.js");
  const flat = s => s.split(/\s+/).join(" ");
  // Its OWN removal ended NOT_REMOVED (by.proposal is this card's id).
  const held = [{ day: "2026-06-12", name: "Easy run 30 min",
                  by: [{ proposal: "p-20260612-090000-ab12", schedule_id: 500001, state: NOT_REMOVED,
                         title: "Easy run 40 min", day: "2026-06-12" }] }];
  // Two-session change: one placed, the swap refused - status applied, pending 0.
  const two = flat(renderProposal({ id: "p-20260612-090000-ab12", day: "2026-06-12", days: 2,
    status: "applied", change: true, filed_by: "athlete", notes: [], pending: 0, retry_off: 0,
    refused: 1, taken_off: 0, workouts: [900002], preview: "…", held }));
  assert.doesNotMatch(two, /data-apply=/, "no apply for the refused session");
  assert.doesNotMatch(two, /Changed on Garmin|Put the remaining|waits until/);
  assert.match(two, /Not made as approved - file a new change/);
  assert.match(two, /not added - Easy run 40 min \(2026-06-12\) was not taken off as approved; file a new change/);
  assert.match(two, /data-undo=/, "what was placed can still be taken back");
  // Its only session refused: still "open", nothing on Garmin - no apply, no undo.
  const one = flat(renderProposal({ id: "p-20260612-090000-ab12", day: "2026-06-12", days: 1,
    status: "open", change: true, filed_by: "athlete", notes: [], pending: 0, retry_off: 0,
    refused: 1, taken_off: 0, workouts: [], preview: "…", held }));
  assert.doesNotMatch(one, /data-apply=|data-undo=/);
  assert.match(one, /Not made as approved - file a new change/);
  // A session that waits (not refused) keeps its wording and its button.
  const waiting = flat(renderProposal({ id: "p-20260612-090000-ab14", day: "2026-06-12", days: 1,
    status: "open", change: true, filed_by: "athlete", notes: [], pending: 1, refused: 0,
    workouts: [], preview: "…", held: [{ ...held[0], by: [{ ...held[0].by[0], state: "unsettled" }] }] }));
  assert.match(waiting, /data-apply=/);
  assert.match(waiting, /waits until Easy run 40 min \(2026-06-12\) is confirmed off/);
  assert.equal(NOT_REMOVED, "not removed - file a new change");
  assert.doesNotMatch(flat(heldLines({ id: "p-20260612-090000-ab12", held })), /waits until/);
});

test("renderProposal: ANOTHER change's NOT_REMOVED removal holds, never refuses for good (RV4-10)", async () => {
  const { renderProposal, heldLines, NOT_REMOVED } = await import("../src/runspector/web/static/cards.js");
  const flat = s => s.split(/\s+/).join(" ");
  const held = [{ day: "2026-06-12", name: "Easy run 30 min",
                  by: [{ proposal: "p-20260612-080000-0b0b", schedule_id: 500001, state: NOT_REMOVED,
                         title: "Easy run 40 min", day: "2026-06-12" }] }];
  // The server counts it pending (not refused): the apply stays offered.
  const html = flat(renderProposal({ id: "p-20260612-090000-ab15", day: "2026-06-12", days: 1,
    status: "open", change: true, filed_by: "athlete", notes: [], pending: 1, retry_off: 0,
    refused: 0, taken_off: 0, workouts: [], preview: "…", held }));
  assert.match(html, /data-apply=/);
  assert.doesNotMatch(html, /Not made as approved|file a new change/);
  assert.match(html, /waits - Easy run 40 min \(2026-06-12\) was not taken off as approved by another change; it is put on only once that change is undone or the day has passed/);
  // The same held line on the card of the change that owns the removal: refused.
  const own = flat(heldLines({ id: "p-20260612-080000-0b0b", held }));
  assert.match(own, /not added - Easy run 40 min \(2026-06-12\) was not taken off as approved; file a new change/);
});

test("renderProposal: a hold by a change that cannot be undone is refused, not offered (RV4-13)", async () => {
  const { renderProposal, NOT_REMOVED } = await import("../src/runspector/web/static/cards.js");
  const flat = s => s.split(/\s+/).join(" ");
  const held = [{ day: "2026-06-12", name: "Easy run 30 min",
                  by: [{ proposal: "p-20260612-080000-0b0c", schedule_id: 500001, state: NOT_REMOVED,
                         title: "Easy run 40 min", day: "2026-06-12" }] }];
  // The server counts it refused (pending 0) and names the holder in stuck_by.
  const html = flat(renderProposal({ id: "p-20260612-090000-ab16", day: "2026-06-12", days: 2,
    status: "applied", change: true, filed_by: "athlete", notes: [], pending: 0, retry_off: 0,
    refused: 1, stuck_by: ["p-20260612-080000-0b0c"], taken_off: 0, workouts: [900003],
    preview: "…", held }));
  assert.doesNotMatch(html, /data-apply=|waits/);
  assert.match(html, /Not made as approved - file a new change/);
  assert.match(html, /not added - another change could not take Easy run 40 min \(2026-06-12\) off as approved and cannot be undone; this session cannot go on 2026-06-12 - file a new change for another day if you still want it/);
  // The same hold while the holder can still be undone: waits, apply offered.
  const waits = flat(renderProposal({ id: "p-20260612-090000-ab16", day: "2026-06-12", days: 1,
    status: "open", change: true, filed_by: "athlete", notes: [], pending: 1, refused: 0,
    stuck_by: [], workouts: [], preview: "…", held }));
  assert.match(waits, /data-apply=/);
  assert.match(waits, /waits - Easy run 40 min/);
  assert.doesNotMatch(waits, /cannot be undone/);
});

test("renderProposal: what a swap already took off is named, with the undo (R1-01A AF-02)", async () => {
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const flat = s => s.split(/\s+/).join(" ");
  // A plain swap: the first target came off, the second changed between the
  // check and its cancellation - not complete, status still "open".
  const base = { id: "p-20260612-090000-af02", day: "2026-06-12", days: 1, status: "open",
    pending: 1, refused: 0, retry_off: 0, workouts: [], preview: "…", can_undo: true,
    taken_off_list: [{ title: "Easy run 40 min", day: "2026-06-12" }] };
  const waiting = flat(renderProposal(base));
  assert.match(waiting, /Already taken off your calendar by this change: Easy run 40 min \(2026-06-12\)/);
  assert.match(waiting, /not everything of this change is on Garmin/);
  assert.match(waiting, /data-undo=/);
  assert.match(waiting, /Undo the change/);
  // The next apply refused the session for good: still named, still undoable.
  const refused = flat(renderProposal({ ...base, pending: 0, refused: 1 }));
  assert.match(refused, /Not made as approved - file a new change/);
  assert.match(refused, /Already taken off your calendar by this change: Easy run 40 min/);
  assert.match(refused, /data-undo=/);
  assert.doesNotMatch(refused, /data-apply=/);
  // No safe undo on this connection: named, and where to undo it instead.
  const noUndo = flat(renderProposal({ ...base, can_undo: false }));
  assert.match(noUndo, /Already taken off your calendar/);
  assert.doesNotMatch(noUndo, /data-undo=|Undo the change puts it back/);
  assert.match(noUndo, /use Garmin Connect/);
  // Nothing taken off (the whole group refused up front): no line, no undo.
  const none = flat(renderProposal({ ...base, pending: 0, refused: 1, taken_off_list: [] }));
  assert.doesNotMatch(none, /Already taken off|data-undo=/);
  // A complete swap: no extra line, the card as before.
  const done = flat(renderProposal({ ...base, status: "applied", pending: 0, workouts: [9001] }));
  assert.doesNotMatch(done, /Already taken off/);
  assert.match(done, /Cancel on Garmin/);
  // Escaped.
  const esc = flat(renderProposal({ ...base, taken_off_list: [{ title: "<b>x</b>", day: "2026-06-12" }] }));
  assert.ok(esc.includes("&lt;b&gt;x") && !esc.includes("<b>x"));
});

// R1-01A AI-03: a session whose scheduling outcome Garmin did not confirm
// (AH-04: `schedule_unknown`, not pending; `uncertain_days` names its day)
// is never shown with the green "On Garmin" pill - an "unclear" pill names
// the day instead. The confirmed case keeps the green pill (control).
test("renderProposal: no On Garmin pill while a day is uncertain (AI-03)", async () => {
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const base = { id: "p-20261121-090000-ab12", status: "applied", days: 1, pending: 0,
    refused: 0, workouts: [900001], day: "2026-11-23", preview: "…", warnings: [] };
  const unsure = renderProposal({ ...base, uncertain_days: ["2026-11-23"] }, {})
    .split(/\s+/).join(" ");
  assert.doesNotMatch(unsure, /pill-ok/);
  assert.doesNotMatch(unsure, />On Garmin/);
  assert.match(unsure, /pill pill-warn">Unclear on Garmin · check 2026-11-23</);
  assert.match(unsure, /Not complete: 2026-11-23 may still hold a session/);
  assert.match(unsure, /data-undo="p-20261121-090000-ab12"/);
  assert.doesNotMatch(unsure, /data-apply=/, "nothing to apply: it is not sent again");
  const change = renderProposal({ ...base, change: true, uncertain_days: ["2026-11-23"] }, {})
    .split(/\s+/).join(" ");
  assert.doesNotMatch(change, /pill-ok|Changed on Garmin/);
  const sure = renderProposal(base, {}).split(/\s+/).join(" ");
  assert.match(sure, /pill pill-ok">On Garmin · workout 900001 · 2026-11-23</);
});

// R1-01A AJ-03 / Codex T5 + T4: the server's ONE classification. A session
// whose upload or scheduling outcome is unknown (`unknown`, not `pending`)
// is never offered as "Put the remaining N on watch" and never counted on
// Garmin; the card says so even without an uncertain day (an upload).
test("renderProposal: an unknown outcome is never offered or counted (T5/T4)", async () => {
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const base = { id: "p-20261121-170000-ab12", status: "applied", days: 1, pending: 0,
    refused: 0, workouts: [900001], day: "2026-11-23", preview: "…", warnings: [],
    unknown: 1, placed: 0, item_states: ["unknown remote outcome"] };
  const sched = renderProposal({ ...base, uncertain_days: ["2026-11-23"] }, {})
    .split(/\s+/).join(" ");
  assert.doesNotMatch(sched, /data-apply=|Put the remaining|pill-ok/);
  assert.match(sched, /Unclear on Garmin · check 2026-11-23/);
  const upload = renderProposal({ ...base, workouts: [] }, {}).split(/\s+/).join(" ");
  assert.doesNotMatch(upload, /data-apply=|Put the remaining|pill-ok|On Garmin ·/);
  assert.match(upload, /pill pill-warn">Unclear on Garmin</);
  assert.match(upload, /Not complete: 1 session\(s\) have no settled answer from Garmin/);
  // A week: 1 placed, 1 unknown, 1 pending - "1 of 3 on Garmin".
  // R1-01A R4-FA F1 (changed expectation): the pending one is NOT offered
  // beside the unknown one (was "Put the remaining 1 on watch").
  const week = renderProposal({ ...base, days: 3, pending: 1, placed: 1, unknown: 1,
    workouts: [900001, 900002] }, {}).split(/\s+/).join(" ");
  assert.match(week, /1 of 3 on Garmin/);
  assert.doesNotMatch(week, /data-apply=|Put the remaining/);
  assert.doesNotMatch(week, /proposal-net/, "no 'only what is listed goes' beside no apply");
  assert.match(week, /pill pill-warn">Unclear on Garmin</);
  // Control: without the unknown one the pending one is offered.
  const rest = renderProposal({ ...base, days: 3, pending: 1, placed: 1, unknown: 0,
    item_states: [], workouts: [900001, 900002] }, {}).split(/\s+/).join(" ");
  assert.match(rest, /Put the remaining 1 on watch/);
});

test("renderProposal: an unfinished undo is named and nothing is offered (R4-T3-notice, AJ-01)", async () => {
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  // The view in the AJ-01 window: applied, `pending` 1 (what an apply would
  // add), `offered_pending` 0, the session the undo took off named.
  const text = 'An undo of this change did not finish: it took 2026-06-12 "Easy run 30 min" off '
    + "Garmin, and the change was not closed (R1-01A AJ-01, an open finding).";
  const win = { id: "p-20261122-040000-ab12", status: "applied", days: 1, pending: 1,
    offered_pending: 0, refused: 0, workouts: [900001], day: "2026-06-12", preview: "…",
    warnings: [], unknown: 0, placed: 0, can_undo: true,
    interrupted_undo: [{ day: "2026-06-12", name: "Easy run 30 min" }],
    interrupted_undo_text: text };
  const html = renderProposal(win, {}).split(/\s+/).join(" ");
  assert.match(html, /An undo of this change did not finish: it took 2026-06-12 &quot;Easy run 30 min&quot;|An undo of this change did not finish: it took 2026-06-12 "Easy run 30 min"/);
  assert.match(html, /AJ-01/);
  assert.match(html, /Undo did not finish · open finding/);
  assert.doesNotMatch(html, /data-apply=|data-undo=|Put the remaining|pill-ok|On Garmin ·/);
  assert.doesNotMatch(html, /apply (this proposal |it )?again|still to add/i);
  // Control: the same proposal without the notice offers the remaining one.
  // R1-01A R4-FA F1: with the server's `offered_pending` for it (1) - the
  // card reads that count, not `pending`.
  const plain = renderProposal({ ...win, offered_pending: 1, interrupted_undo: [],
    interrupted_undo_text: "" }, {})
    .split(/\s+/).join(" ");
  assert.match(plain, /Put the remaining 1 on watch/);
  assert.doesNotMatch(plain, /did not finish/);
});

// R1-01A R4-FA F1: the REAL `open` view of an upload whose answer was lost -
// a ReadTimeout after Garmin created it, or a SIGKILL inside the upload
// (`tests/test_r4_fa.py`): status "open", nothing pending or offered, one
// unknown. Before R4-FA the card decided by `status` and offered "Put on
// Garmin" next to "may still hold a session".
test("renderProposal: an open proposal with an unknown upload offers no apply (R4-FA F1)", async () => {
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const flat = s => s.split(/\s+/).join(" ");
  const view = { id: "p-20261127-090000-ab12", day: "2026-06-12", days: 1, status: "open",
    preview: "…", workouts: [], pending: 0, offered_pending: 0, placed: 0, unknown: 1,
    item_states: ["unknown remote outcome"], uncertain_days: ["2026-06-12"], refused: 0,
    can_undo: false, warnings: [], interrupted_undo: [], interrupted_undo_text: "" };
  const html = flat(renderProposal(view, {}));
  assert.doesNotMatch(html, /data-apply=|Put on Garmin|Put the remaining|pill-ok/);
  assert.match(html, /pill pill-warn">Unclear on Garmin · check 2026-06-12</);
  assert.match(html, /Not complete: 2026-06-12 may still hold a session/);
  assert.doesNotMatch(html, /proposal-net/, "no 'only what is listed goes' beside nothing to press");
  // Control: the same open view with its session offered.
  const fine = flat(renderProposal({ ...view, pending: 1, offered_pending: 1, unknown: 0,
    item_states: ["safe to continue"], uncertain_days: [] }, {}));
  assert.match(fine, /data-apply="p-20261127-090000-ab12"/);
  assert.match(fine, /Put on Garmin/);
  assert.match(fine, /proposal-net/);
  // Nothing offered and nothing unknown (its day has passed): no apply either.
  const none = flat(renderProposal({ ...view, unknown: 0, item_states: ["confirmed refused"],
    uncertain_days: [] }, {}));
  assert.doesNotMatch(none, /data-apply=/);
  assert.match(none, /Nothing left to put on Garmin/);
  // A change that only takes a session off counts no session: offered while open.
  const removing = flat(renderProposal({ ...view, change: true, days: 0, unknown: 0,
    item_states: [], uncertain_days: [], can_undo: true }, {}));
  assert.match(removing, /data-apply="p-20261127-090000-ab12"[^>]*>[^<]*Take it off the watch/);
});

// R1-01A R4-FA2 N1: a replaced entry whose cancellation or put-back has an
// unknown outcome (`unsettled_replaces`, from `tests/test_r4_fa.py`'s real
// views) counts as unknown: no apply beside it - for a removal-only change
// and for a move - and the Unclear pill names the day.
test("renderProposal: no apply beside a lost cancellation (R4-FA2 N1)", async () => {
  const { renderProposal } = await import("../src/runspector/web/static/cards.js");
  const flat = s => s.split(/\s+/).join(" ");
  const removal = { id: "p-20261127-100000-ab12", day: "", days: 0, status: "open", change: true,
    preview: "Takes off the calendar: Tue 2026-06-16 \"Easy\"", workouts: [], pending: 0,
    offered_pending: 0, placed: 0, unknown: 0, unsettled_replaces: 1, item_states: [],
    uncertain_days: ["2026-06-16"], refused: 0, can_undo: true, warnings: [],
    interrupted_undo: [], interrupted_undo_text: "" };
  const r = flat(renderProposal(removal, {}));
  assert.doesNotMatch(r, /data-apply=|Take it off the watch|pill-ok/);
  assert.match(r, /pill pill-warn">Unclear on Garmin · check 2026-06-16</);
  assert.doesNotMatch(r, /proposal-net/);
  // Control: the same removal with nothing unsettled is offered.
  const ok = flat(renderProposal({ ...removal, unsettled_replaces: 0, uncertain_days: [] }, {}));
  assert.match(ok, /data-apply="p-20261127-100000-ab12"[^>]*>[^<]*Take it off the watch/);
  // A move: its new session pending; even a view that still counted it as
  // offered (an older server) offers nothing beside the lost cancellation.
  const move = { ...removal, days: 1, day: "2026-06-19", pending: 1, offered_pending: 1,
    item_states: ["safe to continue"], uncertain_days: ["2026-06-20"],
    preview: "Fri 2026-06-19: Easy run 24 min" };
  const m = flat(renderProposal(move, {}));
  assert.doesNotMatch(m, /data-apply=|Put the change on watch|pill-ok/);
  assert.match(m, /pill pill-warn">Unclear on Garmin · check 2026-06-20</);
  assert.doesNotMatch(m, /proposal-net/);
  const mok = flat(renderProposal({ ...move, unsettled_replaces: 0, uncertain_days: [] }, {}));
  assert.match(mok, /data-apply=/);
});
