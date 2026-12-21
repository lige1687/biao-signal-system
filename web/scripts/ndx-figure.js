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
const baseline = d.purpose==="context", reading = d.assessment || {};
const svgNS="http://www.w3.org/2000/svg";
function svg(root,tag,attrs,text){
  const el=document.createElementNS(svgNS,tag);
  for(const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
  if(text!==undefined) el.textContent=text;
  root.append(el);return el;
}
function labeled(id,key,text) {
  if(!text) return;
  add($(id),"b",key);
  $(id).append(document.createTextNode(text));
}
puts("mast","纳斯达克100　/　"+(baseline?"市场观察":d.purpose==="plan"?"定投观察":"投资观察"));
puts("time","美股 "+ymd(d.day)+" 收盘　·　北京时间 "+md(d.checked.slice(0,10))+" "+d.checked.slice(11)+" 核对");
puts("answer",d.choice);
puts("level",fmt(price.value)+" 点");
puts("swing","近五个交易日 "+sign(price.change_five_sessions_pct)+"%");
puts("back","较"+md(high[0])+"的半年最高收盘 "+sign(price.from_high_pct)+"%");
puts("why",d.answer);
const reviewed=!!reading.together;
$("assessment").hidden=!reviewed;
if(reviewed) {
  ok(["risk","stress","together","watch"].every(k=>typeof reading[k]==="string" && reading[k].trim())
    && ["fear","breadth","credit","real_rate"].every(k=>d.bands?.[k] && d.facts[k]?.as_of===d.day),
    "综合说明必须核清同日资料");
  for(const k of ["risk","stress","together"])puts(k,reading[k]);
  if(!/偏高|很高|较高|加剧|高风险|偏大|较大/.test(reading.risk)) $("risk").style.color=soft;
  labeled("watch","如果恶化",reading.watch);
} else {
  puts("joint-title","美股大盘与利率");
  puts("missing","这次只列已核的分项，无法判断整体风险程度。");
}
labeled("next",baseline?"下次核对":d.purpose==="plan"&&/多投|加买|加码/.test(d.recheck)?"何时加买":"何时重看",d.recheck);
$("review").hidden=!$("review").textContent.trim();
puts("window",md(q.at(-6)[0])+" 至 "+md(d.day)+"　·　带下划线的是当前区间，仅供观察");
const days=q.slice(-6).map(row=>row[0]);
function trace(parent,values,stroke,label,limits){
  const historic=!!limits;
  const w=historic?256:90,h=historic?58:36,r=historic?4:6;
  const series=values.filter(Number.isFinite);
  const [low,high]=limits||[Math.min(...series),Math.max(...series)];
  const x=i=>r+i*(w-2*r)/(values.length-1), y=v=>high>low?h-r-(h-2*r)*(v-low)/(high-low):h/2;
  const el=svg(parent,"svg",{viewBox:"0 0 "+w+" "+h,preserveAspectRatio:"none",role:"img","aria-label":label});
  if(historic) svg(el,"line",{x1:r,x2:w-r,y1:y(0),y2:y(0),stroke:rail,"stroke-dasharray":"4 4"});
  let start=true;
  const points=[];
  values.forEach((v,i)=>{
    if(!Number.isFinite(v)) {start=true;return;}
    points.push((start?"M":"L")+x(i)+","+y(v));start=false;
  });
  svg(el,"path",{d:points.join(" "),fill:"none",stroke,"stroke-width":historic?2:2.4,
      "vector-effect":"non-scaling-stroke","stroke-linecap":"round","stroke-linejoin":"round"});
  values.forEach((v,i)=>{
    if(!Number.isFinite(v)||(historic&&i!==values.length-1))return;
    svg(el,"circle",{cx:x(i),cy:y(v),r:i===values.length-1?3.8:2.3,fill:stroke});
  });
}
function metric(key,label,help,insight){
  const row=d.facts[key], scale=d.bands?.[key];
  if(!row || !scale) {
    const note=add($("matrix"),"p",label+"未核齐，没有参与判断。");
    note.className="absent";
    return;
  }
  const {low,high,index,labels}=scale, v=row.value, pct=row.unit==="%"?"%":"";
  const broad=key==="breadth";
  const bucket=(v<low||(!broad&&v===low))?0:(v>high||(!broad&&v===high))?2:1;
  ok(low<high&&index===bucket&&labels.length===3&&row.as_of===d.day&&row.id===key,"观察区间与本期读数不符");
  const values=row.window||d.curves[key], map=new Map(values);
  const weekly=days.map(day=>map.get(day)??null);
  ok(same(weekly.at(-1),v),"读数与简图不一致");
  if(row.window){
    ok(row.window.length===6 && row.window.every(([day,val,n,count],i)=>day===days[i] && Number.isFinite(val) &&
       (broad?Number.isInteger(n)&&Number.isInteger(count)&&count>0&&n>=0&&n<=count&&Math.abs(100*n/count-val)<=.000050001:val>0)),
      "大盘观察日期或数量不符");
    if(broad) ok(row.above===row.window.at(-1)[2]&&row.eligible===row.window.at(-1)[3],"股票数量不一致");
  }
  const tone=["good","mid","bad"][broad?2-index:index];
  const holder=add($("matrix"),"div");holder.className="metric meter-"+tone;
  const name=add(holder,"div");
  add(name,"h3",label);
  add(name,"small",help);
  const series=add(holder,"div");series.className="series";
  const fx=value=>Number.isFinite(value)?fmt(value,broad?1:2)+pct:"缺数";
  add(series,"span",fx(weekly[0]));
  trace(series,weekly,[hero,blue,gold][broad?2-index:index],label+"近一周逐日变化");
  add(series,"b",fx(v));
  const bins=add(holder,"div");bins.className="scale";
  const cuts=[(broad?"<":"≤")+low+pct,low+"–"+high+pct,(broad?">":"≥")+high+pct];
  labels.forEach((s,i)=>{
    const at=add(bins,"span",s);add(at,"i",cuts[i]);
    if(i===index) at.className="chosen";
  });
  add(holder,"div",insight).className="annotation";
}
for (const obj of [real,credit]){
  for(const x of [obj.windows["3"],obj.windows["10"]]) ok(percentOK(x.le/x.n*100,x.at_or_below_pct),"历史日数不符");
}
const breadth=d.facts.breadth;
function fearContext(){
  const rows=d.facts.fear?.window;
  if(!rows)return "";
  const max=rows.reduce((a,b)=>a[1]>=b[1]?a:b);
  return (max[0]!==d.day?md(max[0])+" 曾到 "+fmt(max[1])+"。\n":"")+(d.notes.fear||"");
}
function breadthContext(){
  if(!breadth)return "";
  const first=breadth.window[0];
  return (first[3]===breadth.eligible?"从 "+first[2]+" 只到 "+breadth.above+" 只。":"本次 "+breadth.above+" 只站上。")+"\n"+(d.notes.breadth||"");
}
const ten=real.windows["10"];
const historicFraction=100*(ten.n-ten.le)/ten.n;
const rarity=historicFraction>0&&historicFraction<.05?"不足 0.1":fmt(historicFraction,Number.isInteger(historicFraction)?0:1);
const sampleText=breadth?"标普样本中 "+breadth.eligible+" 只可核算":"标普样本";
metric("fear","美股预期波动","未来一个月的波动预期 · 点",fearContext());
metric("credit","低评级企业多付的利息","与美债相比 · 百分点",
  "十年中间值 "+fmt(credit.windows["10"].median)+"。\n"+(d.notes.credit||""));
metric("breadth","站上50日均价的股票",sampleText,breadthContext());
metric("real_rate","十年期美债实际利率","扣除通胀影响后的利率",
  "近十年 "+rarity+"% 的日子更高。\n"+(d.notes.real_rate||""));

puts("rank", "过去三年 "+erp.n+" 个可比日中，"+fmt(100*(erp.n-erp.le)/erp.n,1)+"% 比现在更高");
const relation=erp.value<0?"低于":erp.value>0?"高于":"等于";
puts("formula","过去一年，盈利占股价 "+fmt(erp.earnings)+"%，"+relation+"十年期美债利率 "+fmt(erp.nominal)+"%。前者减后者，越高代表股票相对越划算。");
const near=value=>Math.abs(value)<.005;
const upper=near(erp.to_upper)?"约在上轨":erp.to_upper>0?"离上轨还差 "+fmt(erp.to_upper):"高出上轨 "+fmt(-erp.to_upper);
const lower=near(erp.from_lower)?"约在下轨":erp.from_lower>0?"高于下轨 "+fmt(erp.from_lower):"低于下轨 "+fmt(-erp.from_lower);
const upperSide=erp.to_upper<0, lowerSide=erp.from_lower<0;
const inside=near(erp.to_upper)?"就在上轨附近":near(erp.from_lower)?"就在下轨附近":upperSide?"已进入相对机会区":lowerSide?"已进入相对风险区":
  erp.value>=erp.middle?"未进入相对机会区":"未进入相对风险区";
const recent=sample.filter(r=>days.includes(r.date)&&r.date!==d.day);
const previous=recent.filter(r=>r.value>r.upper||r.value<r.lower).at(-1);
const returned=previous&&!upperSide&&!lowerSide&&!near(erp.to_upper)&&!near(erp.from_lower);
puts("where",returned?"已从"+(previous.value>previous.upper?"机会":"风险")+"区回到两轨之间":inside);
puts("dist",upper+(near(erp.to_upper)?"":" 个百分点")+"　·　"+lower+(near(erp.from_lower)?"":" 个百分点"));
if(lowerSide) $("where").style.color=gold;
let caution="";
if(erp.alternate){
  const change=erp.alternate;
  ok(same(100/change.pe-erp.nominal,change.gap),"另一种估值未核对");
  const delta=Math.abs(erp.value-change.gap);
  const nearUpper=Math.abs(erp.to_upper)<=Math.abs(erp.from_lower);
  const more=delta>Math.abs(nearUpper?erp.to_upper:erp.from_lower);
  caution=more?"离"+(nearUpper?"上轨":"下轨")+"这点距离，小于不同估算之间的差异。":"估值有误差，接近边界时要谨慎。";
}
puts("basis",(d.notes.erp||"")+caution);
if(!d.news.length) puts("headlines","近期原件未核齐，无法判断有没有影响这次选择的新消息。");
for(const item of [...d.news].sort((a,b)=>a.published.localeCompare(b.published))){
  const row=add($("headlines"),"div");row.className="story";
  add(row,"time",item.published.slice(0,4)===d.day.slice(0,4)?md(item.published):item.published);
  add(row,"div",item.summary);
  add(row,"em",item.impact);
}
const comp=d.comparison;
const extent=comp?.n?"过去可比的 "+comp.n+" 天里，实际利率最高 "+fmt(comp.high)+"%"+(comp.high<real.value?"，低于这次的 "+fmt(real.value)+"%。":"。"):"";
puts("pastnote",extent+(d.notes.history||""));
puts("history-note","只按股债利差选取　·　往后看 63 个交易日");
const examples=[...d.examples].sort((a,b)=>a.day.localeCompare(b.day));
const paths=examples.map(ex=>ex.path?.map(v=>100*(v[1]/ex.start_close-1))||[]);
const limits=[Math.min(0,...paths.flat()),Math.max(0,...paths.flat())];
for (const [i,ex] of examples.entries()){
  ok(same(100/ex.pe-ex.nominal,ex.gap) && percentOK(100*(ex.end_close/ex.start_close-1),ex.change) &&
    ex.day<ex.through && ex.through<d.day && (!ex.published||ex.published<=ex.day),"历史举例与日期不符");
  ok(!ex.later||(ex.later>ex.day&&ex.later<=ex.through),"后来的消息日期不符");
  ok(Number.isFinite(ex.max_drawdown)&&ex.max_drawdown<=0&&ex.max_drawdown>=-100,"期间回落未核实");
  const el=add($("examples"),"article");el.className="event";
  const head=add(el,"div");head.className="line";
  add(head,"h3",ymd(ex.day));
  add(head,"span","股债差 "+sign(ex.gap)+"　实际利率 "+fmt(ex.real)+"%");
  const line=add(el,"div");line.className="history";
  if(ex.path){
    let peak=0,fall=0;
    ok(ex.path.length===64&&ex.day===ex.path[0][0]&&ex.through===ex.path.at(-1)[0]&&
       ex.start_close===ex.path[0][1]&&ex.end_close===ex.path.at(-1)[1],"历史走势与首尾价格未对应");
    for (const [j,[day,value]] of ex.path.entries()){
      ok(Number.isFinite(value)&&value>0&&(!j||day>ex.path[j-1][0]),"历史价格或日期异常");
      peak=Math.max(peak,value);fall=Math.min(fall,100*(value/peak-1));
    }
    ok(percentOK(ex.max_drawdown,fall),"历史路径与最大跌幅不符");
    trace(line,paths[i],blue,"自"+ex.day+"至"+ex.through+"纳指100相对起点涨跌",limits);
  }
  add(line,"div","区间涨跌 "+sign(ex.change)+"%\n最多回落 "+fmt(Math.abs(ex.max_drawdown))+"%");
  function event(key,text){
    const p=add(el,"p");
    add(p,"b",key);p.append(document.createTextNode(text));
  }
  event("当时",ex.summary?md(ex.published)+" "+ex.summary:"十年期美债利率 "+fmt(ex.nominal)+"%");
  if(ex.later) event("后来",(ex.later.slice(0,4)!==ex.day.slice(0,4)?"次年":"")+md(ex.later)+" "+ex.update);
}
const matchRule=examples.length>1?"案例相隔至少 183 天。":"";
const guide=paths.some(p=>p.length)?"虚线是起点，":"";
puts("method",d.observations[0][0]+" 起，排除最近一年。"+matchRule+guide+"回落从期间高点算。同期消息不能证明涨跌原因。");
if(!d.examples.length) puts("then","早期收盘或利率资料不齐，本次不列历史涨跌。");
labeled("cost",baseline?"不同看法":"反方提醒",d.other);
labeled("limit","适用范围",[d.limit,d.assumption,d.execution].filter(Boolean).join(""));
const sources=["纳斯达克","蛋卷估值存档","美国财政部","圣路易斯联储"];
if(d.facts.fear)sources.push("芝加哥期权交易所");
if(breadth)sources.push("雷系统标普样本");
if(d.news.length)sources.push("公告原文");
puts("sources","来源　"+sources.join("、")+"。");
const hasGaps=q.some(([day])=>!sample.some(r=>r.date===day));
puts("scope","股债差单位为百分点，上下轨随此前三年数据变动。"+(hasGaps?"浅色线跨过缺数日。":"")+"指数未计分红、汇率和费用。区间只供观察。");


const checks=[];
const log={};
function line(id,series,axis){
  const wide=id==="spread", stock=id==="close";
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
  const target=(max-min)/(wide?4.5:2.45);
  const f=10**Math.floor(Math.log10(target||1));
  const step=([1,1.5,2,2.5,3,4,5,6,8,10].find(n=>n*f>=target) || 10)*f;
  let low=Math.floor((min-step*(wide?.44:.05))/step)*step;
  let top=Math.ceil((max+step*(wide?.44:.05))/step)*step;
  // Keep the captions inside the shaded tails even after the axes adapt to a new six months.
  if(wide){
    const left=sample.filter(r=>(Date.parse(r.date)-start)/(stop-start)<.46);
    const upper=Math.max(...left.map(r=>Math.max(r.upper,r.value)));
    const lower=Math.min(...left.map(r=>Math.min(r.lower,r.value)));
    for(let i=0;i<4;i++){
      if((top-upper)/(top-low)*(h-53)<27) top+=step;
      if((lower-low)/(top-low)*(h-53)<27) low-=step;
    }
  }
  const opts=buildMarketTrendOption({dates,unit:axis,precision:stock?0:2,series:lines});
  opts.backgroundColor="transparent";opts.tooltip=undefined;opts.dataZoom=[];opts.legend=undefined;
  opts.grid={left:stock?62:61,right:wide?(compact?132:165):10,top:wide?17:11,bottom:wide?36:27};
  const ticks=wide ? 6 : (w>405?3:2);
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
  if(wide){
    // Fill only the space beyond each moving boundary. Never extend the latest rail into the past.
    const tint=svg(holder,"svg",{width:w,height:h,viewBox:"0 0 "+w+" "+h,class:"labels","aria-hidden":"true"});
    holder.prepend(tint);
    for(const [i,edge,fill] of [[1,top,"water"],[3,low,"heat"]]){
      const pts=series[i].points, offset=mapped(d.day,edge)[1];
      const points=[mapped(pts[0][0],edge),...pts.map(p=>mapped(...p)),mapped(pts.at(-1)[0],edge)];
      svg(tint,"polygon",{points:points.map(p=>p.join(",")).join(" "),fill:color(fill)});
      const isHigh=i===1;
      const x=points[0][0]+10,y=offset+(isHigh?18:-8);
      svg(marks,"text",{x,y,fill:isHigh?hero:gold,"font-weight":650,"font-size":15,stroke:color(fill),
        "stroke-width":4,"paint-order":"stroke"},isHigh?"上轨以上　机会区 · 相对更划算":"下轨以下　风险区 · 相对更贵");
    }
  }
  const point=(pos,col,r)=>svg(marks,"circle",{cx:pos[0],cy:pos[1],r,fill:col,stroke:pin,"stroke-width":2});
  point(last,series[0].color,wide?5.5:4.3);
  if(stock)point(mapped(...high),series[0].color,3.5);
  if(wide){
    // Light segments identify missing matched closes, rather than implying those days were observed.
    const daysWithPrice=q.map(r=>r[0]);
    for(let j=1;j<sample.length;j++){
      const a=sample[j-1],b=sample[j];
      if(!daysWithPrice.some(d=>a.date<d && d<b.date))continue;
      const [x1,y1]=mapped(a.date,a.value),[x2,y2]=mapped(b.date,b.value);
      svg(marks,"line",{x1,y1,x2,y2,stroke:pin,"stroke-width":4.7});
      svg(marks,"line",{x1,y1,x2,y2,stroke:hero,"stroke-opacity":.46,"stroke-width":2.5});
      point([x1,y1],hero,2.8);point([x2,y2],hero,b.date===d.day?5.5:2.8);
    }
    // Only call out genuine excursions past a historical boundary. Use measured point locations.
    for(const isHigh of [true,false]){
      const extremum=sample.reduce((a,b)=>(isHigh?a.value>b.value:a.value<b.value)?a:b);
      if(extremum.date===d.day||(isHigh?extremum.value<=extremum.upper:extremum.value>=extremum.lower))continue;
      const [x,y]=mapped(extremum.date,extremum.value);
      const edge=mapped(d.day,isHigh?top:low)[1];
      const row=edge+(isHigh?13:-14);
      const right=x<last[0]-172;
      const at=x+(right?27:-27);
      if((right?at:at-146)<opts.grid.left+233||Math.abs(y-row)<10)continue;
      const col=isHigh?hero:gold;
      const obstacle=sample.some(r=>{
        const [sx,sy]=mapped(r.date,isHigh?Math.max(r.value,r.upper):Math.min(r.value,r.lower));
        return (right?sx>=at&&sx<=at+146:sx>=at-146&&sx<=at)&&(isHigh?sy<row+11:sy>row-11);
      });
      if(obstacle)continue;
      svg(marks,"path",{d:"M"+x+","+y+" L"+(at+(right?-6:6))+","+row,fill:"none",stroke:col,"stroke-width":1.3});
      point([x,y],col,4.2);
      svg(marks,"text",{x:at,y:row+5,fill:col,"font-weight":640,"font-size":15,"text-anchor":right?"start":"end"},
          md(extremum.date)+"  "+sign(extremum.value));
    }
    const labels=series.map((line,i)=>{
      const [x,y]=mapped(...line.points.at(-1));
      return {name:line.name,y,x,col:i===0?hero:soft,now:i===0,value:line.points.at(-1)[1]};
    }).sort((a,b)=>a.y-b.y);
    let at=-20;
    for(const lab of labels) {lab.row=Math.max(lab.y,at+36);at=lab.row;}
    at=h-14;
    for(const lab of [...labels].reverse()){lab.row=Math.min(lab.row,at);at=lab.row-36;}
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
    name,points:sample.map(row=>[row.date,row[k]]),color:k==="middle"?rail:k==="upper"?color("viz-good"):gold,type:k==="middle"?"dotted":"dashed",width:1.6,
  })),
],"个百分点");
window.__CHART_AUDIT__ = () => {
  const findings=[...new Set(checks)];
  if(document.documentElement.scrollWidth>window.innerWidth+1) findings.push("图宽超出纸面");
  for(const row of document.querySelectorAll(".metric")){
    if(row.querySelectorAll(".chosen").length!==1) findings.push("观察区间不明确");
    for(const cell of row.querySelectorAll(".scale span,.series,.annotation")){
      if(cell.scrollWidth>cell.clientWidth+1) findings.push("文字超出列宽");
    }
  }
  for(const plot of document.querySelectorAll(".plot")){
    const r=plot.getBoundingClientRect();
    const tested=[];
    for(const text of plot.querySelectorAll("svg text")){
      const b=text.getBoundingClientRect();
      if (tested.some(a=>Math.min(a.right,b.right)-Math.max(a.left,b.left)>1 &&
          Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>1)) findings.push("图线标注重叠");
      tested.push(b);
      if(b.left<r.left-1||b.right>r.right+1||b.top<r.top-1||b.bottom>r.bottom+1) findings.push("读数裁切");
    }
  }
  return {checks:findings,plots:log};
};
window.__CHART_READY__=true;
