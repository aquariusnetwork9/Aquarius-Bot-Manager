/* ---------- First steps: a short list on the dashboard of a fresh install ----------
   Shown while settings.first_steps is on: the setup page switches it on when it finishes, "Skip" and "Done" switch it off.
   Steps tick themselves off from the bots' cards. */
(function(){
  'use strict';
  const st=document.createElement('style'); st.textContent=`
.fst{border:1px solid var(--acc-dim);background:linear-gradient(180deg,#ffffff06,#ffffff02);border-radius:14px;padding:1.1rem 1.2rem;margin:.3rem 0 1.1rem}
.fst .h{display:flex;align-items:center;gap:.8rem;margin-bottom:.5rem}.fst .h b{font-size:1.05rem;flex:1;min-width:0}
.fst .h small{color:var(--dim);font-weight:400;font-size:.8rem;margin-left:.5rem}
.fst button{width:auto;font-size:.78rem;padding:.42rem .75rem}
.fst .s{display:flex;gap:.8rem;align-items:center;padding:.65rem 0;border-top:1px solid var(--line)}
.fst .s i{width:24px;height:24px;border-radius:50%;border:1px solid var(--line);display:flex;align-items:center;justify-content:center;font:700 .74rem/1 var(--sans);color:var(--dim);flex:none}
.fst .s div{flex:1;min-width:0;font-size:.88rem;line-height:1.45}.fst .s div small{display:block;color:var(--dim);font-size:.8rem;margin-top:.1rem}
.fst .s.now i{border-color:var(--acc);color:var(--acc)}
.fst .s.ok i{background:var(--acc);border-color:var(--acc);color:#04130c}.fst .s.ok div{color:var(--dim)}
.fst .m{border-top:1px solid var(--line);padding-top:.7rem;font-size:.82rem;color:var(--dim)}.fst .m a{color:var(--acc);cursor:pointer;margin-left:.7rem;white-space:nowrap}
@media(max-width:560px){.fst .s{flex-wrap:wrap}.fst .s button{margin-left:2.3rem}}
`; document.head.appendChild(st);
  let seen=false, last=''; try{ seen=localStorage.getItem('abmFirstView')==='1'; }catch(e){}
  const first=l=>l.length?l[0].name:'';

  function steps(){
    const l=LASTLIST||[], on=l.filter(i=>i.status==='running'), acc=l.filter(i=>i.mc_user), up=on.filter(i=>i.conn&&['online','in-queue'].includes(i.conn.state));
    const run=on.length||acc.length, bot=first(on)||first(l), asks=on.length&&on[0].conn&&on[0].conn.state==='waiting', ready=on.find(i=>i.mc_user);
    return [
      {ok:l.length,t:'Add your first bot',d:'Give it a name and pick AquariusProxy. Everything it needs is downloaded for you.',b:'Add a bot',go:"openDeploy()"},
      {ok:acc.length,t:'Start it and sign in to Minecraft',d:run?'You get a code for Microsoft\'s own sign-in page. A new bot is ready for it after a minute or two.':'Start the bot. Once it is up, its card has a Sign in button.',
        b:run?(asks?'Answer its question':'Sign in'):'Start it',go:run?(asks?`openDrawer('${jsq(bot)}')`:`openSignIn('${jsq(bot)}')`):`act('${jsq(bot)}','start');openDrawer('${jsq(bot)}')`},
      {ok:up.length,t:'Connect it to the server',d:'Press C on its card if it doesn\'t connect by itself. On 2b2t it waits in the queue for you.',b:ready?'Connect':'Start it',go:ready?`sendConnect('${jsq(ready.name)}',false)`:`act('${jsq(first(acc)||bot)}','start')`},
      {ok:seen,t:'Look through its eyes',d:'The 👁 button on its card opens a live 3D view, a map and all its modules.',b:'Open the viewer',go:`openViewer('${jsq(first(up)||bot)}')`}];
  }
  window.firstSteps=function(){
    const el=$('fstBox'); if(!el) return;
    if(!SETTINGS||!SETTINGS.first_steps||isScoped()){ if(last){ el.innerHTML=last=''; } return; }
    const s=steps(), n=s.filter(x=>x.ok).length, cur=s.findIndex(x=>!x.ok), done=n===s.length;
    const h=`<div class="fst"><div class="h"><b>${done?'You\'re all set':'First steps'}<small>${n} of ${s.length} done</small></b><button onclick="firstStepsClose()">${done?'Done':'Skip'}</button></div>`
      +s.map((x,i)=>`<div class="s ${x.ok?'ok':i===cur?'now':''}"><i>${x.ok?'✓':i+1}</i><div>${x.t}${x.ok?'':`<small>${x.d}</small>`}</div>${i===cur?`<button class="go" onclick="${esc(x.go)}">${x.b}</button>`:''}</div>`).join('')
      +`<div class="m">When you're ready:<a onclick="ABMHelp.open('abm-Notifications')">Alerts on your phone</a><a onclick="ABMHelp.open('abm-Proxies')">Give each bot its own IP</a><a onclick="ABMHelp.open('abm-Security#users')">Let friends in</a><a onclick="showView('help')">All help</a></div></div>`;
    if(h!==last) el.innerHTML=last=h;
  };
  async function save(v){ SETTINGS.first_steps=v; firstSteps(); try{ await api('/api/settings','POST',{first_steps:v}); }catch(e){} }
  window.firstStepsClose=()=>save(false);
  window.firstStepsOpen=()=>{ save(true); showView('dashboard'); };
  const ov=window.openViewer;
  if(ov) window.openViewer=function(){ if(!seen){ seen=true; try{ localStorage.setItem('abmFirstView','1'); }catch(e){} firstSteps(); } return ov.apply(this,arguments); };
  firstSteps();      // over a slow line the dashboard has drawn itself before this file arrives
})();
