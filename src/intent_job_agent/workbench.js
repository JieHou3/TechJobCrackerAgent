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
function changeList(diff){
  if(diff.unavailable)return node("p","上一版无法核实，请逐题核对本版。");
  const section=node("details","");
  section.append(node("summary","与第 "+diff.previous+" 版对比 · 旧版独有 "+diff.before.length+" · 本版独有 "+diff.after.length+(diff.notices_changed?" · 声明有变化":"")+(diff.incomplete?" · 对比不完整":"")));
  section.append(node("p","修改过的题目会在两边各列一次。仅比较可显示的内容，请重新核对本版。"));
  for(const [label,items] of [["旧版",diff.before],["本版",diff.after]]){
    for(const q of items){
      section.append(node("p",label+" · "+q.group+" · "+(q.required?"必填":"选填")+" · "+q.label));
      for(const f of q.fields)section.append(node("pre",f.name+" · "+f.type+(f.values.length?" "+JSON.stringify(f.values):"")))
    }
  }
  if(diff.notices_changed)section.append(node("p","雇主声明有变化，请重新阅读。"));
  if(diff.incomplete)section.append(node("p","存在未展示字段，无法完整比较。"));
  return section
}
function applicationCheck(panel,r,ticket){
  if(r.source!=="greenhouse"||!feed.application_cache){
    panel.append(node("p",r.source==="greenhouse"?"未配置本机申请题缓存，请手动核对。":"此来源请手动核对申请题。"));
    return
  }
  const check=node("button","核对本机申请题与附件");
  const report=node("div","");
  report.setAttribute("aria-live","polite");
  const labels={needs_review:"待本人核对",ready_for_manual_entry:"已标记可手填",skip_optional:"已跳过选填"};
  let filter="all";
  const flagged=q=>q.follow_up.at(-1)?.flag===true;
  async function refresh(edit=null,online=false){
    if(check.disabled)return;
    check.disabled=true;
    report.textContent="正在核对当前附件和已保存的申请题…";
    try{
      const response=await fetch(online?"/application-fetch":edit?.disposition?"/application-decision":edit?"/application-follow-up":"/application-check",{method:"POST",
        headers:{"Content-Type":"application/json","X-Inbox":feed.token},
        body:JSON.stringify({post:r.post,version:r.version,ticket,...edit})});
      if(!response.ok)throw Error();
      const view=await response.json();
      if(!check.isConnected)return;
      render(view);
    }catch{report.textContent="无法联合核对。请重新核对跟进记录、本机题库、岗位与附件版本，必要时刷新并重新生成。"}
    finally{check.disabled=false}
  };
  function render(view){
      const opened=report.querySelector("details[data-notices]")?.open;
      report.replaceChildren(node("p","本机题目版本 "+view.version+" · "+fmt(view.saved_at)+" · 必填待核 "+view.pending_required),
        node("small","已核对归档 "+view.draft+" · "+view.source_url),
        node("p","仅显示本机快照。请本人核对官网最新题目、声明和 PDF，手动填写并提交。"));
      if(view.omitted)report.append(node("p","仍需官网核对：部分条件或字段未显示。即使待核为零，也请逐题查看官网原文。"));
      if(view.changes)report.append(changeList(view.changes));
      const count=view.questions.filter(flagged).length;
      report.append(node("p","本人跟进 "+count+" · 标记不改变必填待核状态，也不表示同意。"));
      for(const [mode,label] of [["all","查看全部"],["required","只看必填待核"],["flagged","只看跟进"]]){
        const button=node("button",label);
        button.setAttribute("aria-pressed",String(filter===mode));
        button.disabled=filter===mode;
        button.onclick=()=>{filter=mode;render(view)};
        report.append(button)
      }
      const visibleQuestions=view.questions.filter(q=>filter==="all"||
        (filter==="required"?q.required&&q.disposition==="needs_review":flagged(q)));
      const blocks=[];
      let sync;
      if(!visibleQuestions.length){
        report.append(node("p",filter==="flagged"?"暂无跟进项":filter==="required"?"当前快照没有待核必填题":"当前快照没有题目"))
      }else{
        const expand=node("button","展开当前题目");
        expand.onclick=()=>{
          const open=blocks.some(block=>!block.open);
          for(const block of blocks)block.open=open;
          expand.textContent=open?"收起当前题目":"展开当前题目"
        };
        report.append(expand);
        sync=()=>{expand.textContent=blocks.every(block=>block.open)?"收起当前题目":"展开当前题目"}
      }
      for(const q of visibleQuestions){
        const block=node("details","");
        block.append(node("summary",q.key+" · "+(q.required?"必填":"选填")+" · "+labels[q.disposition]+" · "+q.label));
        for(const field of q.fields){
          block.append(node("p",field.name+" · "+field.type));
          for(const choice of field.values||[])block.append(node("p",String(choice?.label??choice?.value??JSON.stringify(choice))))
        }
        const button=node("button",flagged(q)?"取消跟进":"标记跟进");
        button.onclick=()=>refresh({snapshot:view.snapshot,question:q.key,expected:q.follow_up.length,flag:!flagged(q)});
        if(flagged(q))block.firstChild.prepend("★ ");
        block.append(button);
        for(const e of q.follow_up)block.append(node("small",fmt(e.at)+(e.flag?" 标记跟进 ":" 取消跟进 ")));
        if(feed.public_questions&&q.decisions){
          block.append(node("p","仅记录个人复核状态，不填写答案或代表同意。"));
          for(const [status,label] of Object.entries(labels)){
            if(status===q.disposition||(q.required&&status==="skip_optional"))continue;
            const action=node("button",status==="ready_for_manual_entry"?"已核对，可手填":status==="needs_review"?"恢复待核对":"跳过此选填题");
            action.onclick=()=>refresh({snapshot:view.snapshot,question:q.key,expected:q.decisions.length,disposition:status});
            block.append(action)
          }
          for(const e of q.decisions)block.append(node("small",fmt(e.at)+" "+labels[e.disposition]))
        }
        blocks.push(block);
        block.ontoggle=sync;
        report.append(block)
      }
      if(Object.keys(view.notices).length){
        const notices=node("details","");
        notices.dataset.notices="";
        notices.open=Boolean(opened);
        notices.append(node("summary","雇主声明与其他资料"),node("pre",JSON.stringify(view.notices,null,2)));
        report.append(notices)
      }
  }
  check.onclick=()=>refresh();
  panel.append(check);
  if(feed.public_questions){
    const online=node("button","从 Greenhouse 读取公开题目（联网一次）");
    online.onclick=()=>refresh(null,true);
    panel.append(online)
  }
  panel.append(report)
}
function reviews(panel,r,d){
  visible=0;start=0;accumulate();
  const log=node("details","");log.append(node("summary","审阅历史 · "+d.history.length));
  for(const entry of d.history.slice().reverse()){
    log.append(node("p",fmt(entry.at)+" · "+entry.version.slice(0,8)+" · "+actions[entry.previous]+" → "+actions[entry.action]+" · "+(entry.priority==="high"?"优先":"普通")+"　"+entry.note+"　"+entry.refs.join(", ")))
  }
  if(feed.token){
    if(r.action==="prepare"){
      const download=node("button","导出申请准备清单 ↓");
      download.onclick=async()=>{
        try{
          const data=await (await fetch("/packet?"+new URLSearchParams({post:r.post,version:r.version}))).json();
          if(!data)throw Error();
          const entries=data.evidence.map(x=>(x.status==="met"?"符合":x.status==="review"?"待核":"不符")+" · "+(names[x.field]||x.field)+"　"+(x.quote||"缺少证据"));
          const text=[data.company+" / "+data.title,data.location,data.url||"官网链接待核",data.post+" · "+data.version,
            "下一步　核对资格与事实编号，再准备简历。本人提交。","事实编号　"+(data.refs.join(", ")||"未填写"),...entries,
            "岗位原文（仅作资料）",data.description].join("\r\n");
          const a=node("a","");a.href=URL.createObjectURL(new Blob(["\uFEFF",text],{type:"text/plain;charset=utf-8"}));
          a.download="job-"+r.short+"-"+r.seq+".txt";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),10000)
        }catch{el("notice").textContent="材料缺失或已过期，请刷新核对后重新保存。"}
      };
      panel.append(download);
      if(feed.drafts){
        const make=node("button","生成定制简历 · 本机 PDF");
        const result=node("div","");
        const resume=node("button","继续上次申请");
        async function openDraft(saved,name){
          if(make.disabled)return;
          resume.disabled=true;
          make.disabled=true;result.textContent="正在核对经历与岗位版本…";
          try{
            const res=await fetch(saved?"/reopen":"/draft",{method:"POST",headers:{"Content-Type":"application/json","X-Inbox":feed.token},
              body:JSON.stringify({post:r.post,version:r.version,name,expected:saved?r.seq:undefined})});
            if(!res.ok)throw Error();
            const d=await res.json();
            const pdf=node("button","复核并下载待审 PDF ↓");
            pdf.onclick=async()=>{
              pdf.disabled=true;
              try{
                const reply=await fetch("/attachment",{method:"POST",headers:{"Content-Type":"application/json","X-Inbox":feed.token},
                  body:JSON.stringify({post:r.post,version:r.version,ticket:d.ticket})});
                if(!reply.ok)throw Error();
                const file=await reply.json();
                if(!pdf.isConnected) return;
                const link=node("a","");
                link.href="data:application/pdf;base64,"+file.pdf;
                link.download="Resume-"+r.short+"-"+d.ticket.split(".")[0]+".pdf";
                link.click()
              }catch{if(pdf.isConnected)result.textContent="附件复核失败，请刷新岗位并重新生成。"}
              finally{pdf.disabled=false}
            };
            result.replaceChildren(pdf,node("p","方向 · "+({ai:"AI / MLE",agent:"AI 工程",ml:"机器学习工程",ds:"数据科学 / 数据工程",semi:"半导体 AI",data:"数据工程",science:"工业数据科学"}[d.track]||d.track)),
              node("p","项目词命中 · "+([...new Set(Object.values(d.matches).flat())].join(", ")||"仅方向匹配")),
              node("p","待核词（未作为新经历添加） · "+(d.missing.join(", ")||"无词表缺口")),
              node("small","需本人复核 · "+d.archive));
            if(d.archives?.length>1){
              const choices=node("select","");
              choices.setAttribute("aria-label","切换归档");
              for(const id of d.archives)option(choices,id,id);
              choices.value=d.ticket.split(".")[0];
              choices.onchange=()=>openDraft(true,choices.value);
              result.append(node("small","切换归档（UTC）"),choices)
            }
            if(r.source==="greenhouse") addRehearsal(result,r,d.ticket);
            applicationCheck(result,r,d.ticket);
          }catch{
            result.textContent=saved?"所选归档无法核验。请另选一份或重新生成。":"未生成。请核对岗位版本、底稿方向是否明确、匹配证据及单页编译。";
            if(saved){
              try{
                const list=await fetch("/archives",{method:"POST",headers:{"Content-Type":"application/json","X-Inbox":feed.token},
                  body:JSON.stringify({post:r.post,version:r.version,expected:r.seq})});
                if(list.ok)for(const id of (await list.json()).archives){
                  const retry=node("button","核验归档 "+id);
                  retry.onclick=()=>openDraft(true,id);
                  result.append(retry)
                }
              }catch{result.append(node("p","归档清单不可用。"))}
            }
          }
          finally{make.disabled=false;resume.disabled=false}
        };
        make.onclick=()=>openDraft(false);
        resume.onclick=()=>openDraft(true);
        panel.append(resume,make,result)
      }
    }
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
        if(box.isConnected){render();el("notice").textContent="已保存 · "+r.company+" / "+actions[r.action]+(r.action==="prepare"?" · 点击顶部「准备申请」可导出清单":"")}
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
  if(!r.post){
    panel.append(node("p","专题报告时间　"+fmt(r.reported)+" · 待核实开放状态、美国地点、签证及身份限制"));
    if(r.url){
      const a=node("a","核查专题链接 ↗　"+new URL(r.url).hostname);
      a.href=r.url;a.target="_blank";a.rel="noopener noreferrer";panel.append(a)
    }
    return
  }
  panel.append(node("p","首次发现　"+fmt(r.first_seen)+"\n最近观察　"+fmt(r.seen)),
    node("small","提醒编号 "+r.short+" · 版本 "+r.version.slice(0,12)));
  try{
    const d=await (await fetch("/detail?"+new URLSearchParams({post:r.post,version:r.version}))).json();
    if(ticket!==focus)return;
    if(!d)throw Error();
    const proof=d.publication;
    panel.append(node("p","原始发布时间　"+fmt(proof?.original)+(proof?.recent?" · 近 5 小时发布":"")));
    if(proof?.last)panel.append(node("small","来源最近发布　"+fmt(proof.last)+"（可能重发）"));
    if(proof?.previous)panel.append(node("p","上次完整检查　"+fmt(proof.previous)+" · 当时未见该岗位"));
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
const day=new Intl.DateTimeFormat("en-CA",{timeZone:"America/Los_Angeles"});
const groups={
  top:["优先待审",r=>["priority","review"].includes(r.priority)&&r.action==="pending"],
  today:["今日首见",r=>r.fresh&&day.format(new Date(r.first_seen))===day.format(Date.now())],
  recent:["近 5 小时首见",r=>r.fresh&&Date.now()-Date.parse(r.first_seen)>=0&&Date.now()-Date.parse(r.first_seen)<18000000],
  prep:["准备申请",r=>r.action==="prepare"]
};
for(const [key,[name]] of Object.entries(groups))option(el("view"),key,name);
function render(){
  const view=el("view").value,level=el("level").value,terms=el("q").value.trim().toLowerCase().split(/\s+/);
  el("tiles").replaceChildren();
  for(const [key,[name,test]] of Object.entries(groups)){
    const b=node("button",name);
    b.append(node("b",feed.cards.filter(r=>r.priority!=="excluded"&&test(r)).length));
    b.setAttribute("aria-pressed",String(view===key));
    b.onclick=()=>{el("reset").click();el("view").value=key;resetPage()};
    el("tiles").append(b)
  }
  const topic=view==="focus"||view==="leads";
  const rows=(view==="focus"?feed.focused:topic?feed.leads:feed.cards).filter(r=>{
    if(!topic && ((r.priority==="excluded")!==(view==="excluded")))return false;
    if(el("queue").value&&el("queue").value!==r.action)return false;
    if(el("company").value&&el("company").value!==r.company)return false;
    if(!topic&&((el("family").value&&!r.families.includes(el("family").value))||(el("priority").value&&r.priority!==el("priority").value)||(el("reason").value&&!r.reasons.includes(el("reason").value))))return false;
    if(groups[view]?!groups[view][1](r):!["leads","focus","all","excluded"].includes(view)&&!(view==="recovery"?r.recovery:r.kind===view))return false;
    if(level==="intern"&&!/\bintern(ship)?s?\b/i.test(r.title))return false;
    if(level==="grad"&&!/new.?grad|entry.?level|early.?career|junior|university.?grad/i.test(r.title))return false;
    const hay=[r.company,r.title,r.location,r.short,r.post,r.url].join(" ").toLowerCase();
    return terms.every(t=>hay.includes(t))
  });
  if(groups[view])rows.sort((a,b)=>Date.parse(b.first_seen)-Date.parse(a.first_seen));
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
    m.shadow_ready?"最近三个完整观察日达标":"最近三个完整观察日尚未达标",
    ...m.required_days.map(day=>day+" · "+(m.online_days.includes(day)?"在线连续":"在线记录不足")+" · 正常采集状态 "+(m.daily[day]?.healthy_slots||0)+"/24 个半小时"),
    "通道已接受 "+m.accepted_messages+" 条消息 · 等待采集只计在线",
    "来源观察至入队 P95　"+seconds(m.observation_to_queue_p95_seconds),
    "来源观察至通道接受 P95　"+seconds(m.observation_to_channel_p95_seconds),
    "本人保存审阅 "+m.review_samples+" 次 · 前台耗时 P95　"+seconds(m.review_p95_seconds),
    "抽查 · 值得提醒 "+(m.audit.useful||0)+" · 误报 "+(m.audit.false_positive||0)+" · 漏报 "+(m.audit.missed||0)+" · 正确静默 "+(m.audit.correct_skip||0),
    "来源观察时间仅作估算。手机已读和独立漏岗率仍需外部证据。"
  ].join("\n")
};
async function load(){
  feed=await (await fetch("/feed")).json();
  if(!feed){el("time").textContent="尚无可用快照，等待本机同步。";setTimeout(load,5000);return}
  feed.focused=Array.from(new Map(feed.leads.filter(x=>x.url).map(x=>[x.url,x])).values());
  feed.focused.sort((a,b)=>(b.reported||"").localeCompare(a.reported||""));
  const topics=el("topics");
  topics.hidden=!feed.focused.length;
  topics.textContent="重点科技与半导体公司 · "+feed.focused.length+" 条待核线索 ↗";
  topics.onclick=()=>{el("reset").click();el("view").value="focus";resetPage()};
  if(feed.live)el("view").value="top";
  el("compare").hidden=!feed.token;
  el("compare").ontoggle=async()=>{
    if(!el("compare").open)return;
    const out=el("comparison");
    try{
      const x=await (await fetch("/replay")).json();
      const score=s=>"值得提醒 "+s.positive+" · 不值得 "+s.negative+" · 未抽查 "+s.unknown;
      out.textContent=["当前优先池（含已审） "+x.total+" 条 · 同一批岗位，仅比较排序",
        "首见时间优先　"+score(x.baseline),"资格证据优先　"+score(x.candidate),
        "进入前 20　"+(x.entered.join("\n")||"无"),"退出前 20　"+(x.left.join("\n")||"无"),
        "使用本人最近一次有效提醒抽查。未抽查不算负例。此实验不更改推荐。"].join("\n")
    }catch{out.textContent="请同步最新资格信息后重试。"}
  };
  for(const [select,values] of [["company",feed.cards.concat(feed.leads).map(c=>c.company)],["reason",feed.cards.flatMap(c=>c.reasons)]]){
    for(const value of [...new Set(values)].sort()){
      const opt=node("option",select==="reason"?(names[value]||value):value);opt.value=value;el(select).append(opt)
    }
  }
  const rank={priority:0,review:1,location_review:2,degree_review:2,broad:3,excluded:4};
  feed.cards.sort((a,b)=>rank[a.priority]-rank[b.priority]);
  const h=feed.health,t=h.tick;
  const runs=Object.values(h.sources).reduce((v,s)=>v+s.run,0);
  async function refresh(){
    try{
      const status=await (await fetch("/health")).json();
      if(status.runs!==runs||status.slot!==(t?.slot??null)){
        if(!touched){location.reload();return}
        const reload=node("button","有新的采集结果 · 刷新");
        reload.onclick=()=>location.reload();
        el("refresh").replaceChildren(reload,node("small","　请先保存正在编辑的备注"))
      }else if(Date.now()-Date.parse(status.at)>120000){
        el("refresh").textContent="工作台近两分钟未同步，当前是历史快照。"
      }else el("refresh").textContent="";
    }catch{el("refresh").textContent="本地工作台已断开。"}
  }
  setInterval(refresh,15000);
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
let touched=false;
for(const event of ["input","click"])document.addEventListener(event,()=>{touched=true});
async function monitor(){
  try{
    const {sync,plan}=await (await fetch("/monitor")).json();
    if(!plan){el("signal").textContent="采集记录不可用 · "+(sync?.text||"静态快照");return}
    const synced=feed?.health;
    const behind=!synced||plan.runs!==Object.values(synced.sources).reduce((a,s)=>a+s.run,0)||plan.latest!==synced.tick?.slot;
    el("signal").textContent="最近采集时隙 "+fmt(plan.latest)+"　·　"+(behind?"列表尚未跟上采集 · "+(sync?.text||"历史快照"):sync?.text||"静态快照");
    const states={missing:"未见记录",success:"成功",future:"待执行",running:"进行中",due:"等待启动"};
    const counts={};
    el("slots").replaceChildren();
    const lines=[];
    for(const [at,state] of plan.slots){
      const label=states[state]||state;
      counts[label]=(counts[label]||0)+1;
      const x=node("i","");x.className=states[state]?state:"error";x.title=at+" "+label;
      lines.push(x.title);el("slots").append(x)
    }
    el("summary").textContent="今日计划 "+plan.slots.length+" 轮　/　"+Object.entries(counts).map(([key,n])=>key+" "+n).join("　·　");
    el("rounds").textContent=lines.join("　")
  }catch{el("signal").textContent="工作台连接中断，保留上次快照"}
}
monitor();setInterval(monitor,15000);
load().then(monitor).catch(()=>el("time").textContent="快照不可用，请检查本机同步状态。");

function addRehearsal(panel, card, ticket) {
  const start=node("button","本机演练 · 打开或继续");
  const report=node("section","");
  report.setAttribute("aria-label","本机演练复核报告");
  report.setAttribute("aria-live","polite");
  const help=node("p","使用虚构资料和模拟 PDF。不会打开招聘网站、上传你的简历或提交申请。");
  const labels={first_name:"名",last_name:"姓",email:"邮箱",office:"办公地点",resume:"模拟 PDF"};
  const reasons={
    sponsorship:"签证担保 · 按雇主原题核对当前和未来需求",
    graduation_plan:"毕业日期 · 核对届时的真实计划",
    personal_consent:"条款声明 · 由本人阅读并决定"
  };
  start.onclick=async()=>{
    if(start.disabled)return;
    start.disabled=true;
    report.textContent="正在复核归档与本机演练记录…";
    try {
      const reply=await fetch("/rehearsal",{method:"POST",
        headers:{"Content-Type":"application/json","X-Inbox":feed.token},
        body:JSON.stringify({post:card.post,version:card.version,ticket})});
      if(!reply.ok)throw Error();
      const data=await reply.json();
      if(!start.isConnected)return;
      if(!data.synthetic||data.status!=="awaiting_user"||data.post!==card.post||
         data.version!==card.version||data.name!==ticket.split(".")[0]||
         data.requests!==0||data.submits!==0)throw Error();
      const passed=data.fields.filter(f=>f.result==="verified");
      const manual=data.fields.filter(f=>f.result==="needs_review");
      const list=node("ul","");
      for(const field of manual)list.append(node("li",reasons[field.reason]));
      report.replaceChildren(
        node("h3","模拟回读通过 "+passed.length+" 项 · 本人待核 "+manual.length+" 项"),
        node("p",passed.map(f=>labels[f.name]).join("、")),
        list,node("p","外发 "+data.requests+" · 提交 "+data.submits+" · 仅限本机演练"),
        node("small","演练 "+data.id.slice(0,12)+" · "+fmt(data.finished)+" PT · 归档 "+data.name)
      );
    } catch {
      report.textContent="演练未通过或正在运行。请稍后重开归档，核对岗位、PDF 和本机浏览器。仍可手工复核。";
    } finally {start.disabled=false}
  };
  panel.append(start,help,report);
}
