// Offline print composition. The user receives a single still, with no browser or running server.
import { build } from "esbuild";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL(".", import.meta.url));
const raw = readFileSync(0, "utf8");
if (!raw.length || raw.length > 300000) throw new Error("只接受单一公开图稿。");
const view = JSON.parse(raw);
const allowed = new Set([
  "day", "checked", "choice", "assumption", "execution", "answer", "recheck", "limit", "other",
  "cost", "purpose", "facts", "curves", "observations", "news", "examples", "notes", "comparison", "bands", "assessment",
]);
if (Object.keys(view).some(k => !allowed.has(k)) || !view.facts?.erp || !view.choice ||
    view.facts.erp.as_of !== view.day || view.observations.at(-1)[0] !== view.day) {
  throw new Error("未经核对的资料不能入图。");
}
const data = JSON.stringify(view).replaceAll("<", "\\u003c").replaceAll(">", "\\u003e")
  .replaceAll("&", "\\u0026").replaceAll("\u2028", "\\u2028").replaceAll("\u2029", "\\u2029");
const { outputFiles } = await build({
  entryPoints: ["ndx-figure.js"], absWorkingDir: root, bundle: true,
  target: "es2021", platform: "browser", define: { "process.env.NODE_ENV": '"production"' },
  write: false, minify: true, legalComments: "eof", format: "iife",
});
const code = outputFiles[0].text.replace(/<\/script/ig, "<\\/script");
const styles = readFileSync(new URL("ndx-figure.css", import.meta.url), "utf8");
process.stdout.write(`<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; connect-src 'none'">
<meta name="referrer" content="no-referrer">
<title>纳斯达克100 · 估值、宏观与近期事件</title>
<style>${styles}</style></head>
<body>
<main id="figure-root">
  <header>
    <div class="top"><b id="mast"></b><span id="time"></span></div>
    <div class="lead">
      <div>
        <h1 id="answer"></h1>
        <div id="assessment"><strong id="risk"></strong><b id="stress"></b></div>
        <p id="why"></p>
      </div>
      <div class="quote">
        <div class="line"><b id="level"></b><span id="swing"></span></div>
        <div id="close" class="plot" role="img" aria-label="纳斯达克100半年收盘走势"></div>
        <p id="back"></p>
      </div>
    </div>
    <div id="review"><p id="next"></p><p id="watch"></p></div>
  </header>
  <section id="read">
    <div class="line"><h2 id="joint-title">市场压力有多大？</h2><span id="window"></span></div>
    <p id="together"></p>
    <div id="matrix"></div>
    <p id="missing"></p>
  </section>
  <section id="value">
    <div class="line"><h2>纳指100 股债利差</h2><strong id="rank"></strong></div>
    <p id="formula"></p>
    <div id="spread" class="plot" role="img" aria-label="股债利差半年走势。上轨之上相对更有吸引力，下轨之下相对更贵"></div>
    <div class="line verdict"><b id="where"></b><span id="dist"></span></div>
    <p id="basis"></p>
  </section>
  <section id="stories">
    <div class="line"><h2>哪些消息影响这次判断？</h2><span>美国当地发布日</span></div>
    <div id="headlines"></div>
  </section>
  <section id="then">
    <div class="line"><h2>股债利差相近，后来怎么样？</h2><span id="history-note"></span></div>
    <p id="pastnote"></p>
    <div id="examples"></div>
    <p id="method"></p>
  </section>
  <aside><p id="cost"></p><p id="limit"></p></aside>
  <footer><p id="sources"></p><p id="scope"></p></footer>
</main>

<script>window.__DATA__=${data};</script>
<script>${code}
</script></body></html>`);
