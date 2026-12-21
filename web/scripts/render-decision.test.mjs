import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import test from "node:test";
import { fileURLToPath } from "node:url";

const entry = fileURLToPath(new URL("./render-decision.mjs", import.meta.url));
function render(view) {
  return spawnSync(process.execPath, [entry], {
    input: JSON.stringify(view), encoding: "utf8", maxBuffer: 4 * 1024 * 1024,
  });
}
function example() {
  // Synthetic weekdays for an offline export test, never used by the market reader.
  const points = [];
  for (let day = new Date("2026-06-18"); day <= new Date("2026-12-18"); day.setUTCDate(day.getUTCDate() + 1)) {
    if (day.getUTCDay() % 6 !== 0) points.push([day.toISOString().slice(0, 10), 100]);
  }
  points[1][1] = 110;
  points[2][1] = 90;
  points.at(-1)[1] = 105;
  const price = {
    id: "price", as_of: points.at(-1)[0], value: 105, start: points[0][0],
    observations: points.length, high: [...points[1]], low: [...points[2]],
    five_sessions_ago: [...points.at(-6)], change_five_sessions_pct: 5, from_high_pct: -4.55,
    unit: "点", precision: 2, label: "样本收盘", source: "示例", urls: [],
  };
  return {
    subject: "图文一致性样本", purpose: "定投新钱", checked_at: "2026-12-21T13:00:00+08:00",
    headline: "仅供核对", resolution: "测试文字 </script><p>样本</p>", limit: "仅作示例",
    readings: {counter: {reason: "真实判断另核。", refs: ["price"]}},
    chart: {id: "price", points}, evidence: {price},
  };
}

test("offline file contains the same one curve and safely quoted source text", () => {
  const view = example();
  const {status, stdout, stderr} = render(view);
  assert.equal(status, 0, stderr);
  assert.match(stdout, /^<!doctype html>/);
  assert.doesNotMatch(stdout, /<script[^>]+src=|<\/script><p>样本/);
  assert.deepEqual(JSON.parse(stdout.match(/window\.__DATA__=(.*?);<\/script>/)[1]), view);
});

test("stop before export on mismatched text, prices, time series, or private attachments", () => {
  for (const change of [
    view => { view.evidence.price.change_five_sessions_pct = 4; },
    view => { view.evidence.price.from_high_pct = 0; },
    view => { view.evidence.price.high[0] = view.chart.points[0][0]; },
    view => { view.chart.points.at(-1)[1] = 102; },
    view => { view.chart.points[10][0] = view.chart.points[9][0]; },
    view => { view.chart.points.splice(10, 1); },
    view => { view.sales = [{amount_yuan: 100}]; },
    view => { delete view.readings.counter; },
  ]) {
    const view = example();
    change(view);
    const result = render(view);
    assert.notEqual(result.status, 0);
    assert.equal(result.stdout, "");
  }
});
