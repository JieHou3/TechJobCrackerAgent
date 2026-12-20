'use strict';
const el=id=>document.getElementById(id);
const node=(tag,text)=>{const n=document.createElement(tag); n.textContent=text;return n};
const fmt=value=>value?new Date(value).toLocaleString("zh-CN",{timeZone:"America/Los_Angeles",hour12:false}):"未知";
const names={degree_review:"学历待核",role:"职责方向",location_review:"地点待核",priority:"优先",review:"优先待核",broad:"其他机会",excluded:"已排除",education_experience:"学历与经验",level:"级别",location:"地点",future_sponsorship:"未来担保",graduation_and_return:"毕业与返校",export_controls:"出口许可",secret_clearance:"安全许可",clearance_evidence:"许可",citizenship_or_residency:"身份要求",current_us_work_authorization:"工作许可"};
const label=r=>r.post?((r.recovery?"补采 · ":"")+({new:"首见",changed:"变化",reopened:"重新开放"}[r.kind]||"存量")):"未核线索";
let feed, page=0, focus=0;
const size=10;
const actions={pending:"未处理",read:"已读",check:"待核",prepare:"准备材料",referral:"等内推",later:"稍后看",done:"已处理"};
function option(select,value,text){const o=node("option",text);o.value=value;select.append(o)}
for(const [key,text] of Object.entries(actions))option(el("queue"),key,text);
let visible=0, start=0;
function accumulate(){
  if(start)visible+=performance.now()-start;
  start=document.visibilityState==="visible"&&document.hasFocus()?performance.now():0
}
document.addEventListener("visibilitychange",accumulate);
window.addEventListener("blur",accumulate);
window.addEventListener("focus",accumulate);
function reviews(panel,r,d){
  visible=0;start=0;accumulate();
  const log=node("details","");log.append(node("summary","审阅历史 · "+d.history.length));
  for(const entry of d.history.slice().reverse()){
    log.append(node("p",fmt(entry.at)+" · "+entry.version.slice(0,8)+" · "+actions[entry.previous]+" → "+actions[entry.action]+" · "+(entry.priority==="high"?"优先":"普通")+"　"+entry.note+"　"+entry.refs.join(", ")))
  }
  if(feed.token){
    const box=node("div","");box.className="bar";
    const select=node("select","");select.id="action";select.setAttribute("aria-label","本次审阅");
    for(const [key,name] of Object.entries(actions)){
      if(r.priority!=="excluded"||!["prepare","referral"].includes(key))option(select,key,name)
    }
    select.value=r.action;
    const priority=node("select","");option(priority,"normal","普通");option(priority,"high","优先");
    const note=node("input","");note.placeholder="本人备注或修正";note.maxLength=1000;
    const refs=node("input","");refs.placeholder="事实引用编号，用逗号分隔";
    const last=d.history.at(-1);
    if(last&&last.stamp===r.stamp){note.value=last.note;refs.value=last.refs.join(", ");priority.value=last.priority}
    const audit=node("select","");audit.setAttribute("aria-label","提醒抽查");
    for(const [v,label] of Object.entries({"":"不评价提醒",useful:"值得提醒",false_positive:"误报",missed:"漏报",correct_skip:"正确静默"}))option(audit,v,label);
    const save=node("button","保存审阅");save.id="save";
    save.onclick=async()=>{
      save.disabled=true;
      accumulate();
      const data={seconds:Math.floor(visible/1000),audit:audit.value||null,post:r.post,version:r.version,expected:r.seq,stamp:r.stamp,action:select.value,
        note:note.value,priority:priority.value,refs:refs.value.split(/[,，]/).map(x=>x.trim()).filter(Boolean)};
      try{
        const res=await fetch("/review",{method:"POST",headers:{"Content-Type":"application/json","X-Inbox":feed.token},body:JSON.stringify(data)});
        if(!res.ok)throw Error();
        Object.assign(r,await res.json());
        if(box.isConnected){render();el("notice").textContent="已保存 · "+r.company+" / "+actions[r.action]}
      }catch{save.disabled=false;box.append(node("p","未确认保存。请核对引用编号格式、版本和记录后重试。"))}
    };
    box.append(select,priority,note,refs,audit,save);panel.append(box)
  }
  panel.append(log)
}
async function show(r,btn,clicked){
  const ticket=++focus;
  const panel=el("detail");
  for(const b of el("list").children)b.setAttribute("aria-pressed",String(b===btn));
  const back=node("button","返回列表");back.id="back";back.onclick=()=>btn.focus();
  panel.replaceChildren(back,node("small",r.company+"　/　"+r.source),node("h2",r.title),node("div",r.location));
  if(clicked&&innerWidth<=800)panel.scrollIntoView();
  if(!r.post){panel.append(node("p","专题报告时间　"+fmt(r.reported)+" · 等待官网核实"));return}
  panel.append(node("p","首次发现　"+fmt(r.first_seen)+"\n最近观察　"+fmt(r.seen)),
    node("small","提醒编号 "+r.short+" · 版本 "+r.version.slice(0,12)));
  try{
    const d=await (await fetch("/detail?"+new URLSearchParams({post:r.post,version:r.version}))).json();
    if(ticket!==focus)return;
    if(!d)throw Error();
    const paths=node("div","");
    for(const p of d.paths)if(p.url){
      const a=node("a","打开官网 ↗　"+p.scope.slice(0,8));a.href=p.url;a.target="_blank";a.rel="noopener noreferrer";paths.append(a)
    }
    panel.append(paths);
    const evidence=node("div","");evidence.className="evidence";
    for(const item of d.evidence){
      const line=node("p","");
      line.append(node("b",({met:"符合",review:"待核",unmet:"不符"}[item.status])+" · "+(names[item.field]||item.field)+"　"),node("span",item.quote||"没有足够信息"));
      evidence.append(line)
    }
    panel.append(evidence);reviews(panel,r,d);panel.append(node("small","发布编号 "+r.post));
    panel.append(node("h3","岗位原文"),node("pre",d.description));
  }catch{if(ticket===focus)panel.append(node("p","详情已失效或不可用，请刷新核查。"))}
}
function render(){
  const view=el("view").value,level=el("level").value,terms=el("q").value.trim().toLowerCase().split(/\s+/);
  const rows=(view==="leads"?feed.leads:feed.cards).filter(r=>{
    if(view!=="leads" && ((r.priority==="excluded")!==(view==="excluded")))return false;
    if(el("queue").value&&el("queue").value!==r.action)return false;
    if(el("company").value&&el("company").value!==r.company)return false;
    if(view!=="leads"&&((el("family").value&&!r.families.includes(el("family").value))||(el("priority").value&&r.priority!==el("priority").value)||(el("reason").value&&!r.reasons.includes(el("reason").value))))return false;
    if(!["leads","all","excluded"].includes(view)&&!(view==="recovery"?r.recovery:r.kind===view))return false;
    if(level==="intern"&&!/\bintern(ship)?s?\b/i.test(r.title))return false;
    if(level==="grad"&&!/new.?grad|entry.?level|early.?career|junior|university.?grad/i.test(r.title))return false;
    const hay=[r.company,r.title,r.location,r.short,r.post,r.url].join(" ").toLowerCase();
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
    b.append(node("small",r.company+"　·　"+label(r)+"　"+(names[r.priority]||"")+"　"+(actions[r.action]||"")),node("b",r.title),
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
el("metrics").ontoggle=async()=>{
  if(!el("metrics").open)return;
  const m=await (await fetch("/metrics")).json();
  const seconds=n=>n==null?"暂无样本":n.toFixed(1)+" 秒";
  el("stats").textContent=[
    "完整观察日 "+m.complete_days.length+" 天 · "+(m.shadow_ready?"已有连续三天记录":"连续三天观察尚未完成"),
    "来源观察至入队 P95　"+seconds(m.observation_to_queue_p95_seconds),
    "来源观察至通道接受 P95　"+seconds(m.observation_to_channel_p95_seconds),
    "本人保存审阅 "+m.review_samples+" 次 · 前台耗时 P95　"+seconds(m.review_p95_seconds),
    "抽查 · 值得提醒 "+(m.audit.useful||0)+" · 误报 "+(m.audit.false_positive||0)+" · 漏报 "+(m.audit.missed||0)+" · 正确静默 "+(m.audit.correct_skip||0),
    "来源观察时间仅作估算。手机已读和独立漏岗率仍需外部证据。"
  ].join("\n")
};
async function load(){
  feed=await (await fetch("/feed")).json();
  for(const [select,values] of [["company",feed.cards.concat(feed.leads).map(c=>c.company)],["reason",feed.cards.flatMap(c=>c.reasons)]]){
    for(const value of [...new Set(values)].sort()){
      const opt=node("option",select==="reason"?(names[value]||value):value);opt.value=value;el(select).append(opt)
    }
  }
  const rank={priority:0,review:1,location_review:2,degree_review:2,broad:3,excluded:4};
  feed.cards.sort((a,b)=>rank[a.priority]-rank[b.priority]);
  const h=feed.health,t=h.tick;
  const runs=Object.values(h.sources).reduce((v,s)=>v+s.run,0);
  setInterval(async()=>{
    try{
      const status=await (await fetch("/health")).json();
      if(status.runs!==runs){
        const reload=node("button","有新的采集结果 · 刷新");
        reload.onclick=()=>location.reload();
        el("refresh").replaceChildren(reload,node("small","　请先保存正在编辑的备注"))
      }else if(Date.now()-Date.parse(status.at)>120000){
        el("refresh").textContent="工作台近两分钟未同步，当前是历史快照。"
      }else el("refresh").textContent="";
    }catch{el("refresh").textContent="本地工作台已断开。"}
  },15000);
  el("time").textContent="最近采集时隙 "+fmt(t?.slot)+" · 工作台读取 "+fmt(h.read_at)+" · 官网 "+h.active+" · 专题 "+h.leads;
  const n=h.notifications||{};
  el("health").textContent=["本机监控 "+(h.pulse?.condition||"未运行")+" · "+fmt(h.pulse?.at)+" · 电脑离线时无法告警",
    "通道接受 "+(h.receipts?.accepted||0)+" · 送达未知 "+(h.receipts?.unknown||0)+" · 离线 "+(h.receipts?.offline||0),
    "判定记录 · 拟提醒 "+(n.proposed||0)+" · 已撤销 "+(n.cancelled||0)+" · 未提醒 "+(n.suppressed||0)+" · 首次静默事件 "+(n.baseline||0),
    ...Object.entries(n.reasons||{}).map(([k,v])=>(names[k]||({stale:"失效",not_new:"非新增",reviewed:"已处理"}[k]||k))+" "+v),"最近时隙状态 "+(t?.state||"未知")+" · 该轮前漏跑 "+(t?.missed_slots??"未知"),
    ...h.topics.map(v=>v.source+"　"+fmt(v.at)),
    ...Object.entries(h.sources).map(([s,v])=>s.slice(0,8)+"　"+v.attempt+"　最近完整 "+fmt(v.complete_at))].join("\n");
  render()
}
load().catch(()=>el("time").textContent="快照不可用，请检查本机同步状态。");
