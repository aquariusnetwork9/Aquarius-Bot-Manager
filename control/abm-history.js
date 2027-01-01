/* ---------- History page (sidebar → History) and the History tab of the bot drawer (⋯ → History) ----------
   Entries come from /api/history (bot_history.py). The page also lists what needs somebody right now. */
(function(){ if(document.getElementById('hisCss')) return; const st=document.createElement('style'); st.id='hisCss'; st.textContent=`
.his-need{border:1px solid #ffb45455;background:#ffb4540d;border-radius:14px;padding:.8rem 1rem;margin:1rem 0}
.his-need h3{margin:0 0 .3rem;font-size:.9rem;color:var(--warn)}
.his-need .r{display:flex;align-items:center;gap:.7rem;padding:.5rem 0;border-top:1px solid #ffffff0d;font-size:.85rem}
.his-need .r>div{flex:1;min-width:0;overflow-wrap:anywhere}
.his-need .r small{color:var(--dim);margin-left:.4rem}
.his-need button{width:auto;flex:none}
.his-ok{color:var(--dim);font-size:.85rem;margin:1rem 0}
.his-f{display:flex;gap:.45rem;flex-wrap:wrap;align-items:center;margin:.9rem 0 .5rem}
.his-f select,.his-f input{width:auto;font-size:.8rem;padding:.4rem .55rem}
.his-f input{background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:8px;color-scheme:dark}
.his-chip{border:1px solid var(--line);background:var(--panel);color:var(--dim);border-radius:8px;font-size:.76rem;padding:.38rem .7rem;cursor:pointer;width:auto}
.his-chip.on{border-color:var(--acc);color:var(--acc)}
.his-day{font-weight:700;font-size:.8rem;margin:1rem 0 .15rem;color:var(--txt)}
.his-day:first-child{margin-top:0}
.his .ev{padding:.5rem .2rem}
.his .ev .when{width:54px}
.his .ev .tag{cursor:pointer}
.his .ev small{color:var(--dim)}
.his .prob{color:var(--dim);font-size:.78rem;margin-top:.1rem;overflow-wrap:anywhere}
.his details>summary{cursor:pointer;list-style:none}
.his details>summary::-webkit-details-marker{display:none}
.his details>summary .more{color:var(--acc);font-size:.75rem;margin-left:.4rem}
.his details .in{margin:.4rem 0 .1rem;padding-left:.7rem;border-left:2px solid var(--line);font-size:.8rem;color:var(--dim);line-height:1.75}
.his-more{margin:.8rem auto 0;display:block;width:auto}
`; document.head.appendChild(st); })();

const HIS_TYPES=[['connection','Connection'],['trouble','Deaths & crashes'],['jobs','Jobs'],['proxies','Proxies'],['people','People']];
const HIS={page:{el:'viewHistory',bot:'',types:[],day:'',n:100,data:null,open:new Set()},
           tab:{el:'tabHis',bot:'',types:[],day:'',n:60,data:null,open:new Set()}};
let hisTimer=null;

function hisSpan(sec){
  sec=Math.max(0,Math.floor(sec)); const m=Math.floor(sec/60);
  if(m<1) return sec+' s'; if(m<60) return m+' min';
  if(m<1440) return Math.floor(m/60)+' h'+(m%60?' '+m%60+' min':'');
  return Math.floor(m/1440)+' d'+(Math.floor(m%1440/60)?' '+Math.floor(m%1440/60)+' h':'');
}
function hisTime(t){ return new Date(t*1000).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'}); }
function hisDay(t){
  const d=new Date(t*1000), k=x=>new Date(x.getFullYear(),x.getMonth(),x.getDate()).getTime(), diff=Math.round((k(new Date())-k(d))/864e5);
  return diff===0?'Today':diff===1?'Yesterday':d.toLocaleDateString([],{weekday:'long',month:'long',day:'numeric'});
}
function hisLow(s){ return s?s.charAt(0).toLowerCase()+s.slice(1):s; }
/* The bot's guess as it reads behind "Probably". For a proxy the headline already says what's wrong, so only the advice. */
function hisGuess(p,why){ return !p?'':why==='proxy'?p.replace(/^[^.]*\.\s*/,''):'Probably '+hisLow(p); }
/* Below a disconnect: the likely cause, and whether it was only this bot. */
function hisProb(e,grouped){
  const g=e.extra.probably||'', n=grouped||e.extra.why==='server'?null:e.others, more=n?`${n} other ${n===1?'bot':'bots'} dropped too.`:'';
  let t;
  if(n!=null&&/^the line (was cut|went dead)\./.test(g)) t=n?'Probably the server or the internet here: '+more:/its proxy/.test(g)?'Only this bot dropped, so it\'s probably its proxy.':'Only this bot dropped.';
  else t=[hisGuess(g,e.extra.why),more||(n===0&&!g&&/^(net|other)$/.test(e.extra.why)?'Only this bot dropped.':'')].filter(Boolean).join(' ');
  return t?`<div class="prob">${esc(t)}</div>`:'';
}
function hisText(e,grouped){
  if(e.kind==='outage'){
    const tries=e.n?` <small>· ${e.n} failed ${e.n===1?'try':'tries'}</small>`:'', q=e.extra.was==='queue'?' <small>· was in the queue</small>':'';
    return (e.until?`Offline for ${hisSpan(e.until-e.t)}`:`Offline since then, ${hisSpan(Date.now()/1000-e.t)}`)+': '+esc(e.text)+q+tries+hisProb(e,grouped);
  }
  if(e.type==='people') return `<b>${esc(e.who)}</b> ${esc(hisLow(e.text))}${e.n>1?` <small>· ${e.n} times</small>`:''}`;
  return esc(e.text);
}
function hisDot(e){ return e.kind==='outage'&&!e.until&&e.sev==='warn'?'crit':e.sev; }
function hisRow(st,e){
  const tag=e.bot&&!st.bot?`<span class="tag" title="Only this bot" onclick="hisSet('${st===HIS.tab?'tab':'page'}','bot','${jsq(e.bot)}')">${esc(e.bot)}</span>`:'';
  return `<div class="ev ${hisDot(e)}"><div class="when" title="${esc(new Date(e.t*1000).toLocaleString())}">${hisTime(e.t)}</div><div class="edot"></div><div class="eb"><div class="m">${tag}${hisText(e)}</div></div></div>`;
}
/* Many bots dropping together (a server restart) are one line: disconnects at most 90 s apart, from four bots or more. */
function hisGroups(evs){
  const outs=evs.filter(e=>e.kind==='outage'), group=new Map(); let run=[];
  const flush=()=>{ if(new Set(run.map(e=>e.bot)).size>3) run.forEach(e=>group.set(e.id,run)); run=[]; };
  outs.forEach(e=>{ if(run.length&&run[run.length-1].t-e.t>90) flush(); run.push(e); }); flush();
  const seen=new Set(), rows=[];
  evs.forEach(e=>{ const g=group.get(e.id); if(!g) rows.push(e); else if(!seen.has(g)){ seen.add(g); rows.push(g); } });
  return rows;
}
function hisGroupRow(st,g){
  const key=g[g.length-1].id, bots=new Set(g.map(e=>e.bot)).size, server=g.some(e=>e.extra.why==='server'), counts={};
  g.forEach(e=>counts[e.text]=(counts[e.text]||0)+1);
  const why=server?'the server restarted':Object.keys(counts).sort((a,b)=>counts[b]-counts[a])[0], out=g.filter(e=>!e.until).length;
  return `<div class="ev ${out&&!server?'crit':server?'info':'warn'}"><div class="when">${hisTime(g[0].t)}</div><div class="edot"></div><div class="eb"><div class="m">
    <details ${st.open.has(key)?'open':''} ontoggle="HIS.${st===HIS.tab?'tab':'page'}.open[this.open?'add':'delete'](${key})"><summary><b>${bots} bots</b> lost their connection: ${esc(why)}${out?` <small>· ${out} still offline</small>`:' <small>· all back</small>'}<span class="more">show</span></summary>
    <div class="in">${g.slice().sort((a,b)=>a.bot.localeCompare(b.bot)).map(e=>`<div><b>${esc(e.bot)}</b> ${hisText(e,true)}</div>`).join('')}</div></details></div></div></div>`;
}
function hisList(st){
  const d=st.data; if(!d) return '<div class="hint">loading…</div>';
  if(!d.events.length) return `<div class="hint">${d.filling?'Reading the bots\' logs of the last '+d.days+' days. This takes a moment…':(st.bot&&st===HIS.page)||st.types.length||st.day?'Nothing matches.':'Nothing yet.'}</div>`;
  let day='', h='';
  hisGroups(d.events).forEach(r=>{
    const t=Array.isArray(r)?r[0].t:r.t, k=hisDay(t);
    if(k!==day){ day=k; h+=`<div class="his-day">${esc(k)}</div>`; }
    h+=Array.isArray(r)?hisGroupRow(st,r):hisRow(st,r);
  });
  return h+(d.more?`<button class="his-more" onclick="hisMore('${st===HIS.tab?'tab':'page'}')">Show older</button>`:'');
}
function hisFilters(st){
  const w=st===HIS.tab?'tab':'page', bots=Object.keys((typeof INSTMAP!=='undefined'&&INSTMAP)||{}).sort((a,b)=>a.localeCompare(b));
  if(st.bot&&!bots.includes(st.bot)) bots.unshift(st.bot);
  const day=x=>{ const d=new Date(Date.now()-x*864e5); return new Date(d-d.getTimezoneOffset()*6e4).toISOString().slice(0,10); };
  return '<div class="his-f">'+(st===HIS.page?`<select onchange="hisSet('page','bot',this.value)"><option value="">All bots</option>${bots.map(b=>`<option ${b===st.bot?'selected':''}>${esc(b)}</option>`).join('')}</select>`:'')
    +HIS_TYPES.map(([k,l])=>`<button class="his-chip ${st.types.includes(k)?'on':''}" onclick="hisSet('${w}','type','${k}')">${l}</button>`).join('')
    +`<input type="date" title="One day" value="${st.day}" min="${day((st.data&&st.data.days)||30)}" max="${day(0)}" onchange="hisSet('${w}','day',this.value)">`
    +(st.day||st.types.length||(st.bot&&st===HIS.page)?`<button class="his-chip" onclick="hisSet('${w}','clear')">✕ Clear</button>`:'')+'</div>';
}
/* What needs somebody now: crashed bots and stopped jobs from the dashboard's rows, the rest from the server. */
function hisNeeds(d){
  const rows=[], list=Object.values((typeof INSTMAP!=='undefined'&&INSTMAP)||{});
  list.filter(i=>i.status==='crashed').forEach(i=>rows.push([i.name,'Crashed','',`<button class="go" onclick="act('${jsq(i.name)}','start')">▶ Start</button><button onclick="openDrawer('${jsq(i.name)}')">Console</button>`]));
  (d.problems||[]).forEach(p=>rows.push([p.bot,p.text+(p.probably?'. '+hisGuess(p.probably,p.kind):''),(p.since?'for '+hisSpan(d.now-p.since):'')+(p.tries?` · ${p.tries} tries`:''),
    p.kind==='proxy'?'<button onclick="openProxies()">Proxies</button>':`<button onclick="openDrawer('${jsq(p.bot)}')">Console</button>`]));
  list.forEach(i=>jobsShown(i).filter(j=>j.state==='failed').forEach(j=>rows.push([i.name,j.title+(j.reason?': '+j.reason:''),jobAgo(j.endedAt)==='now'?'just now':jobAgo(j.endedAt)+' ago',
    `<button onclick="openDrawer('${jsq(i.name)}')">Console</button><button title="Done, take it off the list" onclick="jobClose('${jsq(i.name)}',${j.endedAt});hisDraw(HIS.page)">✕</button>`])));
  if(!rows.length) return '<div class="his-ok">✔ Nothing needs you right now.</div>';
  return `<div class="his-need"><h3>Needs attention</h3>${rows.map(r=>`<div class="r"><div><b>${esc(r[0])}</b> ${esc(r[1])}${r[2]?`<small>${esc(r[2])}</small>`:''}</div>${r[3]}</div>`).join('')}</div>`;
}
function hisDraw(st){
  const el=$(st.el); if(!el) return;
  const d=st.data||{};
  if(d.error){ el.innerHTML=(st===HIS.page?'<div class="pagehd"><h1>History</h1></div>':'')+`<div class="hint">${esc(d.error)}</div>`; return; }
  const html=(st===HIS.page?`<div class="pagehd"><h1>History</h1><span class="sub">what happened to your bots, kept for ${d.days||30} days</span></div>`+(st.data?hisNeeds(d):''):'')
    +hisFilters(st)+`<div class="${st===HIS.page?'panel ':''}his">${hisList(st)}</div>`;
  if(st.html===html&&el.firstChild) return;                 // unchanged: leave the page alone (scroll, open menus)
  if(el.contains(document.activeElement)&&/^(SELECT|INPUT)$/.test(document.activeElement.tagName)&&st.html) st.wait=true;   // not under somebody's hands
  else { el.innerHTML=html; st.html=html; }
}
async function hisLoad(st){
  const p=new URLSearchParams({limit:st.n}); if(st===HIS.page) p.set('now','1');
  if(st.bot) p.set('bot',st.bot); if(st.types.length) p.set('type',st.types.join(','));
  if(st.day){ const [y,m,d]=st.day.split('-').map(Number); p.set('from',new Date(y,m-1,d)/1000); p.set('to',new Date(y,m-1,d+1)/1000); }
  const ask=p.toString(); st.ask=ask; let d;
  try{ const r=await fetch('/api/history?'+ask,{cache:'no-store'}); d=await r.json();
    if(!r.ok) d={error:r.status===404?'This box runs an older manager without the History page. Update it first.':(d&&d.error)||'Could not load the history.'};
  }catch(e){ if(st.data) return; d={error:'Could not load the history.'}; }
  if(st.ask!==ask) return;                                  // the filter changed meanwhile
  st.data=d; hisDraw(st);
}
function hisSet(w,what,v){
  const st=HIS[w];
  if(what==='bot'){ if(st===HIS.tab) return; st.bot=v; }
  else if(what==='type') st.types=st.types.includes(v)?st.types.filter(x=>x!==v):[...st.types,v];
  else if(what==='day') st.day=v;
  else { st.types=[]; st.day=''; if(st===HIS.page) st.bot=''; }
  st.n=st===HIS.tab?60:100; if(document.activeElement) document.activeElement.blur();
  hisDraw(st); hisLoad(st);
}
function hisMore(w){ const st=HIS[w]; st.n=Math.min(500,st.n+100); if(st.n>=500&&st.data) st.data.more=false; hisLoad(st); }
function hisShown(st){ const el=$(st.el); return el&&el.offsetParent!==null&&!document.hidden; }
function hisTick(){ [HIS.page,HIS.tab].forEach(st=>{ if(hisShown(st)) hisLoad(st); }); }
function hisStart(){ if(!hisTimer) hisTimer=setInterval(hisTick,15000); }
function loadHistoryView(){ HIS.page.html=''; hisDraw(HIS.page); hisLoad(HIS.page); hisStart(); }
function hisOpen(bot){ Object.assign(HIS.tab,{bot,types:[],day:'',n:60,data:null,html:'',open:new Set()}); hisDraw(HIS.tab); hisLoad(HIS.tab); hisStart(); }
