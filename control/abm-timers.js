/* ---------- Timers tab of the bot drawer (⋯ → Timers) ----------
   Crash restart and the restart timer belong to the manager. Commands on a timer and online times belong to the bot:
   they are its own `tasks` and `activeHours`, read from its live config and changed through its console commands. */
(function(){ if(document.getElementById('timCss')) return; const st=document.createElement('style'); st.id='timCss'; st.textContent=`
.tim-box{border:1px solid var(--line);border-radius:10px;padding:.7rem .8rem;margin-bottom:.9rem}
.tim-h{display:flex;align-items:center;gap:.7rem;font-weight:600;font-size:.88rem;color:var(--txt)}
.tim-h span{flex:1}
.tim-box .hint,#timBot>.hint{margin:.3rem 0 .5rem;color:var(--dim);font-size:.76rem;line-height:1.45}
.tim-row{display:flex;flex-wrap:wrap;gap:.45rem;align-items:center;margin-top:.45rem}
.tim-row input,.tim-row select{width:auto;font-size:.78rem;padding:.36rem .5rem}
.tim-row input{font-family:var(--mono);background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:7px;color-scheme:dark}
.tim-row input:focus,.tim-row select:focus{outline:none;border-color:var(--acc)}
.tim-row input[type=number]{width:4.6rem}
.tim-row input.grow{flex:1;min-width:12rem}
.tim-row button{width:auto}
.tim-day{border:1px solid var(--line);background:var(--panel);color:var(--dim);border-radius:7px;font-size:.7rem;padding:.3rem .5rem;cursor:pointer}
.tim-day.on{border-color:var(--acc);color:var(--acc)}
.tim-item{display:flex;gap:.6rem;align-items:center;padding:.45rem 0;border-top:1px solid #ffffff0d}
.tim-item>div{flex:1;min-width:0}
.tim-item code{display:block;overflow-wrap:anywhere;font-size:.76rem;color:var(--txt)}
.tim-item small{color:var(--dim);font-size:.7rem}
.tim-item button{width:auto}
.tim-msg{font-size:.76rem;color:var(--dim);margin-top:.45rem;overflow-wrap:anywhere}
.tim-msg.bad{color:var(--crash)}
.tim-times{display:flex;flex-wrap:wrap;gap:.4rem;margin:.5rem 0}
.tim-times button{width:auto;font-family:var(--mono);font-size:.76rem;padding:.25rem .55rem}
`; document.head.appendChild(st); })();

const TIM_DAYS=['Sun','Mon','Tue','Wed','Thu','Fri','Sat'];
const TIM_EVENTS={online:'When it gets in game',connect:'When it logs in (also in the queue)',disconnect:'When it disconnects',death:'When it dies',playerConnect:'When someone connects to the bot',playerDisconnect:'When someone leaves the bot'};
const TIM_CLASS={ClientOnlineEvent:'online',ClientConnectEvent:'connect',ClientDisconnectEvent:'disconnect',ClientDeathEvent:'death',PlayerConnectedEvent:'playerConnect',PlayerDisconnectedEvent:'playerDisconnect'};
const TIM={bot:null,tasks:null,hours:null,why:'',can:false,names:[]};

function timRow(){ return (typeof INSTMAP!=='undefined'&&INSTMAP[TIM.bot])||{}; }
function timUrl(p){ return '/api/instances/'+encodeURIComponent(TIM.bot)+p; }
function timOffset(){ return HOST&&HOST.utc_offset!=null?HOST.utc_offset:-new Date().getTimezoneOffset()*60; }
function timHere(){ return new Date(Date.now()+timOffset()*1000).toISOString().slice(11,16); }    // the bot machine's clock
function timWhen(epoch){
  const d=new Date((epoch+timOffset())*1000), n=new Date(Date.now()+timOffset()*1000), day=x=>Math.floor(x/864e5), k=day(d)-day(n);
  return (k===0?'today':k===1?'tomorrow':TIM_DAYS[d.getUTCDay()]+' '+d.toISOString().slice(5,10))+' at '+d.toISOString().slice(11,16);
}
function timMsg(id,text,bad){ const el=$(id); if(!el) return; el.className='tim-msg'+(bad?' bad':''); el.textContent=text||''; }

async function timOpen(bot){
  Object.assign(TIM,{bot,tasks:null,hours:null,why:'',can:false,names:[]});
  $('tabTim').innerHTML='<div class="cap-config" id="timCrash"></div><div class="cap-config" id="timRestart"></div><div class="cap-operate" id="timBot"><div class="hint">loading…</div></div>';
  timCrashDraw(); timRestartDraw();
  await timLoad();
}

/* ---- crash restart ---- */
function timCrashDraw(){
  const c=timRow().crash_restart||{enabled:false,max_tries:3};
  $('timCrash').innerHTML='<div class="tim-box"><div class="tim-h"><span>Restart after a crash</span><div class="tgl '+(c.enabled?'on':'')+'" id="timCrashOn" onclick="timCrashSave(!this.classList.contains(\'on\'))"></div></div>'
    +'<div class="hint">If the bot\'s program dies, the manager starts it again and puts it back in game. You get an alert if notifications are on. A bot you stopped stays stopped.</div>'
    +'<div class="tim-row"><span class="hint" style="margin:0">Try up to</span><input type="number" min="1" max="20" id="timTries" value="'+c.max_tries+'" onchange="timCrashSave()"><span class="hint" style="margin:0">times in a row, then leave it off and tell me</span></div>'
    +'<div class="tim-msg" id="timCrashMsg"></div></div>';
}
async function timCrashSave(on){
  const body={max_tries:parseInt($('timTries').value,10)}; if(on!==undefined) body.enabled=on;
  if(!(body.max_tries>=1&&body.max_tries<=20)){ timMsg('timCrashMsg','✗ 1 to 20',true); return; }
  const bot=TIM.bot, d=await api(timUrl('/crash_restart'),'POST',body).catch(()=>({error:'no reply from the manager'}));
  if(TIM.bot!==bot) return;
  if(d.error){ timMsg('timCrashMsg','✗ '+d.error,true); return; }
  if(INSTMAP[bot]) INSTMAP[bot].crash_restart=d.crash_restart;
  timCrashDraw(); timMsg('timCrashMsg','✓ saved'); refreshFresh();
}

/* ---- restart timer ---- */
function timRestartDraw(){
  const t=timRow().restart_timer, days=(t&&t.days)||[];
  $('timRestart').innerHTML='<div class="tim-box"><div class="tim-h"><span>Restart on a schedule</span><div class="tgl '+(t?'on':'')+'" id="timRsOn" onclick="timRestartSave(!this.classList.contains(\'on\'))"></div></div>'
    +'<div class="hint">When the time comes, the manager waits until the bot is offline (kicked or disconnected), so a restart never costs it its place in the queue.</div>'
    +'<div class="tim-row"><input type="time" id="timRsAt" value="'+esc((t&&t.at)||'04:00')+'" onchange="timRestartEdit()">'
    +[1,2,3,4,5,6,0].map(d=>'<button class="tim-day '+(!days.length||days.includes(d)?'on':'')+'" data-d="'+d+'" onclick="this.classList.toggle(\'on\');timRestartEdit()">'+TIM_DAYS[d]+'</button>').join('')+'</div>'
    +'<div class="tim-msg" id="timRsMsg">'+(t?(t.waiting?'⏳ Waiting for the bot to go offline.':(t.next?'Next: '+timWhen(t.next)+'.':''))+' ':'')+'Server time is '+timHere()+'.</div></div>';
}
function timRestartEdit(){ if($('timRsOn').classList.contains('on')) timRestartSave(true); }
async function timRestartSave(on){
  let body={};
  if(on){
    const days=[...document.querySelectorAll('#timRestart .tim-day.on')].map(b=>+b.dataset.d);
    if(!days.length){ timMsg('timRsMsg','✗ pick at least one day',true); return; }
    if(!$('timRsAt').value){ timMsg('timRsMsg','✗ pick a time',true); return; }
    body={at:$('timRsAt').value.slice(0,5),days};
  }
  const bot=TIM.bot, d=await api(timUrl('/restart_timer'),'POST',body).catch(()=>({error:'no reply from the manager'}));
  if(TIM.bot!==bot) return;
  if(d.error){ timMsg('timRsMsg','✗ '+d.error,true); return; }
  if(INSTMAP[bot]) INSTMAP[bot].restart_timer=d.restart_timer;
  timRestartDraw(); refreshFresh();
}

/* ---- the bot's own timers ---- */
async function timSend(cmd,bot){
  try{
    const r=await fetch('/api/instances/'+encodeURIComponent(bot||TIM.bot)+'/control/command',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({command:cmd})});
    let d; try{ d=await r.json(); }catch(e){ d={error:'HTTP '+r.status}; }
    if(d.offline) d.error='the bot didn\'t answer';
    if(r.status===403) d.error=d.error==='control disabled'?'control is off on this bot':'your role may not send commands to this bot';
    if(d.error===true) d.error=(d.lines||[]).join(' ');
    return d;
  }catch(e){ return {error:'no reply from the manager'}; }
}
async function timLoad(){
  const bot=TIM.bot; let c=null, cmds=null;
  try{ [c,cmds]=await Promise.all(['/control/config','/control/commands'].map(p=>fetch(timUrl(p),{cache:'no-store'}).then(r=>r.json()))); }catch(e){}
  if(TIM.bot!==bot) return;
  TIM.why='';
  if(!c||c.offline||!c.client) TIM.why=timRow().status==='running'?'Turn on the live viewer for this bot (👁) to set these.':'Start the bot to see and change these.';
  else{
    const x=c.client.extra||{};
    TIM.tasks=(x.tasks&&x.tasks.tasks)||{};
    TIM.hours=(x.utility&&x.utility.actions&&x.utility.actions.activeHours)||x.activeHours||null;
    const list=Array.isArray(cmds)?cmds:[];
    TIM.names=list.map(k=>k.name).sort();
    TIM.can=list.some(k=>k.name==='tasks'&&(k.usage||[]).some(u=>/add daily/.test(u)));
  }
  timBotDraw();
}
function timDur(iso){
  const m=/^PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?$/.exec(iso||''); if(!m) return iso||'';
  const h=+(m[1]||0), d=Math.floor(h/24), p=[];
  if(d) p.push(d+(d===1?' day':' days')); if(h%24) p.push(h%24+' h'); if(+m[2]) p.push(+m[2]+' min'); if(+m[3]) p.push(+m[3]+' s');
  return p.join(' ')||'0 s';
}
function timSecs(iso){ const m=/^PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?$/.exec(iso||''); return m?(+(m[1]||0))*3600+(+(m[2]||0))*60+(+(m[3]||0)):0; }
function timDesc(t){
  const c=t.condition||{}, d=c.data||{}, once=t.continuation&&t.continuation.type==='OnceContinuation';
  if(c.type==='DailyCondition') return 'Every day at '+String(d.time||'').slice(0,5);
  if(c.type==='EventCondition'){ const e=TIM_CLASS[String(d.eventName||'').split('.').pop()]; return (TIM_EVENTS[e]||d.eventName||'?')+(once?', next time only':''); }
  if(c.type==='IntervalCondition'){
    const start=Date.parse(d.startTime)/1000, iv=timSecs(d.interval);
    if(once) return 'Once, '+timWhen(start+iv);
    let next=start+iv; const now=Date.now()/1000; if(iv>0&&next<now) next+=Math.ceil((now-next)/iv)*iv;
    return 'Every '+timDur(d.interval)+(iv>=60?', next '+timWhen(next):'');
  }
  return 'Unknown timer';
}
function timBotDraw(){
  const el=$('timBot'); if(!el) return;
  if(TIM.why){ el.innerHTML='<div class="tim-box"><div class="tim-h"><span>Commands and online times</span></div><div class="hint">'+esc(TIM.why)+'</div></div>'; return; }
  if(!TIM.can){    // versions without `tasks add daily` also stop answering live settings requests while an event task is saved
    el.innerHTML='<div class="tim-box"><div class="tim-h"><span>Commands on a timer</span></div><div class="hint">Needs the next AquariusProxy version on this bot.</div></div>'+timHoursHtml(); return;
  }
  const ids=Object.keys(TIM.tasks);
  const items=ids.map((id,k)=>{ const t=TIM.tasks[id]||{}, cmd=(t.action&&t.action.data&&t.action.data.command)||'?';
    return '<div class="tim-item"><div><code>'+esc(cmd)+'</code><small>'+esc(timDesc(t))+'</small></div>'
      +'<button onclick="timRun('+k+')" title="Send this command to the bot right now">Run now</button><button class="danger" onclick="timDel('+k+')">Delete</button></div>'; }).join('')
    ||'<div class="hint">None yet.</div>';
  const kinds=[['daily','Every day at'],['every','Every'],['once','Once, in']].concat(Object.entries(TIM_EVENTS));
  el.innerHTML='<div class="tim-box"><div class="tim-h"><span>Commands on a timer</span></div>'
    +'<div class="hint">The bot runs these by itself, also when the manager is closed. Commands that only the owner may use (such as <code>update</code>) don\'t work here.</div>'+items
    +'<div class="tim-row"><select id="timKind" onchange="timKindSync()">'+kinds.map(([v,l])=>'<option value="'+v+'">'+esc(l)+'</option>').join('')+'</select>'
    +'<input type="time" id="timAt" value="08:00"><input type="number" id="timN" min="1" value="2"><select id="timU"><option value="m">minutes</option><option value="h" selected>hours</option><option value="d">days</option></select>'
    +'<select id="timRep"><option value="repeat">every time</option><option value="once">next time only</option></select></div>'
    +'<div class="tim-row"><input class="grow" id="timCmd" list="timCmds" placeholder="command, such as stashscanner scan" autocomplete="off" spellcheck="false" onkeydown="if(event.key===\'Enter\')timAdd()">'
    +'<datalist id="timCmds">'+TIM.names.map(n=>'<option value="'+esc(n)+'">').join('')+'</datalist><button class="go" onclick="timAdd()">Add</button></div>'
    +'<div class="tim-msg" id="timMsg"></div></div>'+timHoursHtml();
  timKindSync();
}
function timKindSync(){
  const k=$('timKind').value, dur=k==='every'||k==='once', show=(id,on)=>{ $(id).style.display=on?'':'none'; };
  show('timAt',k==='daily'); show('timN',dur); show('timU',dur); show('timRep',!!TIM_EVENTS[k]);
  timMsg('timMsg',k==='daily'?'Server time is '+timHere()+'.':'');
}
function timId(cmd){
  const base=(cmd.split(/\s+/)[0].toLowerCase().replace(/[^a-z0-9]/g,'')||'timer').slice(0,20);
  let n=1; while(TIM.tasks[base+n]) n++; return base+n;
}
async function timAdd(){
  const cmd=$('timCmd').value.trim().replace(/^[./!]+/,''), k=$('timKind').value;
  if(!cmd){ timMsg('timMsg','✗ type a command',true); return; }
  const id=timId(cmd), n=parseInt($('timN').value,10), dur=n+$('timU').value; let line;
  if(k==='daily'){
    if(!$('timAt').value){ timMsg('timMsg','✗ pick a time',true); return; }
    line='daily '+id+' '+$('timAt').value.slice(0,5);
  }else if(k==='every'||k==='once'){
    if(!(n>=1&&n<=999)){ timMsg('timMsg','✗ pick a number from 1 to 999',true); return; }
    line=k==='once'?'timed '+id+' '+dur:'interval '+id+' '+dur+' '+dur;
  }else line='event '+id+' '+k+' '+$('timRep').value;
  const bot=TIM.bot; timMsg('timMsg','adding…');
  const d=await timSend('tasks add '+line+' '+cmd);
  if(TIM.bot!==bot) return;
  if(d.error||d.title!=='Task Added'){ timMsg('timMsg','✗ '+(d.error||(d.lines||[]).slice(1).join(' ').replace(/`/g,'')),true); return; }
  await timLoad(); timMsg('timMsg','✓ added');
}
async function timDel(k){
  const id=Object.keys(TIM.tasks)[k], bot=TIM.bot; if(id===undefined||!confirm('Delete this timer?')) return;
  const d=await timSend('tasks del '+id); if(TIM.bot!==bot) return;
  if(d.error){ timMsg('timMsg','✗ '+d.error,true); return; }
  await timLoad();
}
async function timRun(k){
  const t=TIM.tasks[Object.keys(TIM.tasks)[k]], bot=TIM.bot; if(!t) return;
  const d=await timSend(t.action.data.command); if(TIM.bot!==bot) return;
  timMsg('timMsg',(d.error?'✗ '+d.error:'✓ '+(d.lines||[]).join(' · ').replace(/[`*]/g,'').slice(0,300)),!!d.error);
}

/* ---- online at set times ---- */
function timZone(){ try{ return Intl.DateTimeFormat().resolvedOptions().timeZone||'Universal'; }catch(e){ return 'Universal'; } }
function timHoursHtml(){
  const h=TIM.hours; if(!h) return '';
  const z=h.timeZoneId||'Universal', mine=timZone(), times=(h.activeTimes||[]).map(t=>String(t.hour).padStart(2,'0')+':'+String(t.minute).padStart(2,'0')).sort();
  return '<div class="tim-box"><div class="tim-h"><span>Online at set times</span><div class="tgl '+(h.enabled?'on':'')+'" onclick="timHours(\'activeHours '+(h.enabled?'off':'on')+'\')"></div></div>'
    +'<div class="hint">The bot starts queuing early enough to be in game at these times. If it\'s already online then, it logs out and queues again for a fresh session, unless the account has priority queue.</div>'
    +'<div class="tim-times">'+(times.map(t=>'<button onclick="timHours(\'activeHours del '+t+'\')" title="Remove">'+t+' ✕</button>').join('')||'<span class="hint" style="margin:0">No times yet.</span>')+'</div>'
    +'<div class="tim-row"><input type="time" id="timHAt"><button onclick="timHourAdd()">Add time</button><span class="hint" style="margin:0">Time zone: '+esc(z)+'</span>'
    +(z!==mine?'<button onclick="timHours(\'activeHours timezone '+esc(mine)+'\')">Use '+esc(mine)+'</button>':'')+'</div><div class="tim-msg" id="timHMsg"></div></div>';
}
function timHourAdd(){ const v=$('timHAt').value.slice(0,5); if(!v){ timMsg('timHMsg','✗ pick a time',true); return; } timHours('activeHours add '+v); }
async function timHours(cmd){
  const bot=TIM.bot, d=await timSend(cmd); if(TIM.bot!==bot) return;
  if(d.error||/^Invalid/.test(d.title||'')){ timMsg('timHMsg','✗ '+(d.error||d.title),true); return; }
  await timLoad();
}
