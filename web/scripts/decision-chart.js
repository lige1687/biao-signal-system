// This is the same option builder used in the market observation view.
import { buildMarketTrendOption } from "../src/components/market-style/MarketTrendChart.tsx";
import { init, use } from "echarts/core";
import { LineChart } from "echarts/charts";
import { GridComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";

use([LineChart, GridComponent, SVGRenderer]);
const d = window.__DATA__;
const { id, points } = d.chart;
const fact = d.evidence[id];
const dates = points.map(p => p[0]);
const values = points.map(p => p[1]);
const last = dates.length - 1;
const hi = values.indexOf(Math.max(...values));
const lo = values.indexOf(Math.min(...values));
if (last < 1 || dates[last] !== fact.as_of || values[last] !== fact.value ||
    !values.every(Number.isFinite) || !dates.every((day,i) => /^\d{4}-\d\d-\d\d$/.test(day) && (!i || dates[i-1]<day))) {
  throw new Error("曲线和同批资料未对上。");
}
const $ = id => document.getElementById(id);
const add = (parent, tag, text) => {
  const node = document.createElement(tag);
  node.textContent = text;
  parent.append(node);
  return node;
};
const put = (key,s) => { $(key).textContent = s; };
const qs = new URLSearchParams(location.search);
const date = day => `${day.slice(0,4)}年${Number(day.slice(5,7))}月${Number(day.slice(8,10))}日`;
const md = day => day.slice(5).replace("-","/");
const format = n => n.toLocaleString("zh-CN", {minimumFractionDigits:fact.precision,maximumFractionDigits:fact.precision});
const displayDate = day => day.length === 10 ? date(day) : day;
const shot = () => document.body.classList.contains("shot-mode");
const dark = () => document.documentElement.dataset.theme === "dark";
const color = key => getComputedStyle(document.documentElement).getPropertyValue("--" + key).trim();
function setTheme(value) {
  document.documentElement.dataset.theme = value === "dark" ? "dark" : "light";
  put("theme", dark() ? "浅色" : "深色");
}
setTheme(qs.get("theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
document.body.classList.toggle("shot-mode", qs.get("shot") === "1");
document.title = d.subject + " · " + d.headline;
const purpose = d.purpose.split("，")[0].replace("定投新钱", "本期定投").replace("新钱是否投第一笔", "首笔投入");
put("subject", d.subject + "  ·  " + purpose);
put("stamp",date(d.checked_at.slice(0,10)) + " 核对");
put("headline",d.headline);
put("resolution",d.resolution);
const title = fact.label === "复权收盘价" ? "收盘价（按相同份额比较）" : fact.label;
put("caption",`近半年${title}  ·  ${fact.unit}`);
put("summary", id === "price"
  ? `近五个交易日${fact.change_five_sessions_pct >= 0 ? "上涨" : "下跌"}${Math.abs(fact.change_five_sessions_pct).toFixed(2)}%，${fact.from_high_pct === 0 ? "最新收盘处在半年最高位" : "仍比半年最高收盘低" + Math.abs(fact.from_high_pct).toFixed(2) + "%"}。`
  : fact.summary);
$("trend").setAttribute("aria-label",`${fact.label}，从${dates[0]}到${dates[last]}，末值${format(fact.value)}${fact.unit}`);

add($("sources"),"span","资料");
for (const [key,r] of Object.entries(d.evidence)) {
  if (key !== id) {
    const row = add($("facts"),"p","");
    const period = r.published ? displayDate(r.published) + " 发布" : displayDate(r.as_of);
    add(row, "span", period).className = "date";
    add(row,"span",(key === "industry" ? r.label + "　" : "") + r.summary);
  }
  const label = key === "price" ? r.source + " · " + r.label
    : r.source === "www.nasdaq.com" ? r.label + "原文" : r.source + " · " + r.label;
  const url = r.urls?.[0] || "";
  if (/^https:\/\/[a-z0-9.-]+\//i.test(url)) {
    const link = add($("sources"),"a",label);
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.title = [r.cross_check, r.as_of, r.limit].filter(Boolean).join("  ");
    const second = r.urls?.[1];
    if (key === "price" && /^https:\/\/(fred\.stlouisfed\.org|finance\.sina\.com\.cn)\//.test(second)) {
      const table=add($("sources"),"a", second.includes("stlouisfed.org") ? "联储收盘原表" : "份额折算记录");
      table.href=second;
      table.target="_blank";
      table.rel="noopener noreferrer";
    }
  } else add($("sources"), "span",label);
}
if (!d.readings.lead) $("sides").className = "single";
for (const [role,label] of [["lead","主要依据"],["counter","反方最担心什么"]]) {
  if (!d.readings[role]) continue;
  const block = add($("sides"),"div","");
  block.id = role;
  add(block,"h2",label);
  add(block,"p",d.readings[role].reason);
}
for (const [label,value] of [["其他选择的代价",d.alternative],["何时重新判断",d.recheck]]) {
  if (value) { add($("bottom"),"b",label);add($("bottom"),"p",value); }
}
put("limit",[d.assumption,d.limit,d.execution].filter(Boolean).join(" "));

const chart = init($("trend"),null,{renderer:"svg"});
const overlay = $("marks");
const NS = "http://www.w3.org/2000/svg";
function mark(tag, attrs, text) {
  const n = document.createElementNS(NS,tag);
  for (const [k,v] of Object.entries(attrs)) n.setAttribute(k,String(v));
  if (text) n.textContent = text;
  overlay.append(n);
}
const pixels = i => chart.convertToPixel({seriesIndex:0},[i,values[i]]);
let fixed = qs.get("focus") && !shot() ? dates.indexOf(qs.get("focus")) : -1;
let hover = -1;
const buttons = [];
function drawMarks() {
  const w=chart.getWidth(), h=chart.getHeight();
  overlay.setAttribute("viewBox",`0 0 ${w} ${h}`);
  overlay.replaceChildren();
  const ink = color("viz-hero");
  const point = (x,y,r,c) => mark("circle",{cx:x,cy:y,r,fill:c,stroke:color("viz-surface"),"stroke-width":1.4});
  const current = shot() ? -1 : (hover >= 0 ? hover : fixed);
  if (current >= 0) {
    const [x,y] = pixels(current);
    mark("line",{x1:x,x2:x,y1:26,y2:h-56,stroke:color("viz-focus"),"stroke-dasharray":"3 4"});
    point(x,y,5,color("viz-focus"));
  }
  for (const [i,top] of [[hi,true],[lo,false]]) {
    if (hi === lo && !top) continue;
    const [x,y]=pixels(i);
    const target=top?13:h-37;
    const tx=Math.max(133, Math.min(x,w-88));
    const s=md(dates[i]) + (top ? "  半年最高" : "  半年最低");
    mark("line",{x1:x,x2:x,y1:y,y2:top?target+7:target-14,stroke:ink,"stroke-dasharray":"2 2"});
    mark("text",{x:tx,y:target+3,fill:ink,"text-anchor":"middle"},s);
    point(x,y,3.5,ink);
  }
  point(...pixels(last),4.3,ink);
  const k=current<0?last:current;
  put("now",`${date(dates[k])}　${format(values[k])} ${fact.unit}`);
  for (const [b,i] of buttons) b.setAttribute("aria-pressed",String(fixed === i));
  put("position",fixed === -1 ? "沿曲线移动查看当日读数" : "已定位 " + dates[fixed] + "，再点一次取消");
}
function render() {
  window.__CHART_READY__ = false;
  chart.resize();
  const w = chart.getWidth();
  const hero = color("viz-hero");
  const opts = buildMarketTrendOption({dates, unit:fact.unit, precision:fact.precision,
    series:[{name:fact.label,values,color:hero}]});
  opts.tooltip = undefined;
  opts.dataZoom = [];
  opts.grid = {left:68,top:30,right:20,bottom:57};
  const count = w<780 ? 4 : 6;
  const visible = new Set(Array.from({length:count+1},(_,i)=>Math.round(i*last/count)));
  Object.assign(opts.xAxis.axisLabel,{
    interval:i=>visible.has(i),color:color("muted"),margin:36,
    formatter:(v,i)=>i===0||i===last?v:md(v),fontSize:12,
  });
  opts.xAxis.axisLine.lineStyle.color=color("rule");
  Object.assign(opts.yAxis,{name:"",splitNumber:4});
  opts.yAxis.axisLabel.color=color("muted");
  opts.yAxis.splitLine.lineStyle.color=color("viz-hairline");
  opts.series[0].lineStyle.width=2.5;
  opts.series[0].silent=true;
  chart.setOption(opts,true);
  drawMarks();
  window.__CHART_READY__ = true;
}
const used = new Set();
for (const [i,label] of [[hi,"最高"],[lo,"最低"],[last,"最近"]]) {
  if (used.has(i)) continue;
  used.add(i);
  const b = add($("markers"),"button",md(dates[i]) + " " + label);
  buttons.push([b,i]);
  b.onclick = () => {fixed = fixed === i ? -1 : i; hover=-1; drawMarks();};
}
$("plot").onpointermove = e => {
  if (shot()) return;
  const x = e.clientX - $("plot").getBoundingClientRect().left;
  const k = Math.round(chart.convertFromPixel({xAxisIndex:0},x));
  const index = Math.max(0,Math.min(last,k));
  if (Number.isFinite(index) && index !== hover) {hover=index;drawMarks();}
};
$("plot").onpointerleave=()=>{hover=-1;drawMarks();};
$("theme").onclick=()=>{setTheme(dark()?"light":"dark");render();};
function toggleShot(){document.body.classList.toggle("shot-mode");hover=-1;render();}
$("shot").onclick=toggleShot;
$("shot").title="按退出键返回交互图";
document.addEventListener("keydown", event => {
  if (event.key === "Escape") {
    if (shot()) toggleShot();
    else {fixed=-1;hover=-1;drawMarks();}
  }
});
$("figure-root").ondblclick=()=>{if (shot()) toggleShot();};
new ResizeObserver(render).observe($("plot"));
window.__CHART_AUDIT__=()=>{
  const checks=[];
  const opt=chart.getOption(), labels=$("trend").innerText || $("trend").textContent;
  if (opt.series.length!==1 || JSON.stringify(opt.series[0].data)!==JSON.stringify(values)) checks.push("原始数值对应失败");
  if (JSON.stringify(opt.xAxis[0].data)!==JSON.stringify(dates) || ![dates[0],dates[last]].every(day=>labels.includes(day))) checks.push("首尾交易日不全");
  if (!dates.every((_,i)=>pixels(i).every(Number.isFinite))) checks.push("存在断点");
  if (id==="price" && (fact.observations!==points.length || fact.high[1]!==values[hi] || fact.low[1]!==values[lo])) checks.push("高低点或交易日数不符");
  if (shot() && (getComputedStyle($("markers").parentElement).display!=="none" || !$("now").textContent.includes(format(fact.value)))) checks.push("静图读数不符");
  return {checks};
};
render();
