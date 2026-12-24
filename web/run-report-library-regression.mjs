import assert from "node:assert/strict";
import { marked } from "marked";
import { patchReportLibraryParams, reportLibrarySearch, reportLinkVisitor } from "./src/pages/reportLibraryUrl.ts";

const current = new URLSearchParams("cat=%E5%AE%BD%E5%BA%A6%E6%8B%A9%E6%97%B6&verdict=falsified&q=RS26&prompts=show&report=old.md");
const href = reportLibrarySearch(current, "docs/experiments/RS26 背离度.md");
const selected = new URL(`https://example.test/library${href}`);
assert.equal(selected.pathname, "/library");
assert.equal(selected.searchParams.get("report"), "docs/experiments/RS26 背离度.md");
assert.equal(selected.searchParams.get("q"), "RS26");
assert.equal(selected.searchParams.get("cat"), "宽度择时");
assert.equal(selected.searchParams.get("verdict"), "falsified");
assert.equal(selected.searchParams.get("prompts"), "show");

const filtered = patchReportLibraryParams(current, "q", "新词");
assert.equal(filtered.get("report"), "old.md");
assert.equal(filtered.get("q"), "新词");
const backToList = patchReportLibraryParams(filtered, "report", null);
assert.equal(backToList.get("report"), null);
assert.equal(backToList.get("q"), "新词");
assert.equal(current.get("report"), "old.md", "URL edits must not mutate the current location");

const visit = reportLinkVisitor(current, "docs/experiments/original.md", [
  { name: "docs/experiments/next.md" },
  { name: "docs/experiments/原表 复算.md" },
  { name: "docs/other/missing.md" },
]);
const nested = marked.parse("[原表](./next.md)\n\n**[对照](%E5%8E%9F%E8%A1%A8%20%E5%A4%8D%E7%AE%97.md)**", {
  async: false, walkTokens: visit,
});
const links = [...nested.matchAll(/href="([^"]+)"/g)].map(m =>
  new URL(m[1].replaceAll("&amp;", "&"), "https://example.test/library").searchParams
);
assert.deepEqual(links.map(p => p.get("report")), ["docs/experiments/next.md", "docs/experiments/原表 复算.md"]);
assert.ok(links.every(p => p.get("q") === "RS26" && p.get("prompts") === "show"));
for (const url of ["https://example.org/next.md", "//example.org/next.md", "missing.md",
  "%2e%2e%2fnext.md", "next.md?test=1", "bad%1.md", "../other/missing.md",
  "/library?report=docs%2Fexperiments%2Fnext.md", "fig.png", "#table", "next.md%23heading"]) {
  const token = { type: "link", href: url };
  visit(token);
  assert.equal(token.href, url, url);
}
const image = { type: "image", href: "next.md" };
visit(image);
assert.equal(image.href, "next.md");
assert.equal(current.get("report"), "old.md");

const delayed = { type: "link", href: "volatility-forecast-evidence-2026-12-24.md" };
reportLinkVisitor(current, "docs/experiments/old.md", undefined)(delayed);
assert.equal(new URLSearchParams(delayed.href).get("report"), "docs/experiments/volatility-forecast-evidence-2026-12-24.md");
const wrong = { type: "link", href: "../volatility-forecast-evidence-2026-12-24.md" };
reportLinkVisitor(current, "docs/experiments/old.md", undefined)(wrong);
assert.equal(wrong.href, "../volatility-forecast-evidence-2026-12-24.md");
console.log("report library URL regression passed");
