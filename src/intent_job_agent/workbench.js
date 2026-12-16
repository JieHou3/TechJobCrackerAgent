'use strict';
const el=id=>document.getElementById(id);
const node=(tag,text)=>{const n=document.createElement(tag); n.textContent=text;return n};
const fmt=value=>value?new Date(value).toLocaleString("zh-CN",{timeZone:"America/Los_Angeles",hour12:false}):"未知";
const names={priority:"优先",review:"优先待核",broad:"其他机会",excluded:"已排除",education_experience:"学历与经验",level:"级别",location:"地点",future_sponsorship:"未来担保",graduation_and_return:"毕业与返校",export_controls:"出口许可",secret_clearance:"安全许可",clearance_evidence:"许可",citizenship_or_residency:"身份要求",current_us_work_authorization:"工作许可"};
const label=r=>r.post?((r.recovery?"补采 · ":"")+({new:"首见",changed:"变化",reopened:"重新开放"}[r.kind]||"存量")):"未核线索";
let feed, page=0, focus=0;
const size=10;
async function show(r,btn,clicked){
  const ticket=++focus;
  const panel=el("detail");
  for(const b of el("list").children)b.setAttribute("aria-pressed",String(b===btn));
  const back=node("button","返回列表");back.id="back";back.onclick=()=>btn.focus();
  panel.replaceChildren(back,node("small",r.company+"　/　"+r.source),node("h2",r.title),node("div",r.location));
  if(clicked&&innerWidth<=800)panel.scrollIntoView();
  if(!r.post){panel.append(node("p","专题报告时间　"+fmt(r.reported)+" · 等待官网核实"));return}
  panel.append(node("p","首次发现　"+fmt(r.first_seen)+"\n最近观察　"+fmt(r.seen)),
    node("small","发布 "+r.post+" · 版本 "+r.version.slice(0,12)));
  try{
    const d=await (await fetch("/detail?"+new URLSearchParams({post:r.post,version:r.version}))).json();
    if(ticket!==focus)return;
    if(!d)throw Error();
    const paths=node("div","");
    for(const p of d.paths)if(p.url){
      const a=node("a","打开官网 ↗　"+p.scope.slice(0,8));a.href=p.url;a.target="_blank";a.rel="noopener noreferrer";paths.append(a)
    }
    panel.append(paths,node("h3",(names[r.priority]||"")+" · 资格证据"));
    for(const item of d.evidence){
      const line=node("p","");
      line.append(node("b",({met:"符合",review:"待核",unmet:"不符"}[item.status])+" · "+(names[item.field]||item.field)+"　"),node("span",item.quote||"没有足够信息"));
      panel.append(line)
    }
    panel.append(node("h3","岗位原文"),node("pre",d.description));
  }catch{if(ticket===focus)panel.append(node("p","详情已失效或不可用，请刷新核查。"))}
}
function render(){
  const view=el("view").value,level=el("level").value,terms=el("q").value.trim().toLowerCase().split(/\s+/);
  const rows=(view==="leads"?feed.leads:feed.cards).filter(r=>{
    if(view!=="leads" && ((r.priority==="excluded")!==(view==="excluded")))return false;
    if(el("company").value&&el("company").value!==r.company)return false;
    if(view!=="leads"&&((el("family").value&&!r.families.includes(el("family").value))||(el("priority").value&&r.priority!==el("priority").value)||(el("reason").value&&!r.reasons.includes(el("reason").value))))return false;
    if(!["leads","all","excluded"].includes(view)&&!(view==="recovery"?r.recovery:r.kind===view))return false;
    if(level==="intern"&&!/\bintern(ship)?s?\b/i.test(r.title))return false;
    if(level==="grad"&&!/new.?grad|entry.?level|early.?career|junior|university.?grad/i.test(r.title))return false;
    const hay=[r.company,r.title,r.location,r.post,r.url].join(" ").toLowerCase();
    return terms.every(t=>hay.includes(t))
  });
  const total=Math.max(1,Math.ceil(rows.length/size));
  page=Math.max(0,Math.min(page,total-1));
  el("count").textContent=rows.length.toLocaleString()+" 条";
  el("page").textContent=(page+1)+" / "+total;
  el("prev").disabled=!page;el("next").disabled=page===total-1;
  focus++;el("list").replaceChildren();el("detail").replaceChildren(node("p","没有符合筛选条件的岗位"));
  for(const r of rows.slice(page*size,page*size+size)){
    const b=node("button","");b.className="row";
    b.append(node("small",r.company+"　·　"+label(r)+"　"+(names[r.priority]||"")),node("b",r.title),
      node("small",r.location+"　·　"+fmt(r.first_seen||r.reported)));
    b.onclick=()=>show(r,b,true);el("list").append(b)
  }
  if(rows.length)show(rows[page*size],el("list").firstChild,false)
}
function resetPage(){page=0;render()}
for(const input of document.querySelectorAll("nav select,nav input"))input.oninput=resetPage;
el("reset").onclick=()=>{for(const x of document.querySelectorAll("nav select,nav input")){
  if(x.tagName==="INPUT")x.value="";else x.selectedIndex=0
}resetPage()};
el("next").onclick=()=>{page++;render()};
el("prev").onclick=()=>{page--;render()};
async function load(){
  feed=await (await fetch("/feed")).json();
  for(const [select,values] of [["company",feed.cards.concat(feed.leads).map(c=>c.company)],["reason",feed.cards.flatMap(c=>c.reasons)]]){
    for(const value of [...new Set(values)].sort()){
      const opt=node("option",select==="reason"?(names[value]||value):value);opt.value=value;el(select).append(opt)
    }
  }
  const rank={priority:0,review:1,broad:2,excluded:3};
  feed.cards.sort((a,b)=>rank[a.priority]-rank[b.priority]);
  const h=feed.health,t=h.tick;
  el("time").textContent="最近采集时隙 "+fmt(t?.slot)+" · 工作台读取 "+fmt(h.read_at)+" · 官网 "+h.active+" · 专题 "+h.leads;
  el("health").textContent=["最近时隙状态 "+(t?.state||"未知")+" · 该轮前漏跑 "+(t?.missed_slots??"未知"),
    ...h.topics.map(v=>v.source+"　"+fmt(v.at)),
    ...Object.entries(h.sources).map(([s,v])=>s.slice(0,8)+"　"+v.attempt+"　最近完整 "+fmt(v.complete_at))].join("\n");
  render()
}
load().catch(()=>el("time").textContent="快照不可用，请检查本机同步状态。");
