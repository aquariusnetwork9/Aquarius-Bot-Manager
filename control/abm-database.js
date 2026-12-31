/* ---------- Database page (sidebar → Database), owner and admins only ----------
   /api/database (bot_database.py): a private PostgreSQL the bots record 2b2t into. ABM runs it, or it uses an existing one. */
(function(){ if(document.getElementById('dbCss')) return; const st=document.createElement('style'); st.id='dbCss'; st.textContent=`
.db .panel{margin:1rem 0}
.db h3{margin:0 0 .35rem;font-size:.95rem;color:var(--txt)}
.db p{margin:.3rem 0 .7rem;color:var(--dim);font-size:.84rem;line-height:1.5;max-width:46rem}
.db-form{display:flex;flex-wrap:wrap;gap:.6rem;align-items:flex-end}
.db-form label{display:block;min-width:0;max-width:100%;font-size:.72rem;color:var(--dim)}
.db-form input,.db-form select{display:block;width:13rem;max-width:100%;margin-top:.25rem;font-size:.84rem;padding:.45rem .6rem;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:8px}
.db-form input[type=number]{width:6rem}
.db-form input:focus,.db-form select:focus{outline:none;border-color:var(--acc)}
.db button{width:auto}
.db-bad{color:var(--crash);font-size:.82rem;margin-top:.6rem;overflow-wrap:anywhere}
.db-steps div{font-size:.84rem;padding:.18rem 0;color:var(--dim)}
.db-steps .now{color:var(--txt)} .db-steps .done{color:var(--acc)}
.db-top{display:flex;flex-wrap:wrap;gap:.5rem 1.6rem;font-size:.84rem;color:var(--dim)}
.db-top b{color:var(--txt);font-weight:600}
.db-dot{display:inline-block;width:.6rem;height:.6rem;border-radius:50%;background:var(--stop);margin-right:.45rem}
.db-dot.on{background:var(--run)} .db-dot.bad{background:var(--crash)}
.db table{border-collapse:collapse;width:100%;max-width:42rem;font-size:.82rem;margin-top:.5rem}
.db td,.db th{text-align:left;padding:.36rem .6rem .36rem 0;border-top:1px solid #ffffff0d;color:var(--txt)}
.db th{color:var(--dim);font-weight:500;border-top:none}
.db td.n,.db th.n{text-align:right;padding-right:1.4rem;font-variant-numeric:tabular-nums}
.db-bots{display:grid;grid-template-columns:repeat(auto-fill,minmax(15rem,1fr));gap:.1rem 1rem;margin:.5rem 0 .8rem}
.db-bots label{display:flex;gap:.5rem;align-items:baseline;font-size:.84rem;padding:.25rem 0;color:var(--txt);cursor:pointer;min-width:0;overflow-wrap:anywhere}
.db-bots label.no{color:var(--dim);cursor:default}
.db-bots input{width:auto;flex:none}
.db-bots small{color:var(--dim);display:block}
.db-act{display:flex;flex-wrap:wrap;gap:.5rem;align-items:center}
.db details{margin:1rem 0} .db summary{cursor:pointer;color:var(--dim);font-size:.84rem}
`; document.head.appendChild(st); })();

const DBP={s:null,err:'',msg:'',pick:{},form:'',f:{},open:false,timer:null,html:'',busy:false,tables:false};
const DB_CHARS='ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789';

function dbNum(n){ return Number(n||0).toLocaleString(); }
function dbAgo(t){ if(!t) return '–'; const s=Math.max(0,Date.now()/1000-t); return s<60?'just now':s<3600?Math.floor(s/60)+' min ago':s<172800?Math.floor(s/3600)+' h ago':new Date(t*1000).toLocaleDateString(); }
function dbVal(id,def){ return esc(DBP.f[id]!==undefined?DBP.f[id]:def||'').replace(/'/g,'&#39;'); }
function dbInput(id,label,def,type,extra){ return `<label>${label}<input id="db_${id}" type="${type||'text'}" value="${dbVal(id,def)}" autocomplete="off" spellcheck="false" oninput="DBP.f['${id}']=this.value" ${extra||''}></label>`; }
function dbPassword(id){ return dbInput(id,'Password','',DBP.f['show']?'text':'password')+`<button class="mini" onclick="dbGenerate('${id}')">Make one</button><button class="mini" onclick="dbShow()">${DBP.f['show']?'Hide':'Show'}</button>`; }
function dbGenerate(id){
  const a=new Uint32Array(20); crypto.getRandomValues(a);
  DBP.f[id]=[...a].map(x=>DB_CHARS[x%DB_CHARS.length]).join(''); DBP.f['show']=true; dbDraw(true);
}
function dbShow(){ DBP.f['show']=!DBP.f['show']; dbDraw(true); }

function dbJob(j){
  if(!j) return '';
  const mark={done:'✓',now:'…','':'·'};
  if(!j.running&&!j.error) return '';
  return `<div class="panel"><h3>${esc(j.title)}</h3><div class="db-steps">${j.steps.map(s=>`<div class="${s.state}">${j.error&&s.state==='now'?'✗':mark[s.state]} ${esc(s.text)}${s.state==='now'&&s.note?' · '+esc(s.note):''}</div>`).join('')}</div>`
    +(j.error?`<div class="db-bad">${esc(j.error)}</div><div class="db-act" style="margin-top:.6rem"><button class="mini" onclick="dbPost('seen')">OK</button></div>`:'')+'</div>';
}
function dbFound(s){
  const f=(s.found||[])[0]; if(!f||s.use) return '';
  return `<div class="panel"><h3>Your bots already record to a database</h3><p>${f.bots.length} of your bots record to <b>${esc(f.host)}:${f.port}</b>. Use it here to see what's in it and pick which bots record. Nothing about the bots or the database changes.</p>
    <div class="db-act"><button class="go" onclick="dbPost('use',{from_bots:true})">Use this database</button></div></div>`;
}
function dbSetup(s){
  const running=s.job&&s.job.running, found=(s.found||[]).length>0;
  const own=!s.can?`<div class="panel"><h3>Create a database</h3><p>${esc(s.why_not)}</p></div>`
    :`<div class="panel"><h3>${s.prepared?'Your database is ready':'Create your own database'}</h3>
    <p>${s.prepared?'ABM prepared an empty database when it was installed. Pick a username and password for it and it switches on.':'ABM downloads PostgreSQL (about 50 MB), sets it up and keeps it running. Pick the username and password.'}
    It stays on this machine and nothing outside can reach it.</p>
    <div class="db-form">${dbInput('user','Username','aquarius')}${dbPassword('password')}<button class="go" onclick="dbCreate()">${s.prepared?'Switch on':'Create database'}</button></div></div>`;
  const other=`<div class="panel"><h3>Connect to a database you already have</h3><p>A PostgreSQL server of your own, here or on another machine. The bots use its database named <b>postgres</b>.</p>
    <div class="db-form">${dbInput('host','Address','')}${dbInput('port','Port','5432','number')}${dbInput('xuser','Username','')}${dbInput('xpassword','Password','','password')}</div>
    <div class="db-form" style="margin:.7rem 0">
    <label>The bots take turns writing through<select id="db_lock" onchange="DBP.f.lock=this.value;dbDraw(true)"><option value="postgres" ${DBP.f.lock!=='redis'?'selected':''}>the database itself</option><option value="redis" ${DBP.f.lock==='redis'?'selected':''}>a Redis server</option></select></label>
    ${DBP.f.lock==='redis'?dbInput('redis_address','Redis address','redis://127.0.0.1:6379')+dbInput('redis_username','Redis username','')+dbInput('redis_password','Redis password','','password'):''}</div>
    <div class="db-act"><button class="go" onclick="dbUse(false)">Connect</button>${DBP.noTables?'<button onclick="dbUse(true)">Create the tables and connect</button>':''}</div></div>`;
  if(running) return '';
  return found?dbFound(s)+`<details ${DBP.open?'open':''} ontoggle="DBP.open=this.open"><summary>Use a different one instead</summary>${own+other}</details>`
    :own+`<details ${DBP.open?'open':''} ontoggle="DBP.open=this.open"><summary>I already have a database</summary>${other}</details>`;
}
function dbState(s){
  const own=s.use==='own', st=s.stats, busy=s.job&&s.job.running;
  const dot=!s.on?'':s.error?'bad':'on', word=!s.on?'Switched off':s.error?'Not reachable':own?'Running':'Connected';
  let h=`<div class="panel"><h3><span class="db-dot ${dot}"></span>${word}</h3><div class="db-top"><span>Address <b>${esc(s.at.host)}:${s.at.port}</b></span><span>Username <b>${esc(s.at.user)}</b></span><span>Database <b>${esc(s.at.database)}</b></span>`
    +(st?`<span>Size <b>${fmtBytes(st.size)}</b></span>`:'')+(own&&s.free?`<span>Free disk space <b>${fmtBytes(s.free)}</b></span>`:'')
    +(st&&st.writers.length?`<span>Written by <b>${st.writers.map(esc).join(', ')}</b></span>`:'')+'</div>'
    +(s.error&&s.on?`<div class="db-bad">${esc(s.error)}</div>`:'')
    +(own?`<p style="margin-top:.7rem">${s.on?'Only programs on this machine can reach it. The bots take turns: one writes at a time, and another takes over when it leaves.':'What was recorded is kept. The bots that recorded start again when you switch it on.'}</p>`:'')
    +(busy?'':`<div class="db-act">${own?(s.on?`<button onclick="dbSure('Switch the database off? The bots stop recording. What was recorded is kept.','off')">Switch off</button><button onclick="DBP.form=DBP.form==='login'?'':'login';dbDraw(true)">Change login</button>`:`<button class="go" onclick="dbPost('on')">Switch on</button>`)
        +`<button class="danger" onclick="DBP.form=DBP.form==='remove'?'':'remove';dbDraw(true)">Delete…</button>`
      :`<button onclick="dbSure('Stop using this database here? The bots keep recording to it.','forget')">Disconnect</button>`}</div>`)
    +(busy||DBP.form!=='login'||!s.on?'':`<div class="db-form" style="margin-top:.9rem">${dbInput('user','New username',s.at.user)}${dbPassword('password')}<button class="go" onclick="dbPost('login',{user:dbGet('user',DBP.s.at.user),password:dbGet('password')})">Change</button></div><p>The bots that record get the new login at once, without a restart.</p>`)
    +(busy||DBP.form!=='remove'?'':`<div class="db-bad">This deletes everything that was recorded. It can't be undone.</div><div class="db-form" style="margin-top:.6rem">${dbInput('confirm','Type delete','')}<button class="danger" onclick="dbPost('remove',{confirm:dbGet('confirm')})">Delete the database</button></div>`)
    +'</div>';
  if(s.on) h+=dbBots(s);
  if(st) h+=`<div class="panel"><h3>What's in it</h3><table><tr><th></th><th class="n">Entries</th><th>Newest</th></tr>${st.tables.map(t=>`<tr><td>${esc(t.label)}</td><td class="n">${t.about?'about ':''}${dbNum(t.rows)}</td><td>${t.last?dbAgo(t.last):t.error?'?':'–'}</td></tr>`).join('')}</table></div>`;
  return h;
}
function dbBots(s){
  const busy=s.job&&s.job.running, rows=s.bots||[], can=rows.filter(b=>!b.why||b.on), no=rows.filter(b=>b.why&&!b.on);
  const want=b=>DBP.pick[b.name]!==undefined?DBP.pick[b.name]:b.on, changed=can.filter(b=>want(b)!==b.on);
  const box=b=>{ const sub=[b.elsewhere?'records to '+b.elsewhere:'',b.note||''].filter(Boolean).join(' · ');
    return `<label><input type="checkbox" data-bot="${esc(b.name)}" ${want(b)?'checked':''} ${busy?'disabled':''} onchange="dbPick(this)"><span>${esc(b.name)}${sub?`<small>${esc(sub)}</small>`:''}</span></label>`; };
  const moved=changed.filter(b=>b.elsewhere).length;
  return `<div class="panel"><h3>Bots that record</h3><p>They record while they are in game on 2b2t, not in the queue. Two or three are enough: they all see the same chat, and the others take over when one leaves. Running bots switch without a restart.</p>`
    +(rows.length?`<div class="db-bots">${can.map(box).join('')}</div>`:'<div class="hint">No bots yet.</div>')
    +(no.length?`<p>Can't record: ${no.map(b=>`<b>${esc(b.name)}</b> (${esc(b.why)})`).join(', ')}</p>`:'')
    +(busy||!can.length?'':`<div class="db-act"><button class="go" ${changed.length?'':'disabled'} onclick="dbApply()">${changed.length?`Apply to ${changed.length} bot${changed.length>1?'s':''}`:'Apply'}</button><button class="mini" onclick="dbAll(true)">All</button><button class="mini" onclick="dbAll(false)">None</button>${moved?`<span class="hint">${moved} of them will stop recording to the other database.</span>`:''}</div>`)+'</div>';
}
function dbGet(id,def){ const v=DBP.f[id]; return v!==undefined?v:(def||''); }
function dbPick(el){ DBP.pick[el.dataset.bot]=el.checked; el.blur(); dbDraw(true); }
function dbAll(on){ (DBP.s.bots||[]).filter(b=>!b.why||b.on).forEach(b=>DBP.pick[b.name]=on); dbDraw(true); }
function dbApply(){
  const on=[],off=[]; (DBP.s.bots||[]).forEach(b=>{ const w=DBP.pick[b.name]; if(w!==undefined&&w!==b.on) (w?on:off).push(b.name); });
  dbPost('bots',{on,off});
}
function dbSure(text,what){ if(confirm(text)) dbPost(what); }
function dbCreate(){ dbPost('setup',{user:dbGet('user','aquarius'),password:dbGet('password'),anyway:(DBP.s.found||[]).length>0}); }
function dbUse(create){ dbPost('use',{host:dbGet('host'),port:dbGet('port','5432'),user:dbGet('xuser'),password:dbGet('xpassword'),lock:dbGet('lock','postgres'),
  redis_address:dbGet('redis_address','redis://127.0.0.1:6379'),redis_username:dbGet('redis_username'),redis_password:dbGet('redis_password'),create}); }
async function dbPost(what,body){
  if(DBP.busy) return; DBP.busy=true; DBP.msg=''; let d;
  try{ const r=await fetch('/api/database/'+what,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})}); d=await r.json(); }
  catch(e){ d={error:'The manager didn\'t answer.'}; }
  DBP.busy=false;
  if(d.error){ DBP.msg=d.error; DBP.noTables=!!d.no_tables; dbDraw(true); return; }
  DBP.noTables=false; DBP.form='';
  if(what!=='seen'){ DBP.f={}; if(what==='bots') DBP.pick={}; }
  DBP.s=d.status; dbDraw(true); dbNext();
}
function dbDraw(force){
  const el=$('viewDatabase'); if(!el) return; const s=DBP.s;
  const html='<div class="pagehd"><h1>Database</h1><span class="sub">what your bots see on 2b2t, kept in your own private database: chat, joins, deaths, queue and play times</span></div><div class="db">'
    +(DBP.err?`<div class="panel hint">${esc(DBP.err)}</div>`:!s?'<div class="hint">loading…</div>'
      :dbJob(s.job)+(DBP.msg?`<div class="panel db-bad">${esc(DBP.msg)}</div>`:'')+(s.use?dbState(s):dbSetup(s)))+'</div>';
  if(html===DBP.html&&el.firstChild) return;
  const a=document.activeElement, inside=el.contains(a)&&/^(INPUT|SELECT)$/.test(a.tagName);
  if(!force&&inside) return;                                // not under somebody's hands
  el.innerHTML=html; DBP.html=html;
}
async function dbLoad(){
  try{ const r=await fetch('/api/database',{cache:'no-store'}); const d=await r.json();
    if(r.ok){ DBP.s=d; DBP.err=''; } else DBP.err=r.status===404?'This box runs an older manager without the Database page. Update it first.':d.error||'Could not load the page.';
  }catch(e){ if(!DBP.s) DBP.err='Could not load the page.'; }
  dbDraw(false);
}
function dbNext(){
  clearTimeout(DBP.timer);
  DBP.timer=setTimeout(async()=>{ const el=$('viewDatabase'); if(!el||el.offsetParent===null) return; if(!document.hidden) await dbLoad(); dbNext(); },DBP.s&&DBP.s.job&&DBP.s.job.running?1000:10000);
}
function loadDatabaseView(){ DBP.html=''; DBP.msg=''; dbDraw(true); dbLoad().then(dbNext); }
