/* ---------- Help: the Help page (sidebar → Help) and the "?" buttons that open the matching guide beside the page ----------
   The guides are the two wikis, built into help/ by help_build.py. A topic is "<guide>" or "<guide>#<heading>", such as
   "ap-Sorter#pack-into-shulkers". Loaded by the dashboard, the Control Surface and the Cam Wall. */
(function(){
  'use strict';
  if(window.ABMHelp) return;
  const st=document.createElement('style'); st.textContent=`
.hlpBtn{width:21px;height:21px;padding:0;border-radius:50%;border:1px solid var(--line);background:transparent;color:var(--dim);font:700 12px/1 system-ui,sans-serif;
  display:inline-flex;align-items:center;justify-content:center;vertical-align:middle;margin-left:.5rem;cursor:pointer;flex:none;letter-spacing:0}
.hlpBtn:hover,.hlpBtn:focus-visible{color:var(--acc);border-color:var(--acc)}
#hlpPanel{--hlpW:min(480px,100vw);position:fixed;top:0;right:0;bottom:0;width:var(--hlpW);z-index:150;background:var(--panel,#11171e);color:var(--txt);border-left:1px solid var(--line);
  box-shadow:-18px 0 50px #0008;display:none;flex-direction:column;font-family:var(--sans,system-ui,sans-serif)}
.hlp-open #hlpPanel{display:flex}
#hlpPanel .hd{display:flex;align-items:center;gap:.4rem;padding:.7rem .8rem .7rem 1.1rem;border-bottom:1px solid var(--line)}
#hlpPanel .hd b{flex:1;min-width:0;font-size:1rem;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#hlpPanel .hd button{width:auto;font-size:.74rem;padding:.35rem .6rem;border:1px solid var(--line);background:transparent;color:var(--txt);border-radius:8px;cursor:pointer;flex:none}
#hlpPanel .hd button:hover{border-color:var(--acc)}
#hlpPanel .sc{flex:1;overflow:auto;padding:1rem 1.1rem 3rem;overscroll-behavior:contain}
@media(min-width:1000px){
  .hlp-open #app{margin-right:480px}
  .hlp-open .scrim{right:480px}
  .hlp-open .scrim .modal{max-width:calc(100% - 24px)}
  .hlp-open .drawer.open{right:480px;max-width:calc(100vw - 500px)}
  body.hlp-side{padding-right:480px}
}
.hlp-a{font-size:.9rem;line-height:1.62;overflow-wrap:break-word;color:var(--txt);letter-spacing:0;text-align:left}
.hlp-a h2,.hlp-a h3,.hlp-a h4{line-height:1.3;margin:1.6rem 0 .5rem;scroll-margin-top:12px;font-weight:700;color:var(--txt);text-transform:none;letter-spacing:-.01em}
.hlp-a h2{font-size:1.15rem;padding-top:1rem;border-top:1px solid var(--line)}
.hlp-a h3{font-size:1rem}.hlp-a h4{font-size:.92rem}
.hlp-a>:first-child{margin-top:0}
.hlp-a p,.hlp-a ul,.hlp-a ol,.hlp-a pre,.hlp-a .hlp-tw,.hlp-a blockquote,.hlp-a details{margin:0 0 .85rem}
.hlp-a ul,.hlp-a ol{padding-left:1.4rem}.hlp-a li{margin:.25rem 0}
.hlp-a a{color:var(--acc)}
.hlp-a code{font:.86em/1.45 var(--mono,ui-monospace,Consolas,monospace);background:#ffffff10;border-radius:5px;padding:.1em .35em}
.hlp-a pre{background:#0005;border:1px solid var(--line);border-radius:9px;padding:.7rem .8rem;overflow-x:auto}
.hlp-a pre code{background:none;padding:0;font-size:.78rem;line-height:1.55}
.hlp-a blockquote{border-left:3px solid var(--line);padding-left:.8rem;color:var(--dim)}
.hlp-a blockquote p{margin:0}
.hlp-a img{max-width:100%;height:auto;border:1px solid var(--line);border-radius:9px;display:block;cursor:zoom-in}
.hlp-tw{overflow-x:auto}.hlp-a table{border-collapse:collapse;font-size:.86em}
.hlp-a th,.hlp-a td{border:1px solid var(--line);padding:.38rem .6rem;text-align:left;vertical-align:top}
.hlp-a .on{animation:hlpOn 1.8s ease-out}@keyframes hlpOn{from{color:var(--acc)}}
@media(prefers-reduced-motion:reduce){.hlp-a .on{animation:none}}
.hlp-ft{margin-top:1.8rem;padding-top:.8rem;border-top:1px solid var(--line);font-size:.8rem;color:var(--dim)}.hlp-ft a{color:var(--dim)}
#hlpZoom{position:fixed;inset:0;z-index:160;background:#000c;display:flex;align-items:center;justify-content:center;padding:20px;cursor:zoom-out}
#hlpZoom img{max-width:100%;max-height:100%;border-radius:8px}
#viewHelp .hlp-wrap{display:grid;grid-template-columns:250px minmax(0,1fr);gap:2rem;align-items:start}
#viewHelp .hlp-nav{position:sticky;top:calc(var(--hdrH,0px) + 1rem);max-height:calc(100vh - var(--hdrH,0px) - 2rem);overflow:auto;padding-bottom:1rem}
#hlpQ{width:100%;box-sizing:border-box;background:#06090c;color:#cdd9e2;border:1px solid var(--line);border-radius:9px;padding:.6rem .7rem;font-size:.86rem;margin-bottom:.7rem;font-family:inherit}
#hlpQ:focus{outline:none;border-color:var(--acc)}
.hlp-nav .g{font-size:.74rem;color:var(--dim);margin:.9rem .5rem .25rem}
.hlp-nav a{display:block;padding:.32rem .5rem;border-radius:7px;font-size:.84rem;color:var(--txt);cursor:pointer;text-decoration:none}
.hlp-nav a:hover{background:#ffffff0a}.hlp-nav a.on{background:#ffffff12;color:var(--acc);font-weight:600}
#viewHelp .hlp-main{max-width:760px;min-width:0}
#viewHelp .hlp-main h1{font-size:1.6rem;letter-spacing:-.02em;margin:0 0 .8rem}
#viewHelp .hlp-a h2,#viewHelp .hlp-a h3,#viewHelp .hlp-a h4{scroll-margin-top:calc(var(--hdrH,0px) + 12px)}
.hlp-hit{display:block;padding:.7rem .8rem;border:1px solid var(--line);border-radius:10px;margin-bottom:.5rem;cursor:pointer;color:var(--txt);text-decoration:none}
.hlp-hit:hover,.hlp-hit:focus-visible{border-color:var(--acc)}
.hlp-hit b{font-size:.92rem}.hlp-hit small{color:var(--dim);margin-left:.45rem}
.hlp-hit p{margin:.25rem 0 0;font-size:.82rem;color:var(--dim);line-height:1.5}
.hlp-hit mark{background:none;color:var(--acc);font-weight:600}
@media(max-width:820px){#viewHelp .hlp-wrap{grid-template-columns:minmax(0,1fr);gap:1rem}#viewHelp .hlp-nav{position:static;max-height:none}
  #viewHelp .hlp-nav.read .l{display:none}#viewHelp .hlp-nav.read #hlpAll{display:block}}
#hlpAll{display:none;width:100%;margin-bottom:.4rem}
`; (document.head||document.documentElement).appendChild(st);

  const $=id=>document.getElementById(id);
  const E=s=>String(s==null?'':s).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
  const scoped=()=>!!document.body&&document.body.classList.contains('guest');

  /* what each "?" opens */
  const VIEWS={dashboard:'abm-Usage#the-dashboard',fleet:'abm-Multi-VPS-Controller#using-it',history:'abm-Usage#history',telemetry:'abm-Usage#a-bots-drawer',
    notifications:'abm-Notifications#my-notifications',discord:'abm-Discord',database:'abm-Database',stats:'abm-2b2t-Stats'};
  const DIALOGS={myApScrim:'abm-Usage#appearance',shareScrim:'abm-Security#share-links',usersScrim:'abm-Security#users',eaScrim:'abm-Security#users',permsScrim:'abm-Security#users',
    connScrim:'abm-Usage#closing-the-browser',boxScrim:'abm-Multi-VPS-Controller',proxScrim:'abm-Proxies',deployScrim:'abm-Usage#adding-a-bot',signScrim:'abm-Usage#signing-in-to-minecraft',filesScrim:'abm-Usage#the-dashboard',
    pluginScrim:'ap-Plugin-Development',scanScrim:'abm-Configuration#adding-bots',migrateScrim:'abm-Usage#java-or-native',settingsScrim:()=>SETTINGS_TABS[(document.querySelector('#settingsScrim .tab.active')||{}).id]||'abm-Usage#appearance'};
  const SETTINGS_TABS={stApBtn:'abm-Usage#appearance',stPreBtn:'abm-Usage#a-bots-drawer',stMonBtn:'abm-Usage#monitoring',stNotBtn:'abm-Notifications',stSysBtn:'abm-Installation#updating'};
  const DRAWER={logs:'ap-Command-Reference#how-to-type-a-command',cfg:'abm-Configuration#a-bots-settings',rtn:'abm-Usage#routines',tim:'abm-Usage#timers-and-crash-restart',his:'abm-Usage#history',lim:'abm-Configuration#memory-and-cpu-limits'};
  const VIEWER={map:'abm-Control-Surface#the-map',pov:'abm-Usage#a-bots-drawer',control:'abm-Control-Surface',craft:'abm-AutoCrafter',build:'abm-Builder',stn:'abm-Rename-and-Bundles'};
  const MODULE={livemap:'abm-Control-Surface#the-map',elytra:'ap-ElytraPilot',trader:'ap-VillagerTrader',roller:'ap-VillagerRoller',sorter:'ap-Sorter',pearl:'ap-PearlPlus',stash:'ap-StashScanner',
    miner:'ap-AquariusMiner',enchanter:'ap-Enchanter',kitmaker:'ap-KitMaker',sniffer:'ap-AquariusSniffer',highway:'ap-HighwayBuilder',schematic:'ap-Litematica',boat:'ap-Movement-and-Transport#boats',
    regear:'ap-Regear',orderfiller:'ap-OrderFiller',pearldrop:'ap-PearlDrop',flightgear:'ap-ElytraPilot',killaura:'ap-Commands-Modules#killaura',autobow:'ap-Commands-Modules#autobow',
    autoarmor:'ap-Commands-Modules#autoarmor',autoeat:'ap-Commands-Modules#autoeat',autototem:'ap-Commands-Modules#autototem',autorespawn:'ap-Commands-Modules#autorespawn',automend:'ap-Commands-Modules#automend',
    autodisconnect:'ap-Commands-Modules#autodisconnect',account:'ap-Commands-Admin#auth',autoreconnect:'ap-Commands-Modules#autoreconnect',antikick:'ap-Commands-Admin#antikick',antiafk:'ap-Commands-Modules#antiafk',
    actionlimiter:'ap-Commands-Admin#actionlimiter',requeue:'ap-Commands-Everyday#requeue',queuewarn:'ap-Commands-Discord#queuewarning',activehours:'ap-Commands-Modules#activehours',
    sessionlimit:'ap-Commands-Modules#sessiontimelimit',coordprivacy:'ap-Commands-Admin#coordobf',antileak:'ap-Commands-Modules#antileak',visualrange:'ap-Commands-Discord#visualrange',
    whispercontrol:'ap-WhisperControl',bridge:'ap-ProxyBridge',autofish:'ap-Commands-Modules#autofish',autodrop:'ap-Commands-Modules#autodrop',spammer:'ap-Commands-Modules#spammer',
    autoreply:'ap-Commands-Modules#autoreply',autoomen:'ap-Commands-Modules#autoomen',chat:'ap-Commands-Modules#extrachat',replaymod:'ap-Commands-Modules#replay',spawnpatrol:'ap-Commands-Modules#spawnpatrol',
    discord:'ap-Commands-Discord#discord',autoportal:'abm-Control-Surface'};

  /* ---- data ---- */
  const HTML={}; let INDEX=null, SEARCH=null, indexJob=null;
  const get=async(u,json)=>{ const r=await fetch(u); if(!r.ok) throw new Error('HTTP '+r.status); return json?r.json():r.text(); };
  function index(){ return indexJob||(indexJob=get('/help/index.json',true).then(d=>{ INDEX={groups:d.groups,online:d.online,by:{}}; d.groups.forEach(g=>g.p.forEach(p=>INDEX.by[p.id]=p)); return INDEX; },e=>{ indexJob=null; throw e; })); }
  const listed=p=>!p.own||!scoped();
  const split=t=>{ const i=t.indexOf('#'); return i<0?[t,'']:[t.slice(0,i),t.slice(i+1)]; };
  async function article(topic){          // {id, title, html}
    const [id]=split(topic); const ix=await index(); if(!ix.by[id]) throw new Error('no such guide');
    if(!HTML[id]) HTML[id]=await get('/help/pages/'+id+'.html');
    const w=id.split('-')[0], url=ix.online[w]+'/'+id.slice(w.length+1);
    return {id,title:ix.by[id].t,html:`<div class="hlp-a">${HTML[id]}<div class="hlp-ft"><a href="${E(url)}" target="_blank" rel="noopener">See the latest version online ↗</a></div></div>`};
  }
  const fail=e=>`<div class="hlp-a"><p>This guide could not be loaded (${E(e.message||e)}).</p><p><a href="https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki" target="_blank" rel="noopener">Read it online ↗</a></p></div>`;
  function jump(root,anchor,top){
    const el=anchor&&root.querySelector('[id="'+CSS.escape(anchor)+'"]'); if(!el){ top(); return; }
    el.scrollIntoView({block:'start'}); el.classList.remove('on'); void el.offsetWidth; el.classList.add('on');
  }

  /* ---- panel ---- */
  let back=[], now=null;
  function panel(){
    let p=$('hlpPanel'); if(p) return p;
    p=document.createElement('aside'); p.id='hlpPanel'; p.setAttribute('aria-label','Help');
    p.innerHTML='<div class="hd"><button id="hlpBack" title="Back">←</button><b id="hlpT"></b><button id="hlpFull">All help</button><button id="hlpX" title="Close (Esc)">Close</button></div><div class="sc" id="hlpS" tabindex="-1"></div>';
    document.body.appendChild(p);
    $('hlpX').onclick=close;
    $('hlpBack').onclick=()=>{ const t=back.pop(); if(t) show(t.topic,t.y); };
    $('hlpFull').onclick=()=>{ const t=now; close(); if(typeof window.showView==='function'){ closeDialogs(); showView('help',t); } else window.open('/#help='+encodeURIComponent(t),'_blank'); };
    p.addEventListener('click',links(t=>{ back.push({topic:now,y:$('hlpS').scrollTop}); show(t); }));
    return p;
  }
  function closeDialogs(){ document.querySelectorAll('.scrim.open').forEach(s=>{ if(s.id==='scrim'&&window.closeDrawer) closeDrawer(); else if(s.id==='vwScrim'&&window.closeViewer) closeViewer({target:s}); else s.classList.remove('open'); }); }
  async function show(topic,y){
    panel(); now=topic; const s=$('hlpS'); $('hlpBack').style.display=back.length?'':'none';
    document.body.classList.add('hlp-open'); document.body.classList.toggle('hlp-side',!$('app'));
    let a; try{ a=await article(topic); }catch(e){ a={title:'Help',html:fail(e)}; }
    if(now!==topic) return;
    $('hlpT').textContent=a.title; s.innerHTML=a.html; s.scrollTop=0;
    if(y!=null) s.scrollTop=y; else jump(s,split(topic)[1],()=>{});
    window.dispatchEvent(new Event('resize'));
  }
  function open(topic){ back=[]; return show(topic); }
  function close(){ if(!document.body.classList.contains('hlp-open')) return; document.body.classList.remove('hlp-open','hlp-side'); now=null; window.dispatchEvent(new Event('resize')); }
  function toggle(topic){ if(typeof topic==='function') topic=topic(); if(now===topic&&!back.length) close(); else open(topic); }
  function links(go){ return e=>{
    const a=e.target.closest('[data-help]'); if(a){ e.preventDefault(); go(a.dataset.help); return; }
    if(e.target.matches('.hlp-a img')) zoom(e.target.src);
  }; }
  function zoom(src){ const z=document.createElement('div'); z.id='hlpZoom'; const i=new Image(); i.src=src; i.alt=''; z.appendChild(i); z.onclick=()=>z.remove(); document.body.appendChild(z); }
  document.addEventListener('keydown',e=>{ if(e.key!=='Escape') return; const z=$('hlpZoom'); if(z){ z.remove(); e.stopPropagation(); } else if(now){ close(); e.stopPropagation(); } },true);

  /* ---- Help page ---- */
  let CUR_PAGE='', qTimer=null;
  async function view(topic){
    const el=$('viewHelp'); if(!el) return; close();
    let ix; try{ ix=await index(); }catch(e){ el.innerHTML=fail(e); return; }
    if(!$('hlpQ')){
      el.innerHTML='<div class="hlp-wrap"><div class="hlp-nav"><input id="hlpQ" type="search" placeholder="Search the help…" aria-label="Search the help" autocomplete="off"><button id="hlpAll">All guides</button><div class="l" id="hlpL"></div></div><div class="hlp-main" id="hlpM"></div></div>';
      $('hlpQ').oninput=()=>{ clearTimeout(qTimer); qTimer=setTimeout(search,120); };
      $('hlpAll').onclick=()=>document.querySelector('.hlp-nav').classList.remove('read');
      el.addEventListener('click',links(t=>page(t)));
      el.addEventListener('keydown',e=>{ if(e.key==='Enter'&&e.target.matches('a[data-help]')){ e.preventDefault(); page(e.target.dataset.help); } });
    }
    $('hlpL').innerHTML=ix.groups.map(g=>{ const ps=g.p.filter(listed); return ps.length?`<div class="g">${E(g.g)}</div>`+ps.map(p=>`<a data-help="${p.id}" tabindex="0">${E(p.t)}</a>`).join(''):''; }).join('')
      +(scoped()||!window.firstStepsOpen?'':'<div class="g">New here?</div><a tabindex="0" onclick="firstStepsOpen()">Show the first steps</a>');
    page(topic||CUR_PAGE||'abm-Usage');
  }
  async function page(topic){
    const m=$('hlpM'); CUR_PAGE=topic; $('hlpQ').value=''; document.querySelector('.hlp-nav').classList.add('read');
    let a; try{ a=await article(topic); }catch(e){ a={id:'',title:'Help',html:fail(e)}; }
    if(CUR_PAGE!==topic) return;
    m.innerHTML=`<h1>${E(a.title)}</h1>`+a.html;
    document.querySelectorAll('#hlpL a').forEach(x=>x.classList.toggle('on',x.dataset.help===a.id));
    jump(m,split(topic)[1],()=>window.scrollTo(0,0));
  }
  async function search(){
    const q=$('hlpQ').value.trim().toLowerCase(), m=$('hlpM'); if(!q){ page(CUR_PAGE||'abm-Usage'); return; }
    document.querySelector('.hlp-nav').classList.remove('read');
    if(!SEARCH){ try{ SEARCH=(await get('/help/search.json',true)).map(r=>({p:r[0],a:r[1],t:r[2],x:r[3],lt:r[2].toLowerCase(),lx:r[3].toLowerCase()})); }catch(e){ m.innerHTML=fail(e); return; } }
    if($('hlpQ').value.trim().toLowerCase()!==q) return;
    const words=q.split(/\s+/), hits=[], res=words.map(w=>new RegExp('(?<![a-z0-9])'+w.replace(/[^\w\s-]/g,'\\$&'),'g'));   // a word matches from its start: "sign" finds signs, not designer
    const n=(t,k)=>(t.match(res[k])||[]).length;
    SEARCH.forEach(r=>{
      const pg=INDEX.by[r.p]; if(!pg||!listed(pg)) return; const pt=pg.t.toLowerCase(); let s=0;
      for(let k=0;k<words.length;k++){ const inT=n(r.lt,k), inP=n(pt,k), c=n(r.lx,k); if(!inT&&!inP&&!c) return;
        s+=(r.lt===words[k]?40:inT?20:0)+(inP?6:0)+Math.min(c,5); }
      if(words.length>1&&(r.lx.includes(q)||r.lt.includes(q))) s+=8;
      if(!/Command/.test(r.p)) s+=4;                       // guides before command lists
      if(/Changelog|Whats-New/.test(r.p)) s-=18;
      hits.push([s,r,pg]);
    });
    hits.sort((a,b)=>b[0]-a[0]);
    const mark=s=>{ let h=E(s); words.forEach(w=>{ if(/^[\w-]{2,}$/.test(w)) h=h.replace(new RegExp('(?<![&#\\w])('+w+')','gi'),'<mark>$1</mark>'); }); return h; };
    m.innerHTML=`<h1>${hits.length?(hits.length===1?'1 result':(hits.length>30?'Best 30 of '+hits.length:hits.length)+' results'):'Nothing found'}</h1>`
      +(hits.length?'':'<p class="hlp-a">Try one word, such as a button, a module or a command.</p>')
      +hits.slice(0,30).map(([,r,pg])=>{ const i=Math.max(0,Math.min(...res.map(x=>{ const k=r.lx.search(x); return k<0?1e9:k; }))), from=i>1e8?0:Math.max(0,i-50);
        return `<a class="hlp-hit" tabindex="0" data-help="${r.p}${r.a?'#'+r.a:''}"><b>${mark(r.t)}</b>${r.t===pg.t?'':`<small>${E(pg.t)}</small>`}<p>${from?'…':''}${mark(r.x.slice(from,from+170))}${r.x.length>from+170?'…':''}</p></a>`; }).join('');
    window.scrollTo(0,0);
  }

  /* ---- "?" buttons ---- */
  function button(title,topic){ const b=document.createElement('button'); b.type='button'; b.className='hlpBtn'; b.textContent='?'; b.title=title; b.setAttribute('aria-label',title); b.onclick=e=>{ e.stopPropagation(); toggle(topic); }; return b; }
  function wire(){
    Object.keys(DIALOGS).forEach(id=>{ const h=document.querySelector('#'+id+' .mhead'); if(h) h.appendChild(button('Help for this window',DIALOGS[id])); });
    const main=$('chead')||$('main');                       // the Control Surface's three layouts
    if(main&&window.STYLE&&typeof MODULES!=='undefined'){
      const put=()=>{ const h=main.querySelector('h1'); if(h&&cur!=='all'&&!h.querySelector('.hlpBtn')){ h.appendChild(button('Help for this module',()=>MODULE[cur]||'abm-Control-Surface')); if(now) show(MODULE[cur]||'abm-Control-Surface'); } };
      new MutationObserver(put).observe(main,{childList:true,subtree:true}); put();
    }
    const cam=document.querySelector('#top .title'); if(cam) cam.appendChild(button('Help for the Cam Wall','abm-Cam-Wall'));
    const m=/^#help=([\w%#-]+)$/.exec(location.hash); if(m&&$('viewHelp')&&typeof window.showView==='function'){ const t=decodeURIComponent(m[1]); history.replaceState(null,'','/'); setTimeout(()=>showView('help',t),300); }
  }
  if(document.readyState==='loading') document.addEventListener('DOMContentLoaded',wire); else wire();

  window.ABMHelp={open,close,view,
    here:()=>{ const v=typeof CURVIEW==='undefined'?'dashboard':CURVIEW; toggle(VIEWS[v]||VIEWS.dashboard); },
    drawer:()=>toggle(DRAWER[TAB]||'abm-Usage#a-bots-drawer'), viewer:()=>toggle(VIEWER[vwTab]||'abm-Control-Surface'),
    topics:()=>[].concat(...[VIEWS,SETTINGS_TABS,DRAWER,VIEWER,MODULE].map(Object.values),Object.values(DIALOGS).filter(t=>typeof t==='string')), modules:MODULE};
})();
