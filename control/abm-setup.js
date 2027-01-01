/* ---------- Getting a new bot going without typing ----------
   Signing in to Minecraft from the card (the link and code the bot prints in its console), and answering the questions
   a launcher asks on its first start. Both come with the bot's row in /api/instances: signin {url, code, until} and
   conn {state: "waiting", ask: {text, options: [{label, send}], error}}. */
(function(){
  'use strict';
  const st=document.createElement('style'); st.textContent=`
.sul{margin:.5rem 0 .75rem}.sul button{width:100%;font-size:.8rem;padding:.5rem .7rem}
.sgn{width:min(460px,94vw)}.sgn .st{font-size:.88rem;line-height:1.5;margin:.5rem 0}
.sgn .code{font:700 1.7rem/1 var(--mono);letter-spacing:.14em;text-align:center;padding:1rem .5rem;border:1px dashed var(--line);border-radius:12px;margin:.7rem 0;user-select:all;color:var(--txt)}
.sgn .big{display:flex;gap:.6rem}.sgn .big>*{flex:1;text-align:center}.sgn a.go{display:block;border-radius:9px;padding:.6rem;font-weight:700;text-decoration:none;background:var(--acc);color:#04130c;font-size:.85rem}
.sgn small{display:block;color:var(--dim);font-size:.78rem;line-height:1.45;margin-top:.7rem}
#askBox .ask{border:1px solid #ffd60a66;background:#ffd60a12;border-radius:12px;padding:.8rem .9rem;margin-top:.6rem;font-size:.88rem;line-height:1.45}
#askBox .ask b{display:block;margin-bottom:.15rem}#askBox .ask .o{display:flex;flex-wrap:wrap;gap:.45rem;margin-top:.6rem}
#askBox .ask .o button{width:auto;font-size:.8rem;padding:.42rem .8rem}#askBox .ask em{color:var(--crash);font-style:normal;display:block;margin-top:.3rem}
`; document.head.appendChild(st);
  const row=n=>INSTMAP[n], state=i=>(i&&i.conn&&i.conn.state)||'offline', url=(n,x)=>`/api/instances/${encodeURIComponent(n)}/${x}`;

  /* the card's extra button: only while there is something to do */
  window.setupLine=function(i){
    if(i.status!=='running') return '';
    const s=state(i), b=(t,tip,js)=>`<div class="sul cap-operate"><button class="go" title="${tip}" onclick="${esc(js)}">${t}</button></div>`;
    if(s==='waiting') return b('Answer it','Its first start needs an answer from you',`openDrawer('${jsq(i.name)}')`);
    if(i.signin) return b('Sign in with Microsoft','The bot waits for you to sign in to its Minecraft account',`openSignIn('${jsq(i.name)}')`);
    if(i.proxy&&!i.mc_user&&(s==='offline'||s==='reconnecting')) return b('Sign in with Microsoft','Pick the Minecraft account this bot plays on',`openSignIn('${jsq(i.name)}')`);
    return '';
  };

  /* ---- sign in ---- */
  let SG=null;                                     // {bot, asked, timer, last}
  const box=document.createElement('div'); box.className='scrim'; box.id='signScrim';
  box.innerHTML='<div class="modal sgn"><div class="mhead">Sign in to Minecraft</div><div id="sgBody"></div><div class="mbar"><span style="flex:1"></span><button id="sgClose">Close</button></div></div>';
  document.body.appendChild(box);
  const close=()=>{ if(SG) clearInterval(SG.timer); SG=null; box.classList.remove('open'); };
  box.onclick=e=>{ if(e.target===box) close(); }; box.querySelector('#sgClose').onclick=close;
  document.addEventListener('keydown',e=>{ if(e.key==='Escape'&&SG) close(); });
  async function ask(){
    SG.asked=Date.now(); SG.old=(row(SG.bot).signin||{}).code; draw();
    const d=await api(url(SG.bot,'command'),'POST',{command:'connect'}).catch(()=>({error:'no reply from the manager'}));
    if(SG&&d&&d.error){ SG.err=d.error; draw(); }
  }
  window.openSignIn=function(bot){
    const i=row(bot); if(!i||i.status!=='running') return;
    close(); SG={bot,asked:0,before:i.mc_user||''}; box.classList.add('open');
    SG.timer=setInterval(async()=>{ if(!SG) return; if(!REFRESH_BUSY) await refresh(); if(SG) draw(); },1500);
    if(i.signin) draw(); else ask();
  };
  window.signInAgain=()=>{ if(SG){ SG.err=''; ask(); } };
  function draw(){
    const i=row(SG.bot), s=i&&i.signin, el=document.getElementById('sgBody'); let h;
    const again='<div class="big"><button class="go" onclick="signInAgain()">Get a new code</button><button onclick="openDrawer(\''+esc(jsq(SG.bot))+'\')">Open its console</button></div>';
    if(!i||i.status!=='running') h='<div class="st">The bot isn\'t running. Start it, then sign in.</div>';
    else if(SG.err) h=`<div class="st">That didn't work: ${esc(SG.err)}</div>`+again;
    else if(s&&!(SG.asked&&s.code===SG.old&&Date.now()-SG.asked<20000)){
      SG.seen=true; const min=Math.max(1,Math.round((s.until*1000-Date.now())/60000));
      h=`<div class="st">Open Microsoft's page, enter this code and sign in with the account <b>${esc(SG.bot)}</b> should play on.</div>
        <div class="code">${esc(s.code)}</div>
        <div class="big"><a class="go" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">Open Microsoft's page</a><button onclick="copyText('${esc(jsq(s.code))}',this)">Copy the code</button></div>
        <small>The code works for about ${min} more minute${min===1?'':'s'}. Your password goes to Microsoft only. Once you're signed in, the bot joins its server by itself.</small>`;
    }
    else if(i.mc_user&&(['online','in-queue'].includes(state(i))||(SG.seen&&i.mc_user!==SG.before))) h=`<div class="st">✓ Signed in as <b>${esc(i.mc_user)}</b>.${['online','in-queue'].includes(state(i))?' The bot is on the server.':' It is joining the server now.'}</div>`;
    else if(SG.seen&&!(SG.asked&&Date.now()-SG.asked<30000)) h='<div class="st">The code is used or has run out. If you just signed in, give the bot a moment.</div>'+again;
    else if(SG.asked&&Date.now()-SG.asked>30000) h='<div class="st">The bot didn\'t ask for a sign-in. Its console shows what it is doing.</div>'+again;
    else h='<div class="st"><span class="spin"></span> Getting a code from Microsoft…</div>';
    if(h!==SG.last) el.innerHTML=SG.last=h;
  }
  const od=window.openDrawer; window.openDrawer=function(){ close(); const r=od.apply(this,arguments); askDraw(); return r; };

  /* ---- a question in the console ---- */
  let asked='', busy=0;
  function askDraw(){
    const el=document.getElementById('askBox'); if(!el) return;
    const i=CUR&&row(CUR), q=i&&i.status==='running'&&state(i)==='waiting'&&i.conn.ask, key=q?CUR+JSON.stringify(q):'';
    if(key===asked||(q&&Date.now()<busy)) return; asked=key;
    el.innerHTML=q?`<div class="ask"><b>${esc(CUR)} asks:</b>${esc(q.text)}${q.error?`<em>${esc(q.error)}</em>`:''}<div class="o">${q.options.map((o,n)=>`<button ${n?'':'class="go"'} onclick="askAnswer(${n})">${esc(o.label)}</button>`).join('')}</div>${q.options.length?'':'Type your answer below and press Enter.'}</div>`:'';
  }
  window.askAnswer=async function(n){
    const bot=CUR, o=row(bot).conn.ask.options[n], el=document.getElementById('askBox'); if(!o) return;
    el.querySelectorAll('button').forEach(b=>b.disabled=true); busy=Date.now()+1500;
    const d=await api(url(bot,'command'),'POST',{command:o.send}).catch(()=>({error:'no reply from the manager'}));
    if(d.error) $('drawerMsg').textContent='✗ '+d.error;
    await sleepMs(1500); asked=''; await refreshFresh(); askDraw(); loadLogs();
  };
  const rg=window.renderGrid; window.renderGrid=function(){ const r=rg.apply(this,arguments); askDraw(); return r; };
  renderGrid();
})();
