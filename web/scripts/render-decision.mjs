// Export one checked decision as a self-contained figure. No running dashboard or browser API.
import { build } from "esbuild";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL(".", import.meta.url));
const raw = readFileSync(0, "utf8");
if (raw.length > 200000) throw new Error("单图资料过多。");
const view = JSON.parse(raw);
if (!view.chart || !Object.hasOwn(view.evidence, view.chart.id) || !view.readings.counter) {
  throw new Error("缺少本题曲线或反方依据。");
}
// Only the reviewed public view may be embedded. Keep quotes, receipts and raw drafts local.
const publicFields = new Set([
  "subject", "purpose", "basis", "assumption", "checked_at", "headline", "readings",
  "evidence", "resolution", "limit", "alternative", "recheck", "chart", "execution",
]);
if (Object.keys(view).some(key => !publicFields.has(key))) throw new Error("图中只接受已核的公开内容。");
const { id, points } = view.chart;
const fact = view.evidence[id];
const last = points.at(-1);
const same = (p, q) => p && q && p[0] === q[0] && p[1] === q[1];
if (fact.id !== id || !same(last, [fact.as_of, fact.value]) ||
    !points.every(([day, value], i) => Number.isFinite(value) &&
      /^\d{4}-\d{2}-\d{2}$/.test(day) && (!i || points[i - 1][0] < day))) {
  throw new Error("走势与所引资料的日期或数值不一致。");
}
if (id === "price") {
  const high = points.reduce((a, b) => a[1] >= b[1] ? a : b);
  const low = points.reduce((a, b) => a[1] <= b[1] ? a : b);
  const prior = points.at(-6);
  const matchesPct = (p, percent) => Number.isFinite(percent) &&
    Math.abs(100 * (last[1] / p[1] - 1) - percent) <= 0.005000001;
  if (points.length !== fact.observations || points[0][0] !== fact.start ||
      !same(high, fact.high) || !same(low, fact.low) || !same(prior, fact.five_sessions_ago) ||
      low[1] <= 0 || !matchesPct(prior, fact.change_five_sessions_pct) ||
      !matchesPct(high, fact.from_high_pct)) {
    throw new Error("高低点、近五个交易日涨跌或距高点的跌幅与图不符。");
  }
}
const data = JSON.stringify(view).replaceAll("<", "\\u003c").replaceAll(">", "\\u003e")
  .replaceAll("&", "\\u0026").replaceAll("\u2028", "\\u2028").replaceAll("\u2029", "\\u2029");
const { outputFiles } = await build({
  entryPoints: ["decision-chart.js"], absWorkingDir: root, bundle: true,
  target: "es2021", platform: "browser", define: { "process.env.NODE_ENV": '"production"' },
  write: false, minify: true, legalComments: "eof", format: "iife",
});
const code = outputFiles[0].text.replace(/<\/script/ig, "<\\/script");

process.stdout.write(`<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; connect-src 'none'">
<meta name="referrer" content="no-referrer">
<title>雷系统 · 操作依据</title>
<style>
* {box-sizing:border-box}
html{
 --paper:#f5f3ee;--ink:#16202b;--muted:#586674;--rule:#d8dfe3;
 --viz-surface:#fff;--viz-hero:#1a4367;--viz-tint:#f4f7f8;--viz-base:#5a6573;
 --viz-good:#256c51;--viz-bad:#985122;--viz-hairline:#e4e8ea;--viz-focus:#926127;
}
html[data-theme=dark]{
 --paper:#0b111b;--ink:#e6edf5;--muted:#afbdca;--rule:#364659;
 --viz-surface:#111927;--viz-hero:#80b6df;--viz-tint:#172332;--viz-base:#a9b9cb;
 --viz-good:#75c4a0;--viz-bad:#edaf7a;--viz-hairline:#29384c;--viz-focus:#ffd092;
 color-scheme:dark;
}
body{margin:0;color:var(--ink);background:var(--paper);font:16px/1.55 system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
 font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
main{max-width:1000px;margin:20px auto;background:var(--viz-surface);padding:20px 34px 18px;border-top:3px solid var(--viz-hero)}
header,nav,.graph-head,.links,.controls,#markers{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header,.graph-head{justify-content:space-between}
header{color:var(--muted);font-size:14px}
.brand{color:var(--viz-hero);font-weight:700;font-size:16px}
#subject{font-weight:650;color:var(--ink)}
h1{font-size:clamp(26px,3.2vw,34px);line-height:1.28;margin:13px 0 6px;letter-spacing:.01em}
p,h2{margin:0}
#resolution{font-size:17px;line-height:1.6}
section{border-top:1px solid var(--rule);margin-top:15px;padding-top:13px}
.graph-head{font-size:15px}
#now{text-align:right;font-weight:650;color:var(--viz-hero)}
#plot{position:relative;height:252px}
#trend,#marks{position:absolute;inset:0;width:100%;height:100%}
#marks{pointer-events:none;overflow:visible}
#marks text{font-size:13px;font-weight:600;paint-order:stroke;stroke:var(--viz-surface);stroke-width:4px;stroke-linejoin:round}
button{font:inherit;color:var(--viz-hero);background:transparent;border:1px solid var(--rule);
 border-radius:4px;padding:3px 9px;cursor:pointer}
button:hover,button[aria-pressed=true],button:focus-visible{background:var(--viz-tint);border-color:var(--viz-hero)}
.controls{justify-content:space-between;margin:3px 0 12px;font-size:13px;color:var(--muted)}
nav,#markers{gap:6px}
.readout{font-size:15px;color:var(--ink);font-weight:500}
#facts:empty{display:none}
#facts{margin-top:9px;display:grid;gap:6px}
#facts p{font-size:15px;padding:7px 12px;background:var(--viz-tint);border-left:2px solid var(--viz-hero)}
#facts .date{font-size:13px;color:var(--muted);margin-right:10px}
#sides{display:grid;grid-template-columns:1fr 1fr;gap:32px}
#sides.single{grid-template-columns:1fr}
h2{font-size:16px;color:var(--viz-hero);margin-bottom:4px}
#counter h2{color:var(--viz-bad)}
#sides p{font-size:16px;line-height:1.65;text-wrap:balance}
#bottom{display:grid;grid-template-columns:auto 1fr;gap:5px 17px;font-size:15px;align-items:baseline}
#bottom b{color:var(--viz-hero)}
footer{font-size:13px;color:var(--muted);border-top:1px solid var(--rule);margin-top:14px;padding-top:10px}
a{color:var(--viz-hero);text-decoration:underline;text-decoration-color:var(--rule);text-underline-offset:3px}
.links{font-size:13px;gap:4px 12px;margin-top:4px}
.shot-mode main{margin:0 auto}
.shot-mode .controls,.shot-mode nav,[hidden]{display:none!important}
@media(max-width:880px){main{padding:15px 22px}#sides{gap:20px}#plot{height:236px}.graph-head{gap:4px 10px}header{gap:5px 10px}#sides p,#resolution{font-size:15px}.controls{gap:6px}}
@media print{body,main{margin:0!important}main{break-inside:avoid;padding:10px 14px}.controls,nav{display:none!important}}
</style></head>
<body>
<main id="figure-root">
<header><div><span class="brand">雷系统</span>　<span id="subject"></span></div>
<div id="stamp"></div><nav><button id="theme">深色</button><button id="shot">纯图预览</button></nav></header>
<h1 id="headline"></h1><p id="resolution"></p>
<section><div class="graph-head"><b id="caption"></b><output id="now"></output></div>
<div id="plot"><div id="trend" role="img"></div><svg id="marks" aria-hidden="true"></svg></div>
<div class="controls"><div id="markers"></div><span id="position"></span></div>
<p id="summary" class="readout"></p><div id="facts"></div></section>
<section id="sides"></section>
<section id="bottom"></section>
<footer><p id="limit"></p><div class="links" id="sources"></div></footer>
</main>
<script>window.__DATA__=${data};</script>
<script>${code}
</script></body></html>`);
