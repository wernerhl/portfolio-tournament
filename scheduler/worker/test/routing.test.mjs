// node --test scheduler/worker/test/
import { test } from "node:test";
import assert from "node:assert/strict";
import { due, dueUtc, dispatch, etParts, ROUTES, DEPLOYERS, UTC_ROUTES, CRON_ET, CRON_UTC, CRYPTO_REPO } from "../src/index.js";
import { readFileSync } from "node:fs";

const at = iso => new Date(iso);
const wf = jobs => jobs.map(j => `${j.workflow} ${j.inputs.trigger}`);

test("15:40/15:46/15:52 ET dispatch the options snapshot under daylight time (UTC-4)", () => {
  assert.deepEqual(wf(due(at("2026-10-06T19:40:00Z"))), ["options_snapshot.yml external 15:40 ET"]);
  assert.deepEqual(wf(due(at("2026-10-06T19:46:00Z"))), ["options_snapshot.yml external 15:46 ET"]);
  assert.deepEqual(wf(due(at("2026-10-06T19:52:00Z"))), ["options_snapshot.yml external 15:52 ET"]);
});

test("the same Eastern times under standard time (UTC-5), and nothing an hour off", () => {
  assert.deepEqual(wf(due(at("2026-11-03T20:40:00Z"))), ["options_snapshot.yml external 15:40 ET"]);
  assert.deepEqual(due(at("2026-11-03T19:40:00Z")), []);          // 14:40 EST
  assert.deepEqual(due(at("2026-10-06T20:40:00Z")), []);          // 16:40 EDT
});

test("16:05 ET decides the day (the options snapshot check), in both seasons", () => {
  assert.deepEqual(wf(due(at("2026-10-06T20:05:00Z"))), ["options_snapshot_check.yml external 16:05 ET"]);
  assert.deepEqual(wf(due(at("2026-12-07T21:05:00Z"))), ["options_snapshot_check.yml external 16:05 ET"]);
});

test("weekends dispatch nothing", () => {
  assert.deepEqual(due(at("2026-10-10T19:40:00Z")), []);          // Saturday
  assert.deepEqual(due(at("2026-10-11T19:46:00Z")), []);          // Sunday
});

test("every route minute is reachable by the wrangler cron (its minute list; UTC hours 13-21)", () => {
  const toml = readFileSync(new URL("../wrangler.toml", import.meta.url), "utf8");
  const minutes = new Set(toml.match(/crons = \["([0-9,]+) 13-21/)[1].split(",").map(Number));
  for (const r of ROUTES) for (const hm of r.et) {
    const [h, m] = hm.split(":").map(Number);
    assert.ok(minutes.has(m), `${r.workflow} ${hm}: minute ${m} not in the cron`);
    for (const off of [4, 5]) assert.ok(h + off >= 13 && h + off <= 21, `${r.workflow} ${hm}: UTC hour ${h + off} outside 13-21`);
  }
});

test("double-dispatch test date: two 15:40 options dispatches, only on that date", () => {
  const env = { DOUBLE_DISPATCH_ON: "2026-10-07" };
  assert.equal(due(at("2026-10-07T19:40:00Z"), ROUTES, env).length, 2);
  assert.equal(due(at("2026-10-07T19:46:00Z"), ROUTES, env).length, 1);
  assert.equal(due(at("2026-10-08T19:40:00Z"), ROUTES, env).length, 1);
});

test("etParts reads Eastern time", () => {
  assert.deepEqual(etParts(at("2026-10-06T19:40:00Z")), { date: "2026-10-06", hm: "15:40", weekday: "Tue" });
  assert.deepEqual(etParts(at("2026-10-07T04:05:00Z")), { date: "2026-10-07", hm: "00:05", weekday: "Wed" });
});

test("dispatch posts to the workflow's dispatches endpoint and retries only on 5xx", async () => {
  const calls = [];
  const mk = statuses => async (url, init) => { calls.push({ url, init }); const s = statuses.shift(); return { status: s, text: async () => "x" }; };
  const env = { GH_TOKEN: "test-token-not-real" };
  let r = await dispatch(env, "options_snapshot.yml", { trigger: "t" }, mk([204]), async () => {});
  assert.equal(r.ok, true);
  assert.equal(calls[0].url, "https://api.github.com/repos/wernerhl/portfolio-tournament/actions/workflows/options_snapshot.yml/dispatches");
  assert.deepEqual(JSON.parse(calls[0].init.body), { ref: "main", inputs: { trigger: "t" } });
  calls.length = 0;
  r = await dispatch(env, "options_snapshot.yml", { trigger: "t" }, mk([502, 503, 204]), async () => {});
  assert.equal(r.ok, true); assert.equal(r.attempt, 3);
  calls.length = 0;
  r = await dispatch(env, "options_snapshot.yml", { trigger: "t" }, mk([422]), async () => {});
  assert.equal(r.ok, false); assert.equal(calls.length, 1);
});

test("forced-miss test date: the 16:05 check carries force_miss_date, only on that date", () => {
  const env = { FORCE_MISS_ON: "2026-10-07" };
  assert.deepEqual(due(at("2026-10-07T20:05:00Z"), ROUTES, env)[0].inputs, { trigger: "external 16:05 ET", force_miss_date: "2026-10-07" });
  assert.deepEqual(due(at("2026-10-08T20:05:00Z"), ROUTES, env)[0].inputs, { trigger: "external 16:05 ET" });
  assert.deepEqual(due(at("2026-10-07T19:40:00Z"), ROUTES, env)[0].inputs, { trigger: "external 15:40 ET" });
});

test("the time-window workflows: market open 10:00, analytics at :10, intraday at :20/:50", () => {
  assert.deepEqual(wf(due(at("2026-10-06T14:00:00Z"))), ["market_open.yml external 10:00 ET"]);
  assert.deepEqual(wf(due(at("2026-10-06T14:10:00Z"))), ["intraday_analytics.yml external 10:10 ET"]);
  assert.deepEqual(wf(due(at("2026-10-06T13:50:00Z"))), ["intraday.yml external 09:50 ET"]);
  assert.deepEqual(wf(due(at("2026-11-04T20:50:00Z"))), ["intraday.yml external 15:50 ET"]);      // EST
  assert.deepEqual(wf(due(at("2026-10-06T20:10:00Z"))), ["intraday_analytics.yml external 16:10 ET"]);
});

test("no two Pages-deploying dispatches fall within 10 minutes of each other", () => {
  const mins = [];
  for (const r of ROUTES) if (DEPLOYERS.has(r.workflow)) for (const hm of r.et) { const [h, m] = hm.split(":").map(Number); mins.push([h * 60 + m, r.workflow, hm]); }
  mins.sort((a, b) => a[0] - b[0]);
  for (let i = 1; i < mins.length; i++) assert.ok(mins[i][0] - mins[i - 1][0] >= 10, `${mins[i - 1][1]} ${mins[i - 1][2]} and ${mins[i][1]} ${mins[i][2]}`);
});

// 6-Dec-2026: the crypto monitor's table (UTC, every day) on the second cron trigger
test("crypto: the hourly job at :07 of every hour, weekends included; nothing at other minutes", () => {
  const w = jobs => jobs.map(j => `${j.repo} ${j.workflow}`);
  assert.deepEqual(w(dueUtc(at("2026-12-06T10:07:00Z"))), [`${CRYPTO_REPO} hourly.yml`]);      // a Sunday
  assert.deepEqual(w(dueUtc(at("2026-12-07T23:07:00Z"))), [`${CRYPTO_REPO} hourly.yml`]);
  assert.deepEqual(dueUtc(at("2026-12-07T23:25:00Z")), []);
  assert.deepEqual(dueUtc(at("2026-12-07T13:40:00Z")), []);
});

test("crypto: daily at 01:25 UTC every day, weekly at 02:40 UTC on Sundays only; no inputs sent", () => {
  assert.deepEqual(dueUtc(at("2026-12-08T01:25:00Z")), [{ repo: CRYPTO_REPO, workflow: "daily.yml", inputs: {} }]);
  assert.deepEqual(dueUtc(at("2026-12-06T02:40:00Z")).map(j => j.workflow), ["weekly.yml"]);    // Sunday
  assert.deepEqual(dueUtc(at("2026-12-07T02:40:00Z")), []);                                      // Monday
});

test("the two cron triggers are those of wrangler.toml, and each UTC route minute is in the second", () => {
  const toml = readFileSync(new URL("../wrangler.toml", import.meta.url), "utf8");
  const crons = JSON.parse(toml.match(/crons = (\[[^\]]*\])/)[1]);
  assert.deepEqual(crons, [CRON_ET, CRON_UTC]);
  const minutes = new Set(CRON_UTC.split(" ")[0].split(",").map(Number));
  for (const r of UTC_ROUTES) {
    const ms = r.hourly !== undefined ? [r.hourly] : r.utc.map(hm => Number(hm.split(":")[1]));
    for (const m of ms) assert.ok(minutes.has(m), `${r.workflow}: minute ${m} not in ${CRON_UTC}`);
  }
});

test("dispatch to the crypto repository: its URL, and no inputs key when there are none", async () => {
  const calls = [];
  const f = async (url, init) => { calls.push({ url, init }); return { status: 204, text: async () => "" }; };
  const r = await dispatch({ GH_TOKEN: "test-token-not-real" }, "hourly.yml", {}, f, async () => {}, CRYPTO_REPO);
  assert.equal(r.ok, true);
  assert.equal(calls[0].url, "https://api.github.com/repos/wernerhl/crypto-monitor/actions/workflows/hourly.yml/dispatches");
  assert.deepEqual(JSON.parse(calls[0].init.body), { ref: "main" });
});

test("scheduled(): each trigger dispatches only its own table (a shared :40 minute does not double)", async () => {
  const mod = await import("../src/index.js");
  const sent = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => { sent.push(url); return { status: 204, text: async () => "" }; };
  try {
    await mod.default.scheduled({ scheduledTime: Date.parse("2026-12-07T20:40:00Z"), cron: CRON_ET }, { GH_TOKEN: "t" }, {});
    await mod.default.scheduled({ scheduledTime: Date.parse("2026-12-07T20:40:00Z"), cron: CRON_UTC }, { GH_TOKEN: "t" }, {});
  } finally { globalThis.fetch = realFetch; }
  assert.deepEqual(sent, ["https://api.github.com/repos/wernerhl/portfolio-tournament/actions/workflows/options_snapshot.yml/dispatches"]);
});
