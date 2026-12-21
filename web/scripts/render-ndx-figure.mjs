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
  "cost", "purpose", "facts", "curves", "observations", "news", "examples", "notes", "comparison",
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
    <div class="top"><b id="mast">纳斯达克100</b><span id="time"></span></div>
    <h1 id="answer"></h1>
    <p id="why"></p>
    <div class="quote"><div><b id="level"></b><p id="swing"></p></div>
      <div id="close" class="plot" role="img" aria-label="纳斯达克100半年收盘走势"></div>
    </div>
  </header>
  <section id="lead">
    <div class="line"><h2>用股债利差估算股权风险溢价</h2><strong id="rank"></strong></div>
    <p id="formula"></p>
    <div id="spread" class="plot" role="img" aria-label="纳指一百股债差及其过去三年估算的上轨、均值、下轨"></div>
    <div class="line ribbon"><b id="where"></b><span id="dist"></span></div>
    <p id="basis"></p>
    <p id="test"></p>
  </section>
  <section class="rates">
    <article>
      <h2>扣除通胀补偿后的十年期美债利率</h2>
      <div class="num"><b id="actual"></b><span id="rmed"></span></div>
      <div id="real" class="plot mini" role="img" aria-label="美国十年实际利率半年走势"></div>
      <p id="rst"></p><p id="rwhy"></p>
    </article>
    <article>
      <h2>低评级企业债比美债多付多少利息？</h2>
      <div class="num"><b id="extra"></b><span id="cmed"></span></div>
      <div id="credit" class="plot mini" role="img" aria-label="低评级企业债和国债的利差半年走势"></div>
      <p id="cst"></p><p id="cwhy"></p>
    </article>
  </section>
  <section id="stories"><div class="line"><h2>哪些消息会影响判断？</h2><span>按美国当地发布日排列</span></div><div id="headlines"></div></section>
  <section id="then">
    <div class="line"><h2 id="history-title"></h2><span>只按当时的股债利差选取</span></div>
    <div id="examples"></div>
    <p id="pastnote"></p><p id="method"></p>
  </section>
  <section id="conclusion">
    <p id="cost"></p><p id="next"></p>
  </section>
  <footer><p id="sources"></p><p id="scope"></p></footer>
</main>
<script>window.__DATA__=${data};</script>
<script>${code}
</script></body></html>`);
