/* ---------- Routines tab of the bot drawer (⋯ → Routines) ----------
   Chains of jobs that wait for each other. They belong to the bot: this page reads /control/routines and changes them
   through the bot's own `routine` command. The daily start is one of the bot's timers (`tasks`). */
(function(){ if(document.getElementById('rtnCss')) return; const st=document.createElement('style'); st.id='rtnCss'; st.textContent=`
.rtn-box{border:1px solid var(--line);border-radius:10px;margin-bottom:.8rem}
.rtn-box.run{border-color:var(--acc)}
.rtn-h{display:flex;align-items:center;gap:.6rem;padding:.65rem .8rem;cursor:pointer}
.rtn-h>div{flex:1;min-width:0}
.rtn-h b{font-size:.88rem;color:var(--txt);overflow-wrap:anywhere}
.rtn-h small,.rtn-hint{display:block;color:var(--dim);font-size:.74rem;line-height:1.45;overflow-wrap:anywhere}
.rtn-h small.bad{color:var(--crash)}
.rtn-h small.on{color:var(--acc)}
.rtn-h button,.rtn-row button,.rtn-step button{width:auto}
.rtn-b{padding:0 .8rem .8rem}
.rtn-step{display:flex;gap:.55rem;align-items:flex-start;padding:.5rem 0;border-top:1px solid #ffffff0d}
.rtn-step>i{font-style:normal;font-family:var(--mono);font-size:.72rem;color:var(--dim);min-width:1.3rem;text-align:right;padding-top:.1rem}
.rtn-step.on>i{color:var(--acc);font-weight:700}
.rtn-step>div{flex:1;min-width:0}
.rtn-step b{font-weight:600;font-size:.8rem;color:var(--txt);overflow-wrap:anywhere}
.rtn-step code{display:block;font-size:.68rem;color:var(--dim);overflow-wrap:anywhere}
.rtn-step .o{display:flex;flex-wrap:wrap;gap:.35rem;margin-top:.3rem}
.rtn-step button{padding:.15rem .45rem;font-size:.72rem}
.rtn-row{display:flex;flex-wrap:wrap;gap:.45rem;align-items:center;margin-top:.55rem}
.rtn-row input,.rtn-row select,.rtn-step select{width:auto;font-size:.78rem;padding:.36rem .5rem}
.rtn-step select{font-size:.7rem;padding:.2rem .35rem;color:var(--dim)}
.rtn-row input{font-family:var(--mono);background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:7px;color-scheme:dark}
.rtn-row input:focus,.rtn-row select:focus{outline:none;border-color:var(--acc)}
.rtn-row input[type=number]{width:4.8rem}
.rtn-row input.grow{flex:1;min-width:11rem}
.rtn-row label{font-size:.76rem;color:var(--dim);min-width:5.4rem}
.rtn-sec{border-top:1px solid var(--line);margin-top:.6rem;padding-top:.1rem}
.rtn-msg{font-size:.76rem;color:var(--dim);margin-top:.5rem;overflow-wrap:anywhere}
.rtn-msg.bad{color:var(--crash)}
`; document.head.appendChild(st); })();

// [id, name, what to ask for, command, what it does]
const RTN_KINDS=[
  ['Go',[['travel','Go to a place','place','','Walks or flies there. Places are the bot\'s waypoints. You can also type coordinates.']]],
  ['Items',[
    ['craft','Craft an item','item','','Crafts until the bot has this many. This replaces the list in Auto Crafter.'],
    ['list','Craft the Auto Crafter list','','autocraft on','Crafts everything that is on the list in Auto Crafter.'],
    ['enchant','Enchant gear','','enchanter on','Uses your Auto Enchanter settings.'],
    ['kits','Build kits','','kitmaker on','Uses your Kit Builder settings.'],
    ['bundles','Make bundles','','bundlemaker on','Uses your Bundle Maker settings.'],
    ['rename','Rename items','','rename on','Uses your Renamer rules.'],
    ['regear','Refill its own gear','','regear on','Uses your Auto Regear settings.'],
    ['sort','Put things away','','sorter on','Puts what it carries into the chests around it, as set in Sorter.'],
    ['pack','Put away and pack','','sorter pack','Puts things away, then packs what is loose in the chests into shulkers.'],
    ['scan','Scan the stash','','stashscanner scan','Uses your Stash Manager settings.']]],
  ['Villagers',[
    ['trade','Trade with villagers','','trader on','Done when nothing is left to trade for now.'],
    ['roll','Roll villagers','','villagerRoller on','Uses your Villager Roller list.']]],
  ['World',[
    ['mine','Mine','','aquariusminer on','Uses your Auto Miner settings. Add a time limit if its area has no end.'],
    ['build','Build the schematic','','litematica start','Builds what is loaded in the Schematic Builder.'],
    ['highway','Build the highway','','highway start','Uses your Highway Builder settings.']]],
  ['Other',[
    ['wait','Wait','time','',''],
    ['logout','Log out','','disconnect','Best as the last step: the bot has to be in game for the next one.'],
    ['cmd','Any other command','cmd','','The next step starts right after it. If it switches something on (autofish on), a time limit keeps it on that long and switches it off again.']]]
];
const RTN_ALL=RTN_KINDS.flatMap(g=>g[1]);
const RTN_LIMITS=[[0,'until it is done'],[600,'at most 10 min'],[1800,'at most 30 min'],[3600,'at most 1 h'],[7200,'at most 2 h'],[14400,'at most 4 h'],[28800,'at most 8 h']];
const RTN={bot:null,data:null,places:[],tasks:{},names:[],why:'',open:'',news:[],key:'',timer:null,busy:false,add:{}};

function rtnUrl(p){ return '/api/instances/'+encodeURIComponent(RTN.bot)+p; }
function rtnRow(){ return (typeof INSTMAP!=='undefined'&&INSTMAP[RTN.bot])||{}; }
function rtnMsg(text,bad){ const el=$('rtnMsg'); if(el){ el.className='rtn-msg'+(bad?' bad':''); el.textContent=text||''; } }
function rtnSpan(s){ return s%86400===0?s/86400+' d':s%3600===0?s/3600+' h':s%60===0?s/60+' min':s+' s'; }
function rtnItem(id){ return id.replace(/^minecraft:/,'').replace(/_/g,' '); }
function rtnLabel(cmd){
  const known=RTN_ALL.find(k=>k[3]&&k[3].toLowerCase()===cmd.toLowerCase()); if(known) return known[1];
  let m; if(m=/^travel to (.+)$/i.exec(cmd)) return 'Go to '+m[1];
  if(m=/^autocraft clear,,autocraft add (\S+) (\d+),,autocraft on$/i.exec(cmd)) return 'Craft '+m[2]+' '+rtnItem(m[1]);
  if(m=/^wait (\d+)([smhd])$/i.exec(cmd)) return 'Wait '+m[1]+' '+{s:'s',m:'min',h:'h',d:'d'}[m[2].toLowerCase()];
  return '';
}

async function rtnOpen(bot){
  if(RTN.timer) clearInterval(RTN.timer);
  Object.assign(RTN,{bot,data:null,places:[],tasks:{},names:[],why:'',open:'',news:[],key:'',busy:false,add:{}});
  $('tabRtn').innerHTML='<div class="cap-operate" id="rtnBody"><div class="rtn-hint">loading…</div></div>';
  RTN.timer=setInterval(()=>{ if(TAB!=='rtn'||CUR!==bot||!$('drawer').classList.contains('open')){ if(RTN.bot===bot){ clearInterval(RTN.timer); RTN.timer=null; } return; } if(!RTN.busy&&!document.hidden) rtnPoll(); },2500);
  await rtnLoad();
}
async function rtnGet(p){ return fetch(rtnUrl('/control/'+p),{cache:'no-store'}).then(r=>r.status===404&&p==='routines'?{old:true}:r.json()); }
async function rtnLoad(){
  const bot=RTN.bot; let d=null,c=null,k=null;
  try{ [d,c,k]=await Promise.all(['routines','config','commands'].map(rtnGet)); }catch(e){}
  if(RTN.bot!==bot) return;
  RTN.why='';
  if(!d||d.offline||(!d.old&&!d.routines)) RTN.why=rtnRow().status==='running'?'Turn on the live viewer for this bot (👁) to see its routines.':'Start the bot to see and change its routines.';
  else if(d.old) RTN.why='Needs the next AquariusProxy version on this bot.';
  else{
    const x=(c&&c.client&&c.client.extra)||{};
    RTN.data=d; RTN.tasks=(x.tasks&&x.tasks.tasks)||{};
    RTN.places=((x.waypoints&&x.waypoints.waypoints)||[]).map(w=>w.id||w.name).filter(Boolean);
    RTN.names=(Array.isArray(k)?k:[]).map(q=>q.name).sort();
    if(d.running&&!RTN.open) RTN.open=d.running;
  }
  RTN.key=''; rtnDraw();
}
async function rtnPoll(){
  const bot=RTN.bot; if(!RTN.data) return rtnLoad();
  let d=null; try{ d=await rtnGet('routines'); }catch(e){}
  if(RTN.bot!==bot||RTN.busy) return;
  if(!d||!d.routines){ RTN.data=null; return rtnLoad(); }
  RTN.data=d; rtnDraw();
}
async function rtnSend(cmd){ RTN.busy=true; try{ return await timSend(cmd,RTN.bot); } finally{ RTN.busy=false; } }
function rtnNo(d){ return d.error||(d.title==='Not Done'||/^(Invalid|Unknown|Error)/.test(d.title||'')?(d.lines||[]).slice(1).join(' ').replace(/`/g,'')||d.title:''); }
async function rtnDo(cmd,ok){
  const bot=RTN.bot, d=await rtnSend('routine '+cmd); if(RTN.bot!==bot) return false;
  const no=rtnNo(d); if(no){ rtnMsg('✗ '+no,true); await rtnPoll(); rtnMsg('✗ '+no,true); return false; }
  await rtnPoll(); rtnMsg(ok||''); return true;
}

/* ---- drawing ---- */
function rtnList(){ const have=(RTN.data.routines||[]); return have.concat(RTN.news.filter(n=>!have.some(r=>r.name===n)).map(n=>({name:n,repeat:1,pauseSeconds:0,steps:[]}))); }
function rtnState(r){
  const d=RTN.data;
  if(d.running===r.name){
    const off=(rtnRow().conn||{}).state!=='online';
    let doing=d.doing||''; if(d.until) doing+=(doing?', ':'')+'until '+timWhen(d.until/1000);
    return ['on','Step '+d.step+' of '+r.steps.length+(r.repeat===1?'':', round '+d.round+(r.repeat?' of '+r.repeat:''))+(doing?': '+doing:off?': it goes on when the bot is in game':'')];
  }
  const l=r.last; if(!l||l.state==='running'||l.state==='waiting') return ['',''];
  const ago=jobAgo(l.endedAt)==='now'?'just now':jobAgo(l.endedAt)+' ago', why=[l.reason,l.summary].filter(Boolean).join(' · ');
  return l.state==='failed'?['bad','⚠ Stopped early '+ago+': '+why]:l.state==='finished'?['','✔ Finished '+ago+(/^every step is done$/.test(l.reason)?(l.summary?', '+l.summary:''):': '+why)]:['','Stopped '+ago];
}
function rtnDraw(){
  const el=$('rtnBody'); if(!el) return;
  const intro='<div class="rtn-hint" style="margin-bottom:.8rem">A routine runs jobs one after the other. Each step starts when the job before it is done.</div>';
  if(RTN.why){ el.innerHTML=intro+'<div class="rtn-box"><div class="rtn-h" style="cursor:default"><small>'+esc(RTN.why)+'</small></div></div>'; RTN.key=''; return; }
  const list=rtnList(), run=RTN.data.running;
  const key=JSON.stringify([RTN.open,run,RTN.data.step,RTN.tasks,RTN.places,list.map(r=>[r.name,r.repeat,r.pauseSeconds,r.steps])]);
  if(key!==RTN.key){
    RTN.key=key;
    el.innerHTML=intro+list.map((r,i)=>rtnCard(r,i,run)).join('')
      +'<div class="rtn-row"><input class="grow" id="rtnNew" maxlength="24" placeholder="name of a new routine, such as supplies" autocomplete="off" spellcheck="false" onkeydown="if(event.key===\'Enter\')rtnCreate()"><button onclick="rtnCreate()">New routine</button></div><div class="rtn-msg" id="rtnMsg"></div>';
    rtnKind();
  }
  list.forEach((r,i)=>{ const s=$('rtnS'+i); if(!s) return; const [cls,t]=rtnState(r); s.className=cls; s.textContent=t; s.style.display=t?'':'none'; });
}
function rtnCard(r,i,run){
  const on=run===r.name, open=RTN.open===r.name, n=r.steps.length;
  const often=(r.repeat===1?'':r.repeat?', '+r.repeat+' rounds':', until you stop it')+(rtnDaily(r.name)?', every day at '+rtnDaily(r.name):'');
  return '<div class="rtn-box'+(on?' run':'')+'"><div class="rtn-h" onclick="rtnToggle('+i+')"><div><b>'+esc(r.name)+'</b><small>'+(n===1?'1 step':n+' steps')+often+'</small><small id="rtnS'+i+'"></small></div>'
    +(on?'<button onclick="event.stopPropagation();rtnDo(\'skip\',\'✓ skipped\')" title="Switch this step\'s job off and go on with the next step">Skip step</button><button class="danger" onclick="event.stopPropagation();rtnDo(\'stop\',\'✓ stopped\')">Stop</button>'
      :n?'<button class="go" '+(run?'disabled title="Another routine is running"':'')+' onclick="event.stopPropagation();rtnStart('+i+')">Start</button>':'')+'</div>'
    +(open?'<div class="rtn-b">'+r.steps.map((s,k)=>rtnStep(r,i,s,k,on)).join('')+(on?'<div class="rtn-msg">Stop it to change it.</div>':rtnEdit(r,i))+'</div>':'')+'</div>';
}
function rtnStep(r,i,s,k,on){
  const label=rtnLabel(s.command), wait=/^wait \d/i.test(s.command), here=on&&RTN.data.step===k+1;
  const limits=RTN_LIMITS.some(l=>l[0]===s.limitSeconds)?RTN_LIMITS:RTN_LIMITS.concat([[s.limitSeconds,'at most '+rtnSpan(s.limitSeconds)]]);
  const sel=(list,v,what)=>'<select '+(on?'disabled ':'')+'onchange="rtnOpt('+i+','+k+',\''+what+'\',this.value)">'+list.map(([a,b])=>'<option value="'+a+'"'+(a===v?' selected':'')+'>'+b+'</option>').join('')+'</select>';
  return '<div class="rtn-step'+(here?' on':'')+'"><i>'+(here?'▶':k+1)+'</i><div><b>'+esc(label||s.command)+'</b>'+(label&&/^(Craft \d|Go to)/.test(label)===false&&!wait?'<code>'+esc(s.command)+'</code>':'')
    +(wait?'':'<div class="o">'+sel(limits,s.limitSeconds,'limit')+sel([['stop','if it fails: stop'],['next','if it fails: go on']],s.skipOnFail?'next':'stop','onfail')+'</div>')+'</div>'
    +(on?'':'<button title="Start from this step" '+(RTN.data.running?'disabled':'')+' onclick="rtnStart('+i+','+(k+1)+')">▶</button><button title="Up" '+(k?'':'disabled')+' onclick="rtnMove('+i+','+k+',-1)">▲</button><button title="Down" '+(k<r.steps.length-1?'':'disabled')+' onclick="rtnMove('+i+','+k+',1)">▼</button><button class="danger" title="Remove" onclick="rtnDrop('+i+','+k+')">✕</button>')+'</div>';
}
function rtnEdit(r,i){
  const a=RTN.add, items=((window.ABMItems&&ABMItems.all)||(typeof ACR_ITEMS!=='undefined'?ACR_ITEMS:[]));
  const list=(id,v)=>'<datalist id="'+id+'">'+v.map(x=>'<option value="'+esc(x)+'">').join('')+'</datalist>', keep=n=>'oninput="RTN.add.'+n+'=this.value" onkeydown="if(event.key===\'Enter\')rtnAdd('+i+')"';
  const at=rtnDaily(r.name), p=r.pauseSeconds, u=p&&p%3600===0?'h':'m';
  return '<div class="rtn-row rtn-sec"><label>Add a step</label><select id="rtnK" onchange="RTN.add.kind=this.value;rtnKind()">'+RTN_KINDS.map(([g,ks])=>'<optgroup label="'+g+'">'+ks.map(k=>'<option value="'+k[0]+'"'+(a.kind===k[0]?' selected':'')+'>'+k[1]+'</option>').join('')+'</optgroup>').join('')+'</select>'
    +'<input id="rtnPlace" list="rtnPlaces" placeholder="'+(RTN.places.length?'place, or x z':'x z')+'" value="'+esc(a.place||'')+'" autocomplete="off" '+keep('place')+'>'+list('rtnPlaces',RTN.places)
    +'<input id="rtnItem" list="rtnItems" placeholder="item, such as torch" value="'+esc(a.item||'')+'" autocomplete="off" '+keep('item')+'>'+list('rtnItems',items)
    +'<input type="number" id="rtnN" min="1" value="'+esc(a.n||'64')+'" '+keep('n')+'><select id="rtnU" onchange="RTN.add.u=this.value"><option value="s">seconds</option><option value="m" selected>minutes</option><option value="h">hours</option></select>'
    +'<input class="grow" id="rtnCmd" list="rtnCmds" placeholder="command" value="'+esc(a.cmd||'')+'" autocomplete="off" spellcheck="false" '+keep('cmd')+'>'+list('rtnCmds',RTN.names)
    +'<button class="go" onclick="rtnAdd('+i+')">Add</button></div><div class="rtn-hint" id="rtnWhat" style="margin-top:.35rem"></div>'
    +(r.steps.length?'<div class="rtn-row rtn-sec"><label>How often</label><select id="rtnRep" onchange="rtnOften('+i+')"><option value="1">once</option><option value="n"'+(r.repeat>1?' selected':'')+'>a number of rounds</option><option value="0"'+(r.repeat===0?' selected':'')+'>until I stop it</option></select>'
      +'<input type="number" id="rtnRounds" min="2" max="100000" value="'+(r.repeat>1?r.repeat:2)+'" onchange="rtnOften('+i+')" style="'+(r.repeat>1?'':'display:none')+'">'
      +(r.repeat===1?'':'<span class="rtn-hint">with a pause of</span><input type="number" id="rtnPause" min="0" max="9999" value="'+(p?Math.round(p/(u==='h'?3600:60)*100)/100:0)+'" onchange="rtnPauseSet('+i+')"><select id="rtnPauseU" onchange="rtnPauseSet('+i+')"><option value="m">minutes</option><option value="h"'+(u==='h'?' selected':'')+'>hours</option></select>')+'</div>'
      +'<div class="rtn-row"><label>Every day at</label><input type="time" id="rtnAt" value="'+esc(at)+'"><button onclick="rtnDailySet('+i+',$(\'rtnAt\').value)">'+(at?'Change':'Set')+'</button>'+(at?'<button onclick="rtnDailySet('+i+',\'\')">Off</button>':'')+'<span class="rtn-hint">Server time is '+timHere()+'.</span></div>':'')
    +'<div class="rtn-row rtn-sec">'+(r.steps.length?'<button onclick="rtnRename('+i+')">Rename</button>':'')+'<button class="danger" onclick="rtnDel('+i+')">Delete routine</button></div>';
}
function rtnKind(){
  const s=$('rtnK'); if(!s) return;
  const k=RTN_ALL.find(x=>x[0]===s.value), ask=k[2], show=(id,on)=>{ $(id).style.display=on?'':'none'; };
  show('rtnPlace',ask==='place'); show('rtnItem',ask==='item'); show('rtnN',ask==='item'||ask==='time'); show('rtnU',ask==='time'); show('rtnCmd',ask==='cmd');
  if(RTN.add.u) $('rtnU').value=RTN.add.u;
  $('rtnWhat').textContent=k[4];
}
function rtnToggle(i){ const r=rtnList()[i]; if(!r) return; RTN.open=RTN.open===r.name?'':r.name; RTN.add={}; rtnDraw(); }

/* ---- changing ---- */
function rtnCreate(){
  const n=$('rtnNew').value.trim().toLowerCase().replace(/\s+/g,'-');
  if(!/^[a-z0-9_-]{1,24}$/.test(n)){ rtnMsg('✗ Letters, digits, - and _ only, up to 24',true); return; }
  if(rtnList().some(r=>r.name===n)){ rtnMsg('✗ There is already one with this name',true); return; }
  RTN.news.push(n); RTN.open=n; RTN.add={}; rtnDraw(); rtnMsg('Add its first step. It is saved with it.');
}
function rtnCommand(){
  const k=RTN_ALL.find(x=>x[0]===$('rtnK').value), n=parseInt($('rtnN').value,10);
  if(k[2]==='place'){ const p=$('rtnPlace').value.trim().replace(/[,\s]+/g,' '); if(!p) throw 'Pick a place';
    if(!/^-?\d+( -?\d+){1,2}$/.test(p)&&!RTN.places.some(x=>x.toLowerCase()===p.toLowerCase())) throw 'No place called '+p+'. Places are the bot\'s waypoints, or type x z.'; return 'travel to '+p; }
  if(k[2]==='item'){
    const it=$('rtnItem').value.trim().toLowerCase().replace(/^minecraft:/,'').replace(/\s+/g,'_'); if(!/^[a-z0-9_]+$/.test(it)) throw 'Pick an item';
    if(!(n>=1&&n<=99999)) throw 'How many?'; return 'autocraft clear,,autocraft add '+it+' '+n+',,autocraft on';
  }
  if(k[2]==='time'){ if(!(n>=1&&n<=9999)) throw 'How long?'; return 'wait '+n+$('rtnU').value; }
  if(k[2]==='cmd'){ const c=$('rtnCmd').value.trim().replace(/^[./!]+/,''); if(!c) throw 'Type a command'; return c; }
  return k[3];
}
async function rtnAdd(i){
  const r=rtnList()[i]; let c; try{ c=rtnCommand(); }catch(e){ rtnMsg('✗ '+e,true); return; }
  const kind=$('rtnK').value, was=RTN.add; RTN.add={kind,u:was.u};
  if(!await rtnDo('add '+r.name+' '+c,'✓ added')){ RTN.add=was; return; }
  RTN.news=RTN.news.filter(n=>n!==r.name);
}
function rtnOpt(i,k,what,v){ return rtnDo(what+' '+rtnList()[i].name+' '+(k+1)+' '+(what==='limit'?(v==='0'?'off':v%60===0&&v/60<1e5?v/60+'m':v+'s'):v),'✓ saved'); }
function rtnMove(i,k,by){ return rtnDo('move '+rtnList()[i].name+' '+(k+1)+' '+(k+1+by)); }
function rtnDrop(i,k){ return rtnDo('remove '+rtnList()[i].name+' '+(k+1),'✓ removed'); }
function rtnOften(i){
  const v=$('rtnRep').value, n=v==='n'?parseInt($('rtnRounds').value,10):+v;
  if(v==='n'&&!(n>=2&&n<=100000)){ rtnMsg('✗ 2 rounds or more',true); return; }
  return rtnDo('repeat '+rtnList()[i].name+' '+(n||'forever'),'✓ saved');
}
function rtnPauseSet(i){
  const s=Math.round(parseFloat($('rtnPause').value)*($('rtnPauseU').value==='h'?3600:60)); if(!(s>=0)){ rtnMsg('✗ How long?',true); return; }
  return rtnDo('pause '+rtnList()[i].name+' '+(s?(s%60?s+'s':s/60+'m'):'off'),'✓ saved');
}
function rtnStart(i,step){ return rtnDo('start '+rtnList()[i].name+(step?' '+step:''),(rtnRow().conn||{}).state==='online'?'✓ started':'✓ It starts as soon as the bot is in game.'); }

/* ---- every day at ---- */
function rtnTask(name){ return 'routine-'+name; }
function rtnDaily(name){ const t=RTN.tasks[rtnTask(name)], d=(t&&t.condition&&t.condition.data)||{}; return String(d.time||'').slice(0,5); }
async function rtnTasks(){ const bot=RTN.bot, c=await rtnGet('config').catch(()=>null); if(RTN.bot===bot&&c&&c.client) RTN.tasks=((c.client.extra||{}).tasks||{}).tasks||{}; }
async function rtnDailyPut(name,at){
  if(RTN.tasks[rtnTask(name)]) await rtnSend('tasks del '+rtnTask(name));
  if(!at) return '';
  const d=await rtnSend('tasks add daily '+rtnTask(name)+' '+at.slice(0,5)+' routine start '+name);
  return d.error||(d.title==='Task Added'?'':(d.lines||[]).slice(1).join(' ').replace(/`/g,'')||'the bot refused it');
}
async function rtnDailySet(i,at){
  const bot=RTN.bot, r=rtnList()[i]; if(!at&&!rtnDaily(r.name)){ rtnMsg('✗ Pick a time',true); return; }
  const no=await rtnDailyPut(r.name,at); if(RTN.bot!==bot) return;
  await rtnTasks(); rtnDraw(); rtnMsg(no?'✗ '+no:at?'✓ It starts every day at '+at.slice(0,5)+'. If the bot is offline then, it starts when it is in game.':'✓ off',!!no);
}
async function rtnRename(i){
  const r=rtnList()[i], at=rtnDaily(r.name), n=(prompt('New name',r.name)||'').trim().toLowerCase().replace(/\s+/g,'-'); if(!n||n===r.name) return;
  RTN.open=n; if(!await rtnDo('rename '+r.name+' '+n,'✓ renamed')){ RTN.open=r.name; RTN.key=''; const m=$('rtnMsg').textContent; rtnDraw(); rtnMsg(m,true); return; }
  if(at){ await rtnDailyPut(r.name,''); await rtnDailyPut(n,at); await rtnTasks(); rtnDraw(); rtnMsg('✓ renamed'); }
}
async function rtnDel(i){
  const r=rtnList()[i];
  if(!r.steps.length&&RTN.news.includes(r.name)){ RTN.news=RTN.news.filter(n=>n!==r.name); rtnDraw(); return; }
  if(!confirm('Delete the routine "'+r.name+'"?')) return;
  if(rtnDaily(r.name)){ await rtnDailyPut(r.name,''); await rtnTasks(); }
  await rtnDo('del '+r.name,'✓ deleted');
}
