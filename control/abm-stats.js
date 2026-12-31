/* ---------- 2b2t Stats page (sidebar → 2b2t Stats) ----------
   Reads what the bots recorded into the database (Database page) through /api/stats/* (bot_stats.py). */
(function(){ if(document.getElementById('statCss')) return; const st=document.createElement('style'); st.id='statCss'; st.textContent=`
.st{--s1:#338ced;--s2:#e76624} .st.light{--s1:#257de0;--s2:#f47230}
.st .tabs{padding:0;margin:.6rem 0 1rem;overflow-x:auto} .st .tab{white-space:nowrap}
.st-bar{display:flex;gap:.45rem;flex-wrap:wrap;align-items:center;margin:0 0 1rem}
.st-bar input{width:auto;flex:0 1 260px;min-width:0;font-size:.85rem;padding:.45rem .6rem;background:var(--panel-2);color:var(--txt);border:1px solid var(--line);border-radius:8px}
.st-bar button{width:auto} .st-chip{border:1px solid var(--line);background:var(--panel);color:var(--dim);border-radius:8px;font-size:.76rem;padding:.38rem .7rem;cursor:pointer;width:auto}
.st-chip.on{border-color:var(--acc);color:var(--acc)}
.st-g{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,430px),1fr));gap:1rem;margin-bottom:1rem}
.st-g>.panel{min-width:0} .st-wait{opacity:.5;transition:opacity .15s}
.st .panel h3{justify-content:space-between} .st .hint{color:var(--dim);font-size:.8rem;line-height:1.5}
.st-leg{display:flex;flex-wrap:wrap;gap:.9rem;font-size:.75rem;font-weight:400;color:var(--dim)} .st-leg i,.st-tip i{display:inline-block;width:12px;height:3px;border-radius:2px;margin-right:.35rem;vertical-align:middle}
.st-ch{height:230px;position:relative;touch-action:pan-y} .st-ch svg{display:block;width:100%;height:100%;overflow:visible}
.st-ch text{fill:var(--dim);font-size:11px;font-family:var(--sans)} .st-ch text.v{fill:var(--txt);font-weight:600}
.st-ch .grid{stroke:var(--dim);stroke-width:1;opacity:.22} .st-ch .ln{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.st-ch .cross{stroke:var(--dim);stroke-width:1} .st-ch circle{stroke:var(--panel);stroke-width:2}
.st-tip{position:fixed;z-index:80;pointer-events:none;background:var(--panel-2);color:var(--txt);border:1px solid var(--line);border-radius:8px;padding:.45rem .6rem;font-size:.78rem;display:none;box-shadow:0 6px 20px #0006}
.st-tip small{color:var(--dim)}
.st details>summary{cursor:pointer;color:var(--dim);font-size:.76rem;margin-top:.6rem} .st-tw{max-height:260px;overflow:auto}
.st td.n,.st th.n{text-align:right;font-variant-numeric:tabular-nums} .st td.w{white-space:nowrap;color:var(--dim)} .st td{overflow-wrap:anywhere}
.st a.p{color:var(--txt);font-weight:600;cursor:pointer;text-decoration:none} .st a.p:hover{color:var(--acc);text-decoration:underline}
.st-m{padding:.4rem 0;border-bottom:1px solid #8882;font-size:.85rem;overflow-wrap:anywhere;line-height:1.45} .st-m:last-child{border-bottom:0}
.st-m small{color:var(--dim);margin-right:.55rem}
.st-names{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:.3rem .8rem;font-size:.85rem}
.st-more{margin:.8rem auto 0;display:block;width:auto} .st-hd{display:flex;align-items:baseline;gap:.7rem;flex-wrap:wrap} .st-hd h2{margin:0;font-size:1.3rem}
.st-on{color:var(--acc);font-size:.85rem}
`; document.head.appendChild(st); })();

const STP={tab:'overview',span:'24h',name:'',q:'',who:'',dead:'',find:'',d:{},busy:'',err:'',timer:null,ask:0};
const ST_TABS=[['overview','Overview'],['player','Players'],['chat','Chat'],['deaths','Deaths'],['online','Online now']];
const ST_SPANS=[['6h','6 hours'],['24h','24 hours'],['7d','7 days'],['30d','30 days'],['1y','1 year'],['all','All']];
const stN=n=>n==null?'-':Number(n).toLocaleString();
const stP=n=>n?`<a class="p" data-p="${esc(n)}">${esc(n)}</a>`:'?';
function stWhen(t){
  if(!t) return '-'; const d=new Date(t*1000), today=new Date().toDateString()===d.toDateString();
  return today?d.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'}):d.toLocaleString([],{year:d.getFullYear()===new Date().getFullYear()?undefined:'numeric',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'});
}
const stDate=t=>t?new Date(t*1000).toLocaleDateString([],{year:'numeric',month:'short',day:'numeric'}):'-';
const stFull=t=>esc(new Date(t*1000).toLocaleString());
const stAgo=t=>t?hisSpan(Date.now()/1000-t)+' ago':'-';
const stLight=()=>{ const m=getComputedStyle(document.documentElement).getPropertyValue('--panel').trim().match(/^#(..)(..)(..)$/); return !!m&&[1,2,3].reduce((a,i)=>a+parseInt(m[i],16),0)>384; };
const stTile=(k,v,sub,cls)=>`<div class="s ${cls||''}"><div class="k">${k}</div><div class="v">${v}</div>${sub?`<div class="hint">${sub}</div>`:''}</div>`;
const stTable=(head,rows,none)=>rows.length?`<table class="tbl"><tr>${head.map(h=>`<th class="${h[1]||''}">${h[0]}</th>`).join('')}</tr>${rows.map(r=>`<tr>${r.map((c,i)=>`<td class="${head[i][1]||''}">${c}</td>`).join('')}</tr>`).join('')}</table>`:`<div class="hint">${none||'Nothing recorded in this time.'}</div>`;

/* ---- charts ---- */
function stChart(host,points,names,step){
  const W=host.clientWidth||600,H=host.clientHeight||230,L=42,wide=W>300,R=!wide?10:names.length>1?88:46,T=10,B=22;
  if(points.length<2){ host.innerHTML='<div class="hint">Not enough recorded in this time yet.</div>'; return; }
  const x0=points[0][0],x1=points[points.length-1][0],top=Math.max(1,...points.map(p=>Math.max(...p.slice(1))));
  const raw=top/4,pow=Math.pow(10,Math.floor(Math.log10(raw))),st=Math.max(1,[1,2,2.5,5,10].map(m=>m*pow).find(s=>s>=raw)),ymax=Math.ceil(top/st)*st;
  const X=t=>L+(t-x0)/(x1-x0)*(W-L-R),Y=v=>T+(1-v/ymax)*(H-T-B),long=x1-x0>2*86400,year=x1-x0>300*86400;
  let s=`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${names.join(' and ')} over time">`;
  for(let v=0;v<=ymax+1e-9;v+=st) s+=`<line class="grid" x1="${L}" x2="${W-R}" y1="${Y(v)}" y2="${Y(v)}"/><text x="${L-8}" y="${Y(v)+4}" text-anchor="end">${stN(v)}</text>`;
  const ticks=W<480?2:4;
  for(let i=0;i<=ticks;i++){ const t=x0+(x1-x0)*i/ticks,d=new Date(t*1000);
    s+=`<text x="${X(t)}" y="${H-4}" text-anchor="${i?i===ticks?'end':'middle':'start'}">${esc(year?d.toLocaleDateString([],{month:'short',year:'numeric'}):long?d.toLocaleDateString([],{month:'short',day:'numeric'}):d.toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'}))}</text>`; }
  const last=points[points.length-1],ends=names.map((n,i)=>Y(last[i+1])+4);
  if(ends.length>1&&Math.abs(ends[0]-ends[1])<14){ const m=(ends[0]+ends[1])/2,up=ends[0]<=ends[1]?-7:7; ends[0]=m+up; ends[1]=m-up; const over=Math.max(...ends)-(H-B+4); if(over>0){ ends[0]-=over; ends[1]-=over; } }
  names.forEach((n,i)=>{                                    // a line stops where nothing was recorded
    const seg=points.map((p,k)=>`${!k||p[0]-points[k-1][0]>step*3?'M':'L'}${X(p[0]).toFixed(1)},${Y(p[i+1]).toFixed(1)}`).join('');
    s+=`<path class="ln" style="stroke:var(--s${i+1})" d="${seg}"/>`+(wide?`<text class="v" x="${W-R+8}" y="${ends[i]}">${stN(last[i+1])}${names.length>1?`<tspan style="font-weight:400;fill:var(--dim)"> ${n}</tspan>`:''}</text>`:'');
  });
  s+=`<g style="display:none"><line class="cross" y1="${T}" y2="${H-B}"/>${names.map((n,i)=>`<circle r="4" style="fill:var(--s${i+1})"/>`).join('')}</g></svg>`;
  host.innerHTML=s;
  const g=host.querySelector('g'),tip=stTip();
  host.onpointermove=e=>{
    const b=host.getBoundingClientRect(),px=(e.clientX-b.left)/b.width*W; let p=points[0];
    points.forEach(q=>{ if(Math.abs(X(q[0])-px)<Math.abs(X(p[0])-px)) p=q; });
    g.style.display=''; const c=g.firstChild; c.setAttribute('x1',X(p[0])); c.setAttribute('x2',X(p[0]));
    g.querySelectorAll('circle').forEach((o,i)=>{ o.setAttribute('cx',X(p[0])); o.setAttribute('cy',Y(p[i+1])); });
    tip.innerHTML=names.map((n,i)=>`<div><i style="background:${getComputedStyle(host).getPropertyValue('--s'+(i+1))}"></i><b>${stN(p[i+1])}</b> ${n}</div>`).join('')+`<small>${stFull(p[0])}</small>`;
    tip.style.display='block'; tip.style.left=Math.max(8,Math.min(e.clientX+14,innerWidth-tip.offsetWidth-8))+'px'; tip.style.top=Math.min(e.clientY+14,innerHeight-tip.offsetHeight-8)+'px';
  };
  host.onpointerleave=()=>{ g.style.display='none'; tip.style.display='none'; };
}
function stTip(){ let t=$('stTip'); if(!t){ t=document.createElement('div'); t.id='stTip'; t.className='st-tip'; document.body.appendChild(t); } return t; }
const stChartBox=(id,title,names,points)=>`<div class="panel"><h3>${title}${names.length>1?`<span class="st-leg">${names.map((n,i)=>`<span><i style="background:var(--s${i+1})"></i>${n}</span>`).join('')}</span>`:''}</h3><div class="st-ch" id="${id}"></div>
  ${points.length>1?`<details><summary>Show as table</summary><div class="st-tw">${stTable([['Time','w'],...names.map(n=>[n,'n'])],points.slice(-200).reverse().map(p=>[stWhen(p[0]),...p.slice(1).map(stN)]))}</div></details>`:''}</div>`;

/* ---- tabs ---- */
const stMsgs=(rows,none)=>rows.length?rows.map(r=>`<div class="st-m"><small title="${stFull(r.t)}">${stWhen(r.t)}</small>${r.name!==undefined?stP(r.name)+' ':''}${esc(r.chat)}</div>`).join(''):`<div class="hint">${none}</div>`;
/* the death message with the names in it as links */
function stDeath(r){
  let h=esc(r.text||''); const names=[...new Set([r.victim,r.killer].filter(n=>n&&/^\w{1,16}$/.test(n)))].sort((a,b)=>b.length-a.length);
  if(names.length) h=h.replace(new RegExp('\\b('+names.join('|')+')\\b','g'),n=>stP(n));
  return `<div class="st-m"><small title="${stFull(r.t)}">${stWhen(r.t)}</small>${h}</div>`;
}
function stOverview(d){
  const spans='<div class="st-bar">'+ST_SPANS.map(([k,l])=>`<button class="st-chip ${k===STP.span?'on':''}" data-span="${k}">${l}</button>`).join('')+'</div>';
  if(!d) return spans+'<div class="hint">loading…</div>';
  const q=d.queue,p=d.players,old=x=>x&&Date.now()/1000-x.t>900?stAgo(x.t):'';
  const board=(title,rows,label,f)=>`<div class="panel"><h3>${title}</h3>${stTable([['Player'],[label,'n']],rows.map(r=>[stP(r.name),f(r.n)]))}</div>`;
  return `<div class="sumstrip">${stTile('Regular queue',stN(q&&q.regular),old(q))}${stTile('Priority queue',stN(q&&q.prio),old(q))}${stTile('Players online',stN(p&&p.count),old(p))}${stTile('Last server restart',d.restarts[0]?stAgo(d.restarts[0]):'-',d.restarts[0]?stWhen(d.restarts[0]):'')}</div>`
    +spans+`<div class="st-g">${stChartBox('stQ','Queue length',['regular','priority'],d.queue_points)}${stChartBox('stO','Players online',['players'],d.player_points)}</div>
    <div class="st-g">${board('Most kills',d.killers,'Kills',stN)}${board('Most time played',d.playtime,'Time',hisSpan)}</div>
    <div class="panel"><h3>Your bots' last waits in the queue</h3>${stTable([['Bot'],['Queue'],['Started at','n'],['Waited','n'],['Got in','w']],d.waits.map(w=>[stP(w.name),w.prio?'priority':'regular',stN(w.pos),hisSpan(w.b-w.a),stWhen(w.b)]),'No finished waits yet.')}</div>`;
}
function stPlayer(d){
  const bar=`<div class="st-bar"><input id="stName" list="stSug" maxlength="16" placeholder="Player name" value="${esc(STP.name)}" autocomplete="off"><datalist id="stSug"></datalist><button class="go" data-go="player">Look up</button></div>`;
  if(!STP.name) return bar+'<div class="hint">See when a player was on, how long they played, what they wrote and how they died.</div>';
  if(!d) return bar+'<div class="hint">loading…</div>';
  if(!d.found) return bar+`<div class="hint">Your bots have not seen ${esc(STP.name)}.</div>`;
  const facts=[]; if(d.names.length>1) facts.push('<div class="hint">Other names: '+d.names.filter(n=>n.name!==d.name).map(n=>`${esc(n.name)} (until ${stDate(n.last)})`).join(', ')+'</div>');
  if(d.weapons.length) facts.push('<div class="hint">Kills most with: '+d.weapons.map(w=>`${esc(w.name)} (${stN(w.n)})`).join(', ')+'</div>');
  return bar+`<div class="st-hd"><h2>${esc(d.name)}</h2>${d.online?`<span class="st-on">● online${d.since?' for '+hisSpan(Date.now()/1000-d.since):''}</span>`:`<span class="hint">last seen ${stAgo(d.last)}</span>`}</div>${facts.join('')}
    <div class="sumstrip">${stTile('Time played',hisSpan(d.playtime),`joined ${stN(d.visits)} ${d.visits===1?'time':'times'}`)}${stTile('Kills',stN(d.kills))}${stTile('Deaths',stN(d.deaths))}${stTile('Chat messages',stN(d.chats))}${stTile('First seen',stDate(d.first))}</div>
    <div class="st-g"><div class="panel"><h3>Last messages${d.chats>d.recent_chats.length?'<button class="st-chip" data-all="chat">All messages</button>':''}</h3>${stMsgs(d.recent_chats,'No messages.')}</div>
    <div class="panel"><h3>Last kills and deaths${d.kills+d.deaths>d.recent_deaths.length?'<button class="st-chip" data-all="deaths">All of them</button>':''}</h3>${d.recent_deaths.map(stDeath).join('')||'<div class="hint">None.</div>'}</div></div>
    <div class="hint">Counts only what your bots saw while they were on the server.</div>`;
}
const stMore=d=>d&&d.more?'<button class="st-more" data-more="1">Show older</button>':'';
function stChat(d){
  return `<div class="st-bar"><input id="stQ1" maxlength="100" placeholder="Words in the message" value="${esc(STP.q)}"><input id="stWho" maxlength="16" placeholder="From player (optional)" value="${esc(STP.who)}"><button class="go" data-go="chat">Search</button>${STP.q||STP.who?'<button class="st-chip" data-clear="chat">✕ Clear</button>':''}</div>`
    +(d?`<div class="panel">${stMsgs(d.rows,'No messages found.')}</div>${stMore(d)}`:'<div class="hint">loading…</div>');
}
function stDeaths(d){
  return `<div class="st-bar"><input id="stDead" maxlength="16" placeholder="Player (killed or killer)" value="${esc(STP.dead)}"><button class="go" data-go="deaths">Search</button>${STP.dead?'<button class="st-chip" data-clear="deaths">✕ Clear</button>':''}</div>`
    +(d?`<div class="panel">${d.rows.map(stDeath).join('')||'<div class="hint">No deaths found.</div>'}</div>${stMore(d)}`:'<div class="hint">loading…</div>');
}
function stOnline(d){
  if(!d) return '<div class="hint">loading…</div>';
  if(!d.names.length) return `<div class="hint">No bot is keeping the list up to date right now${d.t?' (last time: '+stWhen(d.t)+')':''}. At least one recording bot has to be on 2b2t.</div>`;
  const f=STP.find.toLowerCase(),n=d.names.filter(x=>x.toLowerCase().includes(f));
  return `<div class="st-bar"><input id="stFind" placeholder="Filter" value="${esc(STP.find)}"><span class="hint" id="stCount">${stN(n.length)} players</span></div><div class="panel"><div class="st-names">${n.map(stP).join('')}</div></div>`;
}

/* ---- page ---- */
function stDraw(){
  const el=$('viewStats'); if(!el) return; const d=STP.d[STP.tab],off=STP.off;
  const body=off?`<div class="panel"><h3>No database in use yet</h3><div class="hint">This page shows what your bots saw on 2b2t: queue and player counts, chat, deaths and how long people play. ${off.found?'Your bots already record into a database. Open the Database page and choose to use it.':'Create your own database on the Database page and switch on the bots that should record.'}</div><button class="go" style="width:auto;margin-top:.8rem" onclick="showView('database')">Open the Database page</button></div>`
    :'<div class="tabs">'+ST_TABS.map(([k,l])=>`<div class="tab ${k===STP.tab?'active':''}" data-tab="${k}">${l}</div>`).join('')+'</div>'+(STP.err?`<div class="hint" style="color:var(--warn);margin-bottom:.8rem">${esc(STP.err)}</div>`:'')
      +`<div class="${STP.busy?'st-wait':''}" id="stBody">${({overview:stOverview,player:stPlayer,chat:stChat,deaths:stDeaths,online:stOnline})[STP.tab](d)}</div>`;
  const html=`<div class="pagehd"><h1>2b2t Stats</h1><span class="sub">what your bots saw on the server</span></div><div class="st ${stLight()?'light':''}">${body}</div>`;
  if(html===STP.html&&el.firstChild) return;
  const a=document.activeElement,keep=a&&el.contains(a)&&a.id?{id:a.id,at:a.selectionStart,v:a.value}:null,open=[...el.querySelectorAll('details')].map(x=>x.open);
  el.innerHTML=html; STP.html=html;
  el.querySelectorAll('details').forEach((x,i)=>{ x.open=!!open[i]&&STP.tab===STP.was; }); STP.was=STP.tab;
  if(keep&&$(keep.id)){ const i=$(keep.id); if(i.value!==keep.v) i.value=keep.v; i.focus({preventScroll:true}); try{ i.setSelectionRange(keep.at,keep.at); }catch(e){} }
  if(!off&&STP.tab==='overview'&&d) stCharts();
}
function stCharts(){ const d=STP.d.overview; if(!d||!$('stQ')) return; stTip().style.display='none'; stChart($('stQ'),d.queue_points,['regular','priority'],d.step); stChart($('stO'),d.player_points,['players'],d.step); }
function stAsk(before){
  const p=new URLSearchParams(),t=STP.tab;
  if(t==='overview') p.set('span',STP.span); if(t==='player') p.set('name',STP.name);
  if(t==='chat'){ if(STP.q) p.set('q',STP.q); if(STP.who) p.set('name',STP.who); } if(t==='deaths'&&STP.dead) p.set('name',STP.dead);
  if(before) p.set('before',before); return p;
}
async function stGet(what,p){
  const r=await fetch('/api/stats/'+what+'?'+p,{cache:'no-store'}); const d=await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(r.status===404?'This box runs an older manager without the stats page. Update it first.':d.error||'Could not load the page.'); return d;
}
async function stLoad(more){
  const t=STP.tab,n=++STP.ask; if(t==='player'&&!STP.name){ STP.busy=''; STP.err=''; stDraw(); return; }
  const cur=STP.d[t]; if(!more) STP.busy=t;
  if(!STP.quiet) stDraw(); STP.quiet=false;
  try{
    const d=await stGet(t,stAsk(more&&cur?cur.rows[cur.rows.length-1].t:0)); if(n!==STP.ask) return;
    STP.off=d.off?d:null; STP.err=''; STP.d[t]=more&&cur?{rows:[...cur.rows,...d.rows],more:d.more,older:true}:d;
  }catch(e){ if(n!==STP.ask) return; STP.err=e.message; if(!STP.d[t]&&t!=='overview') STP.d[t]=t==='player'?null:{rows:[],names:[]}; }
  STP.busy=''; stDraw();
}
function stGo(tab,set){ Object.assign(STP,set||{}); if(set) STP.d[tab]=null; STP.tab=tab; STP.err=''; if(document.activeElement) document.activeElement.blur(); stLoad(); }
function stSubmit(w){
  const v=i=>($(i)?$(i).value.trim():'');
  if(w==='player') stGo(w,{name:v('stName')}); else if(w==='chat') stGo(w,{q:v('stQ1'),who:v('stWho')}); else stGo(w,{dead:v('stDead')});
}
function stClick(e){
  const b=e.target.closest('[data-p],[data-tab],[data-span],[data-go],[data-more],[data-clear],[data-all]'); if(!b) return; const x=b.dataset;
  if(x.p){ stGo('player',{name:x.p}); scrollTo(0,0); } else if(x.tab) stGo(x.tab);
  else if(x.span){ STP.span=x.span; stLoad(); } else if(x.go) stSubmit(x.go); else if(x.more){ b.disabled=true; stLoad(true); }
  else if(x.clear) stGo(x.clear,x.clear==='chat'?{q:'',who:''}:{dead:''});
  else if(x.all){ const n=STP.d.player.name; stGo(x.all,x.all==='chat'?{q:'',who:n}:{dead:n}); scrollTo(0,0); }
}
function stInput(e){
  if(e.target.id==='stFind'){ STP.find=e.target.value; stDraw(); }
  if(e.target.id==='stName'){ clearTimeout(STP.sug); const v=e.target.value.trim(); if(v.length<3) return;
    STP.sug=setTimeout(async()=>{ try{ const d=await stGet('suggest',new URLSearchParams({q:v})); const l=$('stSug'); if(l) l.innerHTML=(d.names||[]).map(n=>`<option value="${esc(n)}">`).join(''); }catch(e){} },250); }
}
/* New data every minute on the pages that show "now"; not while somebody types or reads older entries. */
function stNext(){
  clearTimeout(STP.timer);
  STP.timer=setTimeout(async()=>{ const el=$('viewStats'); if(!el||el.offsetParent===null) return;
    const d=STP.d[STP.tab],typing=el.contains(document.activeElement)&&document.activeElement.tagName==='INPUT';
    if(!document.hidden&&!STP.busy&&!typing&&STP.tab!=='player'&&!(d&&d.older)){ STP.quiet=true; await stLoad(); } stNext(); },60000);
}
function loadStatsView(){
  const el=$('viewStats');
  if(!STP.ready){ STP.ready=true; el.addEventListener('click',stClick); el.addEventListener('input',stInput);
    el.addEventListener('keydown',e=>{ if(e.key==='Enter'&&e.target.tagName==='INPUT'&&e.target.id!=='stFind') stSubmit(STP.tab); });
    let w; addEventListener('resize',()=>{ clearTimeout(w); w=setTimeout(()=>{ if(el.offsetParent!==null&&STP.tab==='overview') stCharts(); },150); }); }
  STP.html=''; stLoad(); stNext();
}
