// This file is bundled locally for a still. Text always comes from data or checked editorial copy.
import { buildMarketTrendOption } from "../src/components/market-style/MarketTrendChart.tsx";
import { usErpBands } from "../src/components/observation-library/usErpBands.ts";
import { init, use } from "echarts/core";
import { LineChart } from "echarts/charts";
import { GridComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";

use([LineChart, GridComponent, SVGRenderer]);
const d = window.__DATA__, {erp,price,real_rate:real,credit} = d.facts;
const $ = id => document.getElementById(id);
const puts = (id,text) => { $(id).textContent = text || ""; };
const add = (target,tag,text) => {
  const el=document.createElement(tag);
  if (text !== undefined) el.textContent=text;
  target.append(el); return el;
};
const compact = window.innerWidth <= 940;
const fmt = (x,n=2) => x.toLocaleString("en-US",{minimumFractionDigits:n,maximumFractionDigits:n}).replace("-", "−");
const sign = n => (n>0?"+":"")+fmt(n);
const md = day => Number(day.slice(5,7))+"月"+Number(day.slice(8))+"日";
const ymd = day => day.substring(0,4)+"年"+md(day);
const iso = ts => new Date(ts).toISOString().slice(0,10);
const doc = document.documentElement;
doc.dataset.theme=new URLSearchParams(location.search).get("theme") === "dark" ? "dark" : "light";
const color = key => getComputedStyle(doc).getPropertyValue("--"+key).trim();
const [hero,gold,blue,rail,muted,soft,grid,pin] = ["viz-hero","gold","price","rail","muted","inksoft","grid","pin"].map(color);
const ok = (v,msg) => {if(!v) throw new Error(msg);};
const same = (v,y) => Number.isFinite(v) && Number.isFinite(y) && Math.abs(v-y)<1e-9;
const percentOK = (x,y) => Number.isFinite(x) && Math.abs(x-y)<=0.00500001;
for(const key of ["price","erp","real_rate","credit"]){
  const row=d.facts[key], values=d.curves[key];
  ok(row.id===key && row.as_of===d.day && values.at(-1)[0]===d.day && same(row.value,values.at(-1)[1]) &&
    values.every(([day,v],i)=>Number.isFinite(v)&&iso(Date.parse(day))===day&&(!i||day>values[i-1][0])),
    "日期或最新读数不一致");
}
const q = d.curves.price;
const high=q.reduce((a,b)=>a[1]>=b[1]?a:b);
ok(price.observations===q.length && q[0][0]===price.start &&
   high[0]===price.high[0] && high[1]===price.high[1] &&
   percentOK((price.value/q.at(-6)[1]-1)*100,price.change_five_sessions_pct) &&
   percentOK((price.value/high[1]-1)*100,price.from_high_pct),"价格走势与摘要未对应");
const bandRows = usErpBands(d.observations.map(([date,pe,rate])=>{
  ok(Number.isFinite(pe)&&pe>0&&Number.isFinite(rate),"无效估值");
  return {date,value:100/pe-rate};
}));
const end = bandRows.at(-1);
const sample=bandRows.slice(-d.curves.erp.length);
ok(["value","upper","middle","lower","n"].every(key=>same(erp[key],end[key])) &&
   sample.every((r,i)=>r.date===d.curves.erp[i][0] && same(r.value,d.curves.erp[i][1])
     && [r.upper,r.middle,r.lower].every(Number.isFinite)) &&
   same(erp.earnings,100/erp.pe) && same(erp.earnings-erp.nominal,erp.value) &&
   same(erp.upper-erp.value,erp.to_upper) && same(erp.value-erp.lower,erp.from_lower),
   "系统轨道、利差与当前值未对应");
const prior=bandRows.slice(-end.n-1,-1);
ok(prior[0].date===erp.start && prior.filter(r=>r.value<=end.value).length===erp.le &&
   percentOK(100*erp.le/erp.n,erp.at_or_below_pct),"三年记录数与历史比例未对应");
const shortDate = day => day.slice(5).replace("-","/");
const baseline = d.purpose==="context";
puts("mast",baseline ? "纳斯达克100  ·  估值与利率" : "纳斯达克100  ·  投资观察");
puts("time","美股收盘  "+ymd(d.day)+"　｜　北京时间 "+md(d.checked.slice(0,10))+" "+d.checked.slice(11)+" 核对");
puts("answer",d.choice);
puts("why",d.answer);
puts("level",`纳指100　${fmt(price.value)} 点`);
puts("swing",`近五个交易日  ${sign(price.change_five_sessions_pct)}%\n较${md(high[0])}的半年最高收盘  ${sign(price.from_high_pct)}%`);
puts("rank",`此前三年，${fmt(100*(erp.n-erp.le)/erp.n,1)}% 的可比日高于当前`);
puts("formula",`市盈率 ${fmt(erp.pe)} 倍。每 100 元股价对应过去一年 ${fmt(erp.earnings)} 元盈利，折合 ${fmt(erp.earnings)}%，${erp.value<0?"低于":erp.value>0?"高于":"等于"}十年期美债年利率 ${fmt(erp.nominal)}%。`);
const dist=(label,value)=>Math.abs(value)<.005 ? "约等于"+label : `${value<0?"低于":"高于"}${label} ${fmt(Math.abs(value))} 个百分点`;
puts("where",`当前股债利差　${sign(erp.value)} 个百分点`);
puts("dist",dist("上轨",-erp.to_upper)+"　·　"+dist("下轨",erp.from_lower));
const [at,firstPE,firstRate] = d.observations.at(-sample.length);
const earningsChange=erp.earnings-100/firstPE, rateChange=erp.nominal-firstRate;
const moved=x=>Math.abs(x)<.005 ? "基本不变" : (x>0?"上升 ":"下降 ")+fmt(Math.abs(x))+" 个百分点";
puts("basis",`${md(at)}以来，盈利占股价的比例${moved(earningsChange)}，美债利率${moved(rateChange)}。${d.notes.erp||""}`);
if(erp.alternate){
  const change=erp.alternate;
  ok(same(100/change.pe-erp.nominal,change.gap),"另一种估值未核对");
  const delta=Math.abs(erp.value-change.gap);
  const more = Number(delta.toFixed(2))>Number(Math.abs(erp.to_upper).toFixed(2)) && erp.to_upper>0;
  puts("test",`换用 ${change.source} 的 ${fmt(change.pe)} 倍，利差为 ${sign(change.gap)} 个百分点。两家相差 ${fmt(delta)} 个百分点${more?"，比到上轨的距离还大。":"，不能混用上下轨。"}`);
}
for(const [key,obj,read,mid,rank,why] of [
  ["real_rate",real,"actual","rmed","rst","rwhy"],["credit",credit,"extra","cmed","cst","cwhy"]]){
  const w=obj.windows["3"], ten=obj.windows["10"];
  const unit=obj.unit;
  for (const x of [w,ten]) ok(percentOK(x.le/x.n*100,x.at_or_below_pct),"历史日数不符");
  puts(read,fmt(obj.value)); add($(read),"small",unit);
  puts(mid,`虚线为近三年中位数 ${fmt(w.median)}${unit}`);
  puts(rank,`高于当前的记录　近三年 ${fmt(100*(w.n-w.le)/w.n,1)}%　近十年 ${fmt(100*(ten.n-ten.le)/ten.n,1)}%`);
  puts(why,d.notes[key]);
}
if(!d.news.length) puts("headlines","近期原件未核齐，无法判断有没有影响这次选择的新消息。");
for(const item of [...d.news].sort((a,b)=>a.published.localeCompare(b.published))){
  const row=add($("headlines"),"div");row.className="story";
  add(row,"time",item.published.slice(0,4)===d.day.slice(0,4)?md(item.published):item.published);
  add(row,"div",item.summary);
  add(row,"em",item.impact);
}
puts("history-title","股债利差最接近的日子，后来怎么样？");
const hasNews=d.examples.some(ex=>ex.later);
if(hasNews) $("examples").classList.add("with-next");
function tableRow(cells,drawdown) {
  const el=add($("examples"),"div");el.className="event";
  cells.forEach(text=>add(el,"span",text));
  if (drawdown !== undefined) {
    ok(Number.isFinite(drawdown) && drawdown<=0 && drawdown>=-100,"期间回落未核实");
    add(el.lastElementChild,"small","最多回落 "+fmt(Math.abs(drawdown))+"%");
  }
}
tableRow(["参考日","股债利差","实际利率","当时已知",...(hasNews?["后来才公布"]:[]),"63个交易日涨跌"]);
for(const ex of [...d.examples].sort((a,b)=>a.day.localeCompare(b.day))){
  ok(same(100/ex.pe-ex.nominal,ex.gap) && percentOK(100*(ex.end_close/ex.start_close-1),ex.change) &&
    ex.day<ex.through && ex.through<d.day && (!ex.published||ex.published<=ex.day),"历史举例与日期不符");
  ok(!ex.later||(ex.later>ex.day&&ex.later<=ex.through),"后来的消息日期不符");
  tableRow([ex.day,sign(ex.gap),fmt(ex.real)+"%",ex.summary?
    shortDate(ex.published)+" "+ex.summary:`十年期美债 ${fmt(ex.nominal)}%`,
    ...(hasNews?[ex.later ? (ex.later.slice(0,4)!==ex.day.slice(0,4)?"次年":"")+shortDate(ex.later)+" "+ex.update:"未核实"]:[]),sign(ex.change)+"%"],ex.max_drawdown);
}
const comp=d.comparison;
const extent=comp?.n?`在 ${comp.n} 个备选日里，实际利率最高 ${fmt(comp.high)}%${comp.high<real.value?"，低于这次的 "+fmt(real.value)+"%。":"。"}`:"";
puts("pastnote",extent+(d.notes.history||""));
puts("method",`${d.observations[0][0]} 起，排除最近一年，间隔至少 183 天。利差以百分点计。回落从期间收盘高点算。同期消息不能证明涨跌原因。`);
if(!d.examples.length) puts("then","早期的收盘或利率资料不齐，本次不列历史涨跌。");
function labeled(id,key,text) {
  if(!text) return;
  add($(id),"b",key);
  $(id).append(document.createTextNode(text));
}
labeled("cost",baseline?"不同看法":"反面证据",d.other);
labeled("next","下次复查",d.recheck);
const creditFoot = credit.windows["10"].start<credit.windows["3"].start ? "十年信用数据含早期本机存档。" : "";
puts("sources",`来源　纳斯达克、蛋卷估值存档、美国财政部、圣路易斯联储和公告选摘。${creditFoot}指数未计分红、汇率和费用。`);
puts("scope",`口径　按估值记录生成前的最近收盘配对，缺日不补值。轨道为此前三年均值加减两倍标准差，本次 ${erp.n} 个可比日。利差不代表未来回报。${d.assumption}${d.execution}`);

// All four plots share the same six-calendar-month span. Real dates, no interpolated observations.
const svgNS="http://www.w3.org/2000/svg";
function svg(root,tag,attrs,text){
  const el=document.createElementNS(svgNS,tag);
  for(const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
  if(text!==undefined) el.textContent=text;
  root.append(el);return el;
}
const checks=[];
const log={};
function line(id,series,axis){
  const wide=id==="spread", stock=id==="close", little=!stock&&!wide;
  const holder=$(id), w=holder.clientWidth,h=holder.clientHeight;
  const mount=add(holder,"div");
  const chart=init(mount,null,{renderer:"svg",width:w,height:h});
  const start=Date.parse(price.start),stop=Date.parse(d.day);
  const dates=Array.from({length:1+Math.round((stop-start)/86400000)},(_,i)=>iso(start+i*86400000));
  const lines=series.map(row=>{
    const byDay=new Map(row.points);
    return {...row,values:dates.map(day=>byDay.get(day)??null)};
  });
  const values=series.flatMap(s=>s.points.map(p=>p[1]));
  const min=Math.min(...values),max=Math.max(...values);
  const target=(max-min)/(wide?4.5:2.8);
  const f=10**Math.floor(Math.log10(target||1));
  const step=([1,1.5,2,2.5,3,4,5,6,8,10].find(n=>n*f>=target) || 10)*f;
  const low=Math.floor((min-step*.05)/step)*step;
  const top=Math.ceil((max+step*.05)/step)*step;
  const opts=buildMarketTrendOption({dates,unit:axis,precision:stock?0:2,series:lines});
  opts.tooltip=undefined;opts.dataZoom=[];opts.legend=undefined;
  opts.grid={left:stock?62:little?48:61,right:wide?(compact?123:150):10,top:wide?17:11,bottom:wide?36:27};
  const ticks=wide ? (compact?5:6) : (w>405?3:2);
  const indices=new Set(Array.from({length:ticks+1},(_,i)=>{
    if (!i || i===ticks || 6%ticks) return Math.round(i*(dates.length-1)/ticks);
    const t=new Date(stop);
    const month=t.getUTCMonth()-6+(6/ticks)*i, day=t.getUTCDate();
    t.setUTCMonth(month,1);
    t.setUTCDate(Math.min(day,new Date(Date.UTC(t.getUTCFullYear(),t.getUTCMonth()+1,0)).getUTCDate()));
    return Math.round((t.getTime()-start)/86400000);
  }));
  Object.assign(opts.xAxis.axisLabel,{interval:i=>indices.has(i),fontSize:wide?15:13,
    color:muted,margin:wide?13:8,formatter:day=>wide?md(day):shortDate(day)});
  opts.xAxis.axisLine.lineStyle.color=grid;
  Object.assign(opts.yAxis,{name:"",min:low,max:top,interval:step});
  opts.yAxis.axisLabel={margin:9,fontSize:wide?15:13,color:muted,
    formatter:n=>fmt(Math.abs(n)<1e-8?0:n,stock?0:same(step*10,Math.round(step*10))?1:2)+(axis==="%"?"%":"")};
  opts.yAxis.splitLine.lineStyle.color=grid;
  opts.series.forEach((s,i)=>{
    const item=series[i];
    s.connectNulls=true; s.silent=true; s.smooth=false;
    s.lineStyle={width:item.width||2.5,type:item.type||"solid",color:item.color,cap:"round",join:"round"};
    s.z=item.z||3;
  });
  chart.setOption(opts,true);
  const marks=svg(holder,"svg",{width:w,height:h,viewBox:`0 0 ${w} ${h}`,class:"labels","aria-hidden":"true"});
  const mapped = (day,value)=>chart.convertToPixel({xAxisIndex:0,yAxisIndex:0},[day,value]);
  const last=mapped(d.day,series[0].points.at(-1)[1]);
  const point=(pos,col,r)=>svg(marks,"circle",{cx:pos[0],cy:pos[1],r,fill:col,stroke:pin,"stroke-width":2});
  point(last,series[0].color,wide?5.5:4.3);
  if(stock)point(mapped(...high),series[0].color,3.5);
  if(wide){
    // Keep optional extrema outside every trace. A date already labelled as current needs no tag.
    const history=series[0].points;
    for(const dir of [-1,1]){
      const peak=history.reduce((a,b)=>dir*a[1]<dir*b[1]?a:b);
      if(peak[0]===d.day || !same(peak[1],dir<0?max:min)) continue;
      const [x,y]=mapped(...peak);
      const right=x<(last[0]+opts.grid.left)/2;
      const labelY=y+dir*18;
      if(labelY<10||labelY>h-37) continue;
      point([x,y],hero,4.6);
      svg(marks,"text",{x:x+(right?8:-8),y:labelY+5,"text-anchor":right?"start":"end",
        fill:hero,stroke:pin,"stroke-width":4,"paint-order":"stroke","font-weight":610,
        "font-size":14},md(peak[0])+"  "+sign(peak[1]));
    }
    const labels=series.map((line,i)=>{
      const [x,y]=mapped(...line.points.at(-1));
      return {name:line.name,y,x,col:i===0?hero:soft,now:i===0,value:line.points.at(-1)[1]};
    }).sort((a,b)=>a.y-b.y);
    let at=-20;
    for(const lab of labels) {lab.row=Math.max(lab.y,at+29);at=lab.row;}
    at=h-14;
    for(const lab of [...labels].reverse()){lab.row=Math.min(lab.row,at);at=lab.row-29;}
    for(const lab of labels){
      const {row,x,y,name,value,col,now}=lab;
      svg(marks,"path",{d:`M${x+6},${y} l5,0 L${x+24},${row} h5`,fill:"none",stroke:now?hero:rail,"stroke-width":1.4});
      svg(marks,"text",{x:x+34,y:row+5.5,fill:col,"font-size":compact?15:17,"font-weight":now?730:530},name);
      svg(marks,"text",{x:w-3,y:row+5.5,fill:col,"font-size":compact?15:17,"font-weight":now?730:550,"text-anchor":"end"},sign(value));
    }
  }
  const labels=[...mount.querySelectorAll("svg text")].map(n=>n.textContent);
  const present=wide?md:shortDate;
  if (![dates.at(-1),dates[0]].every(x=>labels.includes(present(x)))) checks.push(id+"首尾日期不全");
  for (const s of series) for (const [day,v] of s.points) {
    const [x,y]=mapped(day,v);
    if(![x,y].every(Number.isFinite)||x<0||x>w||y<0||y>h||!dates.includes(day)) checks.push(id+"点位越界");
  }
  log[id]={from:dates[0],through:dates.at(-1),n:series[0].points.length,low,top,labels,step};
}
line("close",[{name:"指数收盘",color:blue,points:q,width:2.5}],"点");
line("spread",[
  {name:"当前",points:d.curves.erp,color:hero,width:3.6,z:8},
  ...[["upper","上轨"],["middle","均值"],["lower","下轨"]].map(([k,name])=>({
    name,points:sample.map(row=>[row.date,row[k]]),color:rail,type:k==="middle"?"dotted":"dashed",width:1.9,
  })),
],"个百分点");
for(const [id,k,obj,col] of [["real","real_rate",real,gold],["credit","credit",credit,blue]]){
  line(id,[{name:obj.label,points:d.curves[k],color:col,width:2.6,z:5},
    {name:"近三年中位数",color:rail,width:1.6,type:"dashed",
      points:[price.start,d.day].map(day=>[day,obj.windows["3"].median])}],obj.unit);
}
window.__CHART_AUDIT__ = () => {
  const findings=[...new Set(checks)];
  if(document.documentElement.scrollWidth>window.innerWidth+1) findings.push("图宽超出纸面");
  for(const plot of document.querySelectorAll(".plot")){
    const r=plot.getBoundingClientRect();
    for(const text of plot.querySelectorAll("svg text")){
      const b=text.getBoundingClientRect();
      if(b.left<r.left-1||b.right>r.right+1||b.top<r.top-1||b.bottom>r.bottom+1) findings.push("读数裁切");
    }
  }
  return {checks:findings,plots:log};
};
window.__CHART_READY__=true;
