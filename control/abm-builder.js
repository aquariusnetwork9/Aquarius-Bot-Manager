/* Schematic Builder tab (live viewer → 🏗 Builder): the bot's schematics folder (upload from this device, delete),
   a textured 3D preview with layers (control/view3d.html?schem=), the material list against the bot's inventory,
   and the AquariusProxy `litematica` builder controls. */
const BLD={inst:null,files:[],versions:[],sel:null,info:null,cfg:null,control:true,offline:false,timer:null,tick:0,
  status:null,inv:null,ver:localStorage.getItem('bldVer')||'',sig:{},busy:0,maxUp:64<<20};

(function(){ if(document.getElementById('bldCss')) return; const st=document.createElement('style'); st.id='bldCss'; st.textContent=`
.bld-files{display:flex;flex-direction:column;gap:2px;max-height:300px;overflow:auto}
.bld-f{display:flex;align-items:center;gap:.5rem;padding:.38rem .45rem;border-radius:8px;cursor:pointer;font-size:.74rem;border:1px solid transparent}
.bld-f:hover{background:#ffffff08}
.bld-f.on{border-color:var(--acc-dim);background:#3ddc9710}
.bld-f .n{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bld-f small{color:var(--dim);font-family:var(--mono);font-size:.6rem}
.bld-tag{font-size:.58rem;border:1px solid var(--line);border-radius:5px;padding:0 .3rem;color:var(--dim)}
.bld-tag.ok{color:var(--acc);border-color:var(--acc-dim)}
.bld-tag.cur{color:#7fd3ff;border-color:#7fd3ff66}
.bld-drop{border:1.5px dashed var(--line);border-radius:10px;padding:.7rem;text-align:center;font-size:.72rem;color:var(--dim);cursor:pointer;margin-bottom:.5rem}
.bld-drop.over{border-color:var(--acc);color:var(--acc);background:#3ddc970d}
.bld-prev{position:relative;width:100%;aspect-ratio:4/3;background:#06090c;border:1px solid var(--line);border-radius:10px;overflow:hidden}
.bld-prev iframe{position:absolute;inset:0;width:100%;height:100%;border:0}
.bld-prev .m{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:var(--dim);font-size:.74rem;text-align:center;padding:1rem}
.bld-mat{width:100%;border-collapse:collapse;font-size:.72rem}
.bld-mat td,.bld-mat th{padding:.22rem .35rem;border-bottom:1px solid #ffffff0a;text-align:right;white-space:nowrap}
.bld-mat th{color:var(--dim);font-weight:600;font-size:.62rem;text-transform:uppercase;letter-spacing:.05em}
.bld-mat td:first-child,.bld-mat th:first-child{text-align:left}
.bld-mat .vw-slot{width:26px;height:26px;display:inline-flex;vertical-align:middle;margin-right:.4rem}
.bld-mat tr.miss td.mi{color:var(--crash);font-weight:700}
.bld-mat tr.done td.mi{color:var(--acc)}
.bld-bar{height:8px;border-radius:5px;background:#ffffff14;overflow:hidden;margin:.35rem 0 .2rem}
.bld-bar i{display:block;height:100%;background:var(--acc);transition:width .5s}
.bld-warn{font-size:.7rem;color:var(--warn);margin:.3rem 0}
.bld-grid{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:.42rem .7rem;align-items:center;font-size:.72rem}
.bld-grid>span small{display:block;color:var(--dim);font-size:.6rem}
.bld-grid>.acr-row,.bld-grid>.vw-sw,.bld-grid>input,.bld-grid>.acr-seg{justify-self:end}
.bld-grid>.wide{grid-column:1/-1}
`; document.head.appendChild(st); })();

function bldFmtSize(n){ return n>=1048576?(n/1048576).toFixed(1)+' MB':n>=1024?Math.round(n/1024)+' KB':n+' B'; }
function bldFmtDate(t){ const d=new Date(t*1000); return d.toLocaleDateString()+' '+d.toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}); }
function bldCfgLit(){ return (BLD.cfg&&BLD.cfg.client&&BLD.cfg.client.extra&&BLD.cfg.client.extra.litematica)||null; }
function bldApi(sub){ return '/api/instances/'+encodeURIComponent(BLD.inst)+'/schematics'+(sub||''); }

async function bldSend(cmd){
  const r=await acrSend(BLD.inst,cmd);
  if(r.error==='forbidden'||/AutoCrafter on this bot/.test(r.lines[0]||'')) r.lines=['your role may not use the Schematic Builder on this bot'];
  return r;
}
function bldReply(cmd,r){
  const el=$('bldResult'); if(!el) return;
  el.innerHTML='<div class="vw-rcmd">› '+esc(cmd)+'</div>'+(r.lines||[]).map(l=>'<div'+(r.ok?'':' style="color:var(--crash)"')+'>'+esc(l)+'</div>').join('');
}
async function bldRun(cmd,opt){
  opt=opt||{}; if(!BLD.inst) return {ok:false};
  BLD.busy++;
  const r=await bldSend(cmd);
  BLD.busy--;
  if(!opt.quiet||!r.ok) bldReply(cmd,r);
  setTimeout(()=>bldLoadCfg(),300);
  if(!opt.noStatus) setTimeout(()=>bldStatus(true),700);
  return r;
}

function bldShow(inst){
  clearInterval(BLD.timer); BLD.timer=null;
  if(!inst){ BLD.inst=null; const fr=$('bldFrame'); if(fr) fr.src='about:blank'; return; }
  if(BLD.inst!==inst){ BLD.inst=inst; BLD.sel=null; BLD.info=null; BLD.cfg=null; BLD.status=null; BLD.inv=null; BLD.sig={}; BLD.stateFeed=undefined; BLD.hist=[]; bldBuild(); }
  bldLoadFiles(); bldLoadCfg().then(()=>bldStatus(true)); bldLoadInv();
  BLD.timer=setInterval(bldTick,3000);
}
function bldTick(){
  if(!BLD.inst||document.hidden) return;
  BLD.tick++;
  if(BLD.tick%3===0) bldStatus(true);
  if(BLD.tick%4===0){ bldLoadCfg(); bldLoadInv(); }
  if(BLD.tick%10===0) bldLoadFiles();
}

function bldBuild(){
  const el=$('vwBuildWrap'); if(!el) return;
  el.innerHTML=`
  <div id="bldNote"></div>
  <div class="vw-card"><div class="acr-head">
    <div class="vw-sec" style="margin:0">Schematic builder</div>
    <span class="vw-sw" id="bldSw" onclick="bldToggle()" title="arm / disarm the builder"><i></i></span>
    <div class="acr-status" id="bldStatus">loading…</div>
    <button class="vw-qbtn" onclick="bldStatus(false)">⟳ Status</button>
  </div>
  <div id="bldProg"></div></div>
  <div class="vw-cols" style="grid-template-columns:minmax(0,5fr) minmax(0,7fr)">
    <div class="vw-card"><div class="vw-sec">Schematics on this bot</div>
      <div class="bld-drop" id="bldDrop" onclick="$('bldPick').click()">⬆ Drop .litematic / .nbt / .schem files here, or click to pick from this device
        <input type="file" id="bldPick" accept=".litematic,.nbt,.schem,.schematic" multiple style="display:none" onchange="bldUpload(this.files);this.value=''">
        <div id="bldUpMsg" class="acr-dim" style="margin-top:.3rem"></div></div>
      <div class="bld-files" id="bldFiles"><div class="acr-dim">loading…</div></div>
      <div class="acr-dim" id="bldDir" style="margin-top:.4rem;word-break:break-all"></div>
    </div>
    <div class="vw-card"><div class="vw-sec" style="display:flex;align-items:center;gap:.5rem">Preview
        <span style="flex:1"></span>
        <span class="acr-dim" style="text-transform:none;letter-spacing:0;font-weight:400">textures</span>
        <select class="acr-sel" id="bldVer" onchange="BLD.ver=this.value;localStorage.setItem('bldVer',this.value);bldPreview(true)"></select></div>
      <div class="bld-prev"><iframe id="bldFrame" title="Schematic preview" allow="fullscreen"></iframe><div class="m" id="bldPrevMsg">Pick a schematic to see it in 3D.</div></div>
      <div id="bldInfo" style="margin-top:.45rem"></div>
      <div id="bldTex"></div>
    </div>
  </div>
  <div class="vw-cols" style="grid-template-columns:minmax(0,7fr) minmax(0,5fr)">
    <div class="vw-card"><div class="vw-sec" style="display:flex;align-items:center;gap:.5rem">Materials
      <span style="flex:1"></span><button class="vw-qbtn" onclick="bldCopyList()" title="Copy what's still missing as a shopping list">Copy missing</button></div>
      <div id="bldMats"><div class="acr-dim">Pick a schematic.</div></div></div>
    <div class="vw-card"><div class="vw-sec">Build</div><div id="bldCtl"></div></div>
  </div>
  <div class="vw-card"><div class="vw-sec">Bot reply</div><div id="bldResult" class="vw-result" style="max-height:260px">—</div></div>`;
  const d=$('bldDrop');
  ['dragenter','dragover'].forEach(e=>d.addEventListener(e,ev=>{ ev.preventDefault(); d.classList.add('over'); }));
  ['dragleave','drop'].forEach(e=>d.addEventListener(e,ev=>{ ev.preventDefault(); d.classList.remove('over'); }));
  d.addEventListener('drop',ev=>{ if(ev.dataTransfer&&ev.dataTransfer.files) bldUpload(ev.dataTransfer.files); });
}

/* ---------- files ---------- */
async function bldLoadFiles(){
  const inst=BLD.inst; if(!inst) return;
  let d; try{ d=await(await fetch(bldApi(),{cache:'no-store'})).json(); }catch(e){ d={error:String(e)}; }
  if(BLD.inst!==inst) return;
  if(d.error){ const f=$('bldFiles'); if(f) f.innerHTML='<div class="acr-dim">'+esc(d.error)+'</div>'; return; }
  BLD.files=d.files||[]; BLD.series=d.series||[]; BLD.versions=d.versions||[]; BLD.maxUp=d.max_upload||BLD.maxUp;
  if(!BLD.ver||BLD.versions.indexOf(BLD.ver)<0) BLD.ver=BLD.versions[BLD.versions.length-1]||'';
  const vs=$('bldVer'); if(vs&&(acrChanged('bldv',[BLD.versions,BLD.ver])||!vs.options.length)){ vs.innerHTML=BLD.versions.map(v=>'<option'+(v===BLD.ver?' selected':'')+'>'+esc(v)+'</option>').join(''); }
  const dir=$('bldDir'); if(dir) dir.textContent=d.dir?('Folder: '+d.dir):'';
  bldTexCheck();
  if(BLD.sel&&!BLD.files.some(f=>f.name===BLD.sel)){ BLD.sel=null; BLD.info=null; bldPreview(true); bldRenderMats(); }
  if(!BLD.sel){ const lit=bldCfgLit(); const cur=lit&&lit.schematicFile; const pick=BLD.files.find(f=>f.name===cur)||null; if(pick) bldSelect(pick.name); }
  bldRenderFiles(); bldRenderSeries();
}
function bldRenderFiles(){
  const el=$('bldFiles'); if(!el) return;
  const lit=bldCfgLit(), cur=lit&&lit.schematicFile;
  if(!BLD.files.length){ el.innerHTML='<div class="acr-dim">No schematics yet. Upload one above.</div>'; return; }
  el.innerHTML=BLD.files.map(f=>'<div class="bld-f'+(f.name===BLD.sel?' on':'')+'" onclick="bldSelect(\''+jsq(f.name)+'\')">'
    +'<div class="n">'+esc(f.name)+'<br><small>'+bldFmtSize(f.size)+' · '+bldFmtDate(f.mtime)+'</small></div>'
    +(f.name===cur?'<span class="bld-tag cur" title="loaded in the builder">loaded</span>':'')
    +(f.buildable?'':'<span class="bld-tag" title="the bot builds .litematic and .nbt; this one was converted to .nbt on upload">preview only</span>')
    +'<button class="acr-x" title="Delete from the bot" onclick="event.stopPropagation();bldDelete(\''+jsq(f.name)+'\')">✕</button></div>').join('');
}
async function bldUpload(list){
  const files=[...(list||[])]; if(!files.length||!BLD.inst) return;
  const msg=$('bldUpMsg'); const out=[];
  for(const f of files){
    if(!/\.(litematic|nbt|schem|schematic)$/i.test(f.name)){ out.push('✕ '+f.name+': not a schematic file'); continue; }
    if(f.size>BLD.maxUp){ out.push('✕ '+f.name+': bigger than '+Math.round(BLD.maxUp/1048576)+' MB'); continue; }
    if(msg) msg.textContent='Uploading '+f.name+'…';
    try{
      const r=await fetch(bldApi('/upload')+'?name='+encodeURIComponent(f.name),{method:'POST',body:f,headers:{'Content-Type':'application/octet-stream'}});
      const d=await r.json().catch(()=>({error:'HTTP '+r.status}));
      if(!r.ok||d.error){ out.push('✕ '+f.name+': '+(d.error||('HTTP '+r.status))); continue; }
      out.push('✓ '+d.file+(d.converted?' (converted to '+d.converted+' for the builder)':'')+(d.note?' — '+d.note:''));
      BLD.sel=null; await bldLoadFiles(); bldSelect(d.converted||d.file);
    }catch(e){ out.push('✕ '+f.name+': '+e); }
  }
  if(msg) msg.innerHTML=out.map(esc).join('<br>');
}
async function bldDelete(fn){
  if(!confirm('Delete '+fn+' from '+BLD.inst+'? This removes the file from the bot\'s schematics folder.')) return;
  const r=await fetch(bldApi('/delete'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({file:fn})});
  const d=await r.json().catch(()=>({error:'HTTP '+r.status}));
  if(d.error) alert(d.error);
  if(BLD.sel===fn){ BLD.sel=null; BLD.info=null; bldPreview(true); bldRenderMats(); }
  bldLoadFiles();
}
async function bldSelect(fn){
  BLD.sel=fn; BLD.info=null; bldRenderFiles(); bldPreview(true); bldRenderMats(); bldRenderCtl(true);
  const inf=$('bldInfo'); if(inf) inf.innerHTML='<div class="acr-dim">reading…</div>';
  let d; try{ d=await(await fetch(bldApi('/info')+'?file='+encodeURIComponent(fn),{cache:'no-store'})).json(); }catch(e){ d={error:String(e)}; }
  if(BLD.sel!==fn) return;
  BLD.info=d.error?null:d;
  if(inf) inf.innerHTML=d.error?'<div class="bld-warn">'+esc(d.error)+'</div>':bldInfoHtml(d);
  if(d.error){ const m=$('bldPrevMsg'); if(m){ m.style.display='flex'; m.textContent=d.error; } const fr=$('bldFrame'); if(fr) fr.src='about:blank'; }
  bldRenderMats();
}
function bldInfoHtml(d){
  const s=d.size||[0,0,0], u14=(d.unknown||{})['1.21.4']||[], uv=(d.unknown||{})[BLD.ver]||[];
  let h='<div class="acr-dim" style="font-size:.7rem">'+s[0]+' × '+s[1]+' × '+s[2]+' · <b style="color:var(--txt)">'+(d.blocks||0).toLocaleString()+'</b> blocks · '+(d.palette||0)+' block states · '+esc(d.format||'')
    +(d.name?' · "'+esc(d.name)+'"':'')+(d.author?' by '+esc(d.author):'')+(d.tiles?' · '+d.tiles+' block entities':'')+(d.entities?' · '+d.entities+' entities':'')+'</div>';
  if(u14.length) h+='<div class="bld-warn">⚠ Not in Minecraft 1.21.4, so the bot can\'t place: '+u14.slice(0,12).map(esc).join(', ')+(u14.length>12?' …':'')+'</div>';
  if(uv.length&&BLD.ver!=='1.21.4') h+='<div class="bld-warn">Unknown to the '+esc(BLD.ver)+' textures (shown magenta): '+uv.slice(0,8).map(esc).join(', ')+'</div>';
  return h;
}

/* ---------- texture bundles ---------- */
const BLD_TEX_WANT='26.3';
async function bldTexCheck(){
  const el=$('bldTex'); if(!el) return;
  if(BLD.versions.indexOf(BLD_TEX_WANT)>=0&&!BLD.texJob){ el.innerHTML=''; return; }
  let d; try{ d=await(await fetch('/api/mcassets/status',{cache:'no-store'})).json(); }catch(e){ return; }
  if(!d||d.error){ el.innerHTML=''; return; }
  const job=(d.jobs||{})[BLD_TEX_WANT]||null; BLD.texJob=job&&job.state==='running'?job:null;
  let h='';
  if(job&&job.state==='running') h='<div class="bld-warn" style="color:var(--txt)">⏳ Building '+BLD_TEX_WANT+' textures: '+esc(job.step||'')+'</div>';
  else if((d.built||[]).indexOf(BLD_TEX_WANT)<0){
    h='<div class="bld-warn">Textures for blocks up to Minecraft '+BLD_TEX_WANT+' aren\'t built on this box'+(d.built&&d.built.length?' (showing '+esc(d.built[d.built.length-1])+')':'')+'.'
      +(job&&job.state==='error'?' Last try failed: '+esc(job.error||''):'')+'</div>'
      +(d.owner?'<button class="vw-qbtn" onclick="bldTexBuild()" title="Downloads the official '+BLD_TEX_WANT+' game files from Mojang (about 100 MB) and builds the textures here. Takes a minute or two.">Build '+BLD_TEX_WANT+' textures</button>':'<div class="acr-dim">The owner can build them from this tab.</div>');
  } else if(job&&job.state==='done'){ h='<div class="acr-dim">'+BLD_TEX_WANT+' textures ready.</div>'; }
  el.innerHTML=h;
  if(BLD.texJob) setTimeout(bldTexCheck,2500);
  else if(job&&job.state==='done'&&BLD.versions.indexOf(BLD_TEX_WANT)<0){ BLD.ver=BLD_TEX_WANT; await bldLoadFiles(); bldPreview(true); }
}
async function bldTexBuild(){
  const r=await fetch('/api/mcassets/build',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({version:BLD_TEX_WANT})});
  const d=await r.json().catch(()=>({error:'HTTP '+r.status}));
  if(d.error) return alert(d.error);
  BLD.texJob=d.job||{state:'running'}; bldTexCheck();
}

/* ---------- preview ---------- */
function bldPreview(force){
  const fr=$('bldFrame'), m=$('bldPrevMsg'); if(!fr) return;
  if(!BLD.sel){ fr.src='about:blank'; fr.dataset.k=''; if(m){ m.style.display='flex'; m.textContent='Pick a schematic to see it in 3D.'; } return; }
  if(!BLD.ver){ if(m){ m.style.display='flex'; m.textContent='3D textures aren\'t built on this box yet. Use the button below.'; } return; }
  const k=BLD.inst+'|'+BLD.sel+'|'+BLD.ver;
  if(!force&&fr.dataset.k===k) return;
  fr.dataset.k=k;
  if(m) m.style.display='none';
  fr.src='/control/view3d.html?embed=1&inst='+encodeURIComponent(BLD.inst)+'&schem='+encodeURIComponent(BLD.sel)+'&ver='+encodeURIComponent(BLD.ver);
}

/* ---------- materials ---------- */
async function bldLoadInv(){
  const inst=BLD.inst; if(!inst) return;
  try{ const j=await(await fetch('/api/instances/'+encodeURIComponent(inst)+'/viewer/inventory',{cache:'no-store'})).json();
    if(BLD.inst!==inst||!j||j.offline) return;
    const have={};
    const add=(it,mult)=>{ if(!it||!it.name) return; const n=String(it.name).replace(/^minecraft:/,''); have[n]=(have[n]||0)+(it.count||1)*(mult||1);
      (it.contents||[]).forEach(c=>add(c,(it.count||1)*(mult||1))); };
    [...(j.hotbar||[]),...(j.main||[]),j.offHand].forEach(it=>add(it));
    if(acrChanged('bldinv',have)){ BLD.inv=have; bldRenderMats(); }
  }catch(e){}
}
function bldNeeds(){
  const d=BLD.info; if(!d) return null;
  const st=BLD.status, lit=bldCfgLit();
  const remaining=BLD.stateFeed&&st&&st.remaining&&lit&&lit.schematicFile===BLD.sel?st.remaining:null;
  return (d.materials||[]).map(([it,n])=>{ const k=it.replace(/^minecraft:/,''); const have=(BLD.inv||{})[k]||0;
    const need=remaining?(remaining[k]||0):n; return {k,total:n,need,have,miss:Math.max(0,need-have)}; });
}
function bldStacks(n){ if(!n) return '0'; const sh=Math.floor(n/1728), st=Math.floor((n%1728)/64), r=n%64;
  return (sh?sh+' shulker'+(sh>1?'s':'')+' ':'')+(st?st+'×64 ':'')+(r?'+'+r:'').trim(); }
function bldRenderMats(){
  const el=$('bldMats'); if(!el) return;
  if(!BLD.sel){ el.innerHTML='<div class="acr-dim">Pick a schematic.</div>'; return; }
  const rows=bldNeeds(); if(!rows){ el.innerHTML='<div class="acr-dim">reading…</div>'; return; }
  const live=BLD.stateFeed&&BLD.status&&BLD.status.remaining&&bldCfgLit()&&bldCfgLit().schematicFile===BLD.sel;
  const miss=rows.reduce((a,r)=>a+r.miss,0), tot=rows.reduce((a,r)=>a+r.need,0);
  el.innerHTML='<div class="acr-dim" style="margin-bottom:.35rem">'+rows.length+' materials · '+tot.toLocaleString()+' items '+(live?'still to place':'in total')
    +' · the bot carries '+(BLD.inv?Math.max(0,tot-miss).toLocaleString():'?')+' · <b style="color:'+(miss?'var(--crash)':'var(--acc)')+'">'+miss.toLocaleString()+' missing</b>'
    +(BLD.inv?'':' (inventory unknown: bot offline?)')+'<br>Counts what the bot carries (and inside shulkers when its proxy reports them), not chests.</div>'
    +'<div style="max-height:340px;overflow:auto"><table class="bld-mat"><tr><th>Item</th><th>'+(live?'Left':'Need')+'</th><th>Has</th><th>Missing</th><th>As stacks</th></tr>'
    +rows.map(r=>'<tr class="'+(r.miss?'miss':'done')+'"><td><span class="vw-slot">'+vwIconHtml(r.k)+'</span>'+esc(r.k.replace(/_/g,' '))+'</td><td>'+r.need.toLocaleString()+'</td><td>'+r.have.toLocaleString()
      +'</td><td class="mi">'+(r.miss?r.miss.toLocaleString():'✓')+'</td><td class="acr-dim">'+esc(bldStacks(r.miss||r.need))+'</td></tr>').join('')+'</table></div>';
}
function bldCopyList(){
  const rows=bldNeeds(); if(!rows) return;
  const t=rows.filter(r=>r.miss).map(r=>r.miss+' '+r.k+'  ('+bldStacks(r.miss)+')').join('\n')||'Nothing missing.';
  navigator.clipboard.writeText((BLD.sel||'')+' — missing materials\n'+t).then(()=>{ const b=event&&event.target; if(b){ const o=b.textContent; b.textContent='Copied'; setTimeout(()=>b.textContent=o,1200); } });
}

/* ---------- builder state + controls ---------- */
async function bldLoadCfg(){
  const inst=BLD.inst; if(!inst) return;
  let d; try{ d=await(await fetch('/api/instances/'+encodeURIComponent(inst)+'/control/config',{cache:'no-store'})).json(); }catch(e){ d={offline:true}; }
  if(BLD.inst!==inst) return;
  BLD.offline=!!(!d||d.offline); BLD.cfg=BLD.offline?null:d; BLD.control=!!(d&&d.server&&d.server.viewer&&d.server.viewer.control);
  bldNote();
  const lit=bldCfgLit(), sw=$('bldSw'); if(sw) sw.classList.toggle('on',!!(lit&&lit.enabled));
  if(acrChanged('bldcfg',lit)){ bldRenderFiles(); bldRenderCtl(); }
  if(!BLD.sel&&lit&&lit.schematicFile&&BLD.files.some(f=>f.name===lit.schematicFile)) bldSelect(lit.schematicFile);
}
function bldNote(){
  const n=$('bldNote'); if(!n) return;
  let h='';
  if(BLD.offline) h='<div class="vw-banner">This bot\'s viewer is offline, so the builder can\'t be reached. You can still upload, preview and delete schematics.</div>';
  else if(!bldCfgLit()) h='<div class="vw-banner">This bot\'s proxy has no Litematica builder.</div>';
  else if(!BLD.control) h='<div class="vw-banner">Control is read-only. Enable <code>server.viewer.control</code> on the bot to run the builder.</div>';
  if(n.innerHTML!==h) n.innerHTML=h;
}
function bldParseStatus(lines){
  const o={raw:lines.slice(1).join('\n'),phase:'',progress:null,skipped:0,remaining:null,outOf:[]};
  const txt=lines.join('\n');
  const ph=txt.match(/Phase:\s*([A-Z_]+)/); if(ph) o.phase=ph[1];
  const pr=txt.match(/Progress:\s*(\d+)\s*\/\s*(\d+)(?:\s*\((\d+) skipped\))?/); if(pr){ o.progress=[+pr[1],+pr[2]]; o.skipped=+(pr[3]||0); }
  const mm=txt.match(/Missing materials:\s*([\s\S]*?)(?:\n[A-Z][\w ()]*:|$)/);
  if(mm){ o.remaining={}; mm[1].split('\n').forEach(l=>{ const m=l.match(/([a-z0-9_:]+)\s+×(\d+)/); if(m) o.remaining[m[1].replace(/^minecraft:/,'')]=+m[2]; }); }
  const oo=txt.match(/Out of \(paused\):\s*([\s\S]*?)`/); if(oo) oo[1].split('\n').forEach(l=>{ const m=l.match(/([a-z0-9_:]+)\s+×(\d+)/); if(m) o.outOf.push([m[1],+m[2]]); });
  return o;
}
async function bldPollState(){
  const inst=BLD.inst; if(!inst) return false;
  try{ const j=await(await fetch('/api/instances/'+encodeURIComponent(inst)+'/control/state',{cache:'no-store'})).json();
    const L=j&&j.litematica; if(BLD.inst!==inst||!L) return false;
    BLD.stateFeed=true;
    BLD.status={phase:String(L.phase||''),progress:L.total?[L.done||0,L.total]:null,skipped:L.skipped||0,
      remaining:L.remaining?Object.fromEntries(Object.entries(L.remaining).map(([k,v])=>[k.replace(/^minecraft:/,''),v])):null,
      outOf:Object.entries(L.outOf||{})};
    return true;
  }catch(e){ return false; }
}
async function bldStatus(quiet){
  if(!BLD.inst||BLD.offline||!bldCfgLit()) { bldRenderStatus(); return; }
  if(quiet&&BLD.stateFeed!==false&&await bldPollState()){ bldRenderStatus(); bldRenderMats(); return; }
  if(BLD.stateFeed===undefined) BLD.stateFeed=false;
  if(!BLD.control){ bldRenderStatus(); return; }
  const r=await bldSend('litematica status');
  if(r.ok){ BLD.status=bldParseStatus(r.lines); BLD.statusAt=Date.now(); }
  if(!quiet) bldReply('litematica status',r);
  bldRenderStatus(); bldRenderMats();
}
function bldRenderStatus(){
  const el=$('bldStatus'), pg=$('bldProg'); if(!el) return;
  const s=BLD.status, lit=bldCfgLit();
  if(!lit){ el.textContent=BLD.offline?'bot offline':'—'; if(pg) pg.innerHTML=''; return; }
  const file=lit.schematicFile||'no schematic loaded';
  el.textContent=(s&&s.phase?s.phase.toLowerCase().replace(/_/g,' ')+' · ':'')+file+(lit.originSet?' at '+lit.originX+' '+lit.originY+' '+lit.originZ:' (origin not set)');
  if(!pg) return;
  let h='';
  if(s&&s.progress){ const [d,t]=s.progress, pc=t?Math.floor(d*1000/t)/10:0;
    h+='<div class="bld-bar"><i style="width:'+pc+'%"></i></div><div class="acr-dim">'+d.toLocaleString()+' / '+t.toLocaleString()+' placed ('+pc+'%)'+(s.skipped?' · '+s.skipped+' skipped':'')+bldEta(d,t)+'</div>'; }
  if(s&&s.outOf&&s.outOf.length) h+='<div class="bld-warn">Paused, out of: '+s.outOf.map(o=>esc(o[0])+' ×'+o[1]).join(', ')+'. Refill and press Start, or skip below.</div>';
  if(pg.innerHTML!==h) pg.innerHTML=h;
}
function bldEta(d,t){
  const h=BLD.hist||(BLD.hist=[]); const now=Date.now();
  if(!h.length||h[h.length-1][1]!==d) h.push([now,d]);
  while(h.length&&now-h[0][0]>600000) h.shift();
  if(h.length<2) return '';
  const rate=(h[h.length-1][1]-h[0][1])/((h[h.length-1][0]-h[0][0])/1000);
  if(!(rate>0)) return '';
  const left=(t-d)/rate, hh=Math.floor(left/3600), mm=Math.round((left%3600)/60);
  return ' · '+rate.toFixed(1)+' blocks/s · about '+(hh?hh+' h ':'')+mm+' min left';
}
function bldToggle(){ const lit=bldCfgLit(); if(!lit) return; bldRun('litematica '+(lit.enabled?'off':'on')); }
function bldSw(on,cmd,label,sub){ return '<span>'+label+(sub?'<small>'+sub+'</small>':'')+'</span><span class="vw-sw'+(on?' on':'')+'" onclick="bldRun(\''+cmd+' '+(on?'off':'on')+'\')"><i></i></span>'; }
function bldXYZ(id,vals,w){ return ['X','Y','Z'].map((a,i)=>'<input class="acr-in" id="'+id+a+'" style="width:'+(w||62)+'px" placeholder="'+a+'" inputmode="numeric" value="'+(vals?vals[i]:'')+'">').join(''); }
function bldReadXYZ(id){ const v=['X','Y','Z'].map(a=>parseInt((($(id+a)||{}).value||'').trim(),10)); return v.some(isNaN)?null:v; }
function bldRenderCtl(force){
  const el=$('bldCtl'); if(!el) return;
  if(!force&&el.contains(document.activeElement)) return;
  const lit=bldCfgLit();
  if(!lit){ el.innerHTML='<div class="acr-dim">'+(BLD.offline?'Bot offline.':'No builder on this bot.')+'</div>'; return; }
  const loaded=lit.schematicFile||'', selB=BLD.files.find(f=>f.name===BLD.sel), canLoad=selB&&selB.buildable;
  // settings newer AquariusProxy versions have: only shown when the bot's config has them
  const hasFast='fastPlace' in lit, hasEly='elytraTravel' in lit, hasSeries='splitBlocks' in lit, hasLog='handBack' in lit;
  const seg=(v,cmd,opts)=>'<span class="acr-seg">'+opts.map(o=>'<button class="'+(v===o?'on':'')+'" onclick="bldRun(\''+cmd+' '+o+'\')">'+o+'</button>').join('')+'</span>';
  el.innerHTML='<div class="bld-grid">'
    +'<span>Loaded schematic<small>'+(loaded?esc(loaded):'none')+'</small></span><span class="acr-row">'
      +(BLD.sel?'<button class="vw-qbtn"'+(canLoad?'':' disabled title="not a schematic the bot can build"')+' onclick="bldRun(\'litematica load '+jsq(BLD.sel)+'\')">Load '+esc(BLD.sel.length>22?BLD.sel.slice(0,20)+'…':BLD.sel)+'</button>':'<span class="acr-dim">pick a file</span>')+'</span>'
    +'<span>Build origin<small>the schematic\'s lowest corner goes here</small></span><span class="acr-row"><button class="vw-qbtn" onclick="bldRun(\'litematica origin here\')" title="where the bot stands now">Bot\'s position</button></span>'
    +'<span class="acr-row wide" style="justify-content:flex-end"><span class="acr-dim" style="margin-right:auto">or type it</span>'+bldXYZ('bldO',lit.originSet?[lit.originX,lit.originY,lit.originZ]:null)
      +'<button class="vw-qbtn" onclick="const v=bldReadXYZ(\'bldO\');if(!v)return alert(\'Enter whole-number X, Y and Z.\');bldRun(\'litematica origin \'+v.join(\' \'))">Set</button></span>'
    +'<span class="acr-row wide" style="gap:.4rem;margin:.2rem 0"><button class="vw-qbtn" style="border-color:var(--acc-dim);color:var(--acc);font-weight:700" onclick="bldRun(\'litematica start\')">▶ Start</button>'
      +'<button class="vw-qbtn" onclick="bldRun(\'litematica pause\')">❚❚ Pause</button><button class="vw-qbtn" onclick="if(confirm(\'Stop the build and disarm the builder?\'))bldRun(\'litematica stop\')">■ Stop</button>'
      +'<button class="vw-qbtn" onclick="bldGhost()" title="Open the live 3D view with the schematic drawn where it will be built">👻 Ghost in 3D</button></span>'
    +'<span>Out of a material<small>pause and alert, or keep going and skip those blocks</small></span>'+seg(lit.onMissing||'pause','litematica missing',['pause','continue'])
    +'<span>Skip missing blocks<small>when paused for materials</small></span><span class="acr-row"><input class="acr-in n" id="bldSkipN" type="number" min="1" value="10">'
      +'<button class="vw-qbtn" onclick="const n=parseInt($(\'bldSkipN\').value,10);if(n>0)bldRun(\'litematica skip \'+n)">Skip</button><button class="vw-qbtn" onclick="if(confirm(\'Skip every missing block?\'))bldRun(\'litematica skip all\')">All</button></span>'
    +'<span>Scaffold block<small>used to climb, removed at the end</small></span><span class="acr-row"><input class="acr-in" id="bldScaf" list="acrItemList" style="width:120px" value="'+esc(lit.scaffoldItem||'netherrack')+'">'
      +'<button class="vw-qbtn" onclick="const v=$(\'bldScaf\').value.trim().toLowerCase().replace(/ /g,\'_\');if(v)bldRun(\'litematica scaffold \'+v)">Set</button></span>'
    +'<span>Reach<small>blocks, 2 to 6</small></span><span class="acr-row"><input class="acr-in n" id="bldReach" type="number" min="2" max="6" step="0.5" value="'+(lit.reach||4.5)+'">'
      +'<button class="vw-qbtn" onclick="const v=parseFloat($(\'bldReach\').value);if(v>=2&&v<=6)bldRun(\'litematica reach \'+v);else alert(\'2 to 6\')">Set</button></span>'
    +(hasFast?''
    +'<span class="wide" style="border-top:1px dashed #ffffff14;margin-top:.3rem;padding-top:.45rem;color:var(--dim);font-size:.66rem;text-transform:uppercase;letter-spacing:.06em">Speed &amp; getting around</span>'
    +bldSw(!!lit.fastPlace,'litematica fast','Fast placing','plain blocks go down without a pause between each, several at a time')
    +'<span>Pause after each block<small>ticks, for blocks placed one at a time (lower = faster)</small></span><span class="acr-row"><input class="acr-in n" id="bldSettle" type="number" min="1" max="40" value="'+(lit.settleTicks||8)+'">'
      +'<button class="vw-qbtn" onclick="const v=parseInt($(\'bldSettle\').value,10);if(v>=1&&v<=40)bldRun(\'litematica settle \'+v);else alert(\'1 to 40\')">Set</button></span>'
    :'')
    +(hasEly?''
    +bldSw(!!lit.elytraTravel,'litematica elytra','Fly with an elytra','needs an elytra and rockets; instead of climbing on scaffold')
    +'<span>Fly when<small>farther than this many blocks, or this many up (big builds: 200 and 64)</small></span><span class="acr-row"><input class="acr-in n" id="bldElyD" type="number" min="4" max="512" value="'+(lit.elytraMinDistance||24)+'" title="blocks away"><input class="acr-in n" id="bldElyR" type="number" min="2" max="64" value="'+(lit.elytraMinRise||5)+'" title="blocks up">'
      +'<button class="vw-qbtn" onclick="const d=parseInt($(\'bldElyD\').value,10),r=parseInt($(\'bldElyR\').value,10);if(d>=4&&d<=512)bldRun(\'litematica elytra distance \'+d);if(r>=2&&r<=64)setTimeout(()=>bldRun(\'litematica elytra rise \'+r),400)">Set</button></span>'
    :'')
    +(hasSeries?''
    +'<span class="wide" style="border-top:1px dashed #ffffff14;margin-top:.3rem;padding-top:.45rem;color:var(--dim);font-size:.66rem;text-transform:uppercase;letter-spacing:.06em">Convert &amp; split</span>'
    +'<span>Convert selected<small>'+(BLD.sel?esc(BLD.sel):'pick a file')+'</small></span><span class="acr-row">'+['litematic','schem','nbt'].map(f=>'<button class="vw-qbtn"'+(BLD.sel?'':' disabled')+' onclick="bldRun(\'litematica convert '+jsq(BLD.sel||'')+' --to='+f+'\');setTimeout(bldLoadFiles,4000)">.'+f+'</button>').join('')+'</span>'
    +'<span>Split selected<small>cut a huge build into parts; several bots can share them</small></span><span class="acr-row"><input class="acr-in n" id="bldSplitN" type="number" min="500" step="1000" value="'+(lit.splitBlocks||20000)+'" title="blocks per part"><span class="acr-dim">per part</span></span>'
    +'<span>Leave out natural terrain<small>stone, deepslate, blackstone, dirt, grass, ores… (for builds saved with the ground)</small></span><span class="vw-sw'+(BLD.splitTerrain?' on':'')+'" onclick="BLD.splitTerrain=!BLD.splitTerrain;bldRenderCtl(true)"><i></i></span>'
    +'<span class="acr-row wide" style="justify-content:flex-end"><input class="acr-in" id="bldSplitEx" style="flex:1;min-width:0" placeholder="also leave out (comma list, optional)"><input class="acr-in" id="bldSplitArea" style="width:150px" placeholder="area x0,z0,x1,z1 (optional)">'
      +'<button class="vw-qbtn"'+(BLD.sel?'':' disabled')+' onclick="bldSplit()">Split</button><button class="vw-qbtn" onclick="bldRun(\'litematica tools\')" title="progress of the last split / convert">Progress</button></span>'
    +'<span class="wide" style="border-top:1px dashed #ffffff14;margin-top:.3rem;padding-top:.45rem;color:var(--dim);font-size:.66rem;text-transform:uppercase;letter-spacing:.06em">Series &amp; fleet</span>'
    +'<span class="wide" id="bldSeries"></span>'
    +'<span>Fleet name<small>the name this bot claims parts under</small></span><span class="acr-row"><input class="acr-in" id="bldFleet" style="width:120px" value="'+esc(lit.fleetName||'')+'" placeholder="account name">'
      +'<button class="vw-qbtn" onclick="const v=$(\'bldFleet\').value.trim();if(v)bldRun(\'litematica fleet name \'+v)">Set</button></span>'
    +'<span>Schematics folder<small>give every fleet bot the same folder</small></span><span class="acr-row wide" style="justify-content:flex-end"><input class="acr-in" id="bldFolder" style="flex:1;min-width:0" value="'+esc(lit.schematicsDir||'run/schematics')+'">'
      +'<button class="vw-qbtn" onclick="const v=$(\'bldFolder\').value.trim();if(v)bldRun(\'litematica folder \'+v);setTimeout(bldLoadFiles,1500)">Set</button></span>'
    :'')
    +'<span class="wide" style="border-top:1px dashed #ffffff14;margin-top:.3rem;padding-top:.45rem;color:var(--dim);font-size:.66rem;text-transform:uppercase;letter-spacing:.06em">Restocking</span>'
    +'<span>Storage area<small>'+(lit.storageSet?lit.storageX1+' '+lit.storageY1+' '+lit.storageZ1+' to '+lit.storageX2+' '+lit.storageY2+' '+lit.storageZ2:'chests within '+(lit.restockRadius||16)+' of the origin')+'</small></span>'
      +(lit.storageSet?'<span class="acr-row"><button class="vw-qbtn" onclick="bldRun(\'litematica storage clear\')">Clear</button></span>':'<span></span>')
    +'<span class="acr-row wide" style="justify-content:flex-end"><span class="acr-dim" style="margin-right:auto">corner 1</span>'+bldXYZ('bldS1',lit.storageSet?[lit.storageX1,lit.storageY1,lit.storageZ1]:null,56)+'</span>'
    +'<span class="acr-row wide" style="justify-content:flex-end"><span class="acr-dim" style="margin-right:auto">corner 2</span>'+bldXYZ('bldS2',lit.storageSet?[lit.storageX2,lit.storageY2,lit.storageZ2]:null,56)
      +'<button class="vw-qbtn" onclick="const a=bldReadXYZ(\'bldS1\'),b=bldReadXYZ(\'bldS2\');if(!a||!b)return alert(\'Enter both corners.\');bldRun(\'litematica storage \'+a.concat(b).join(\' \'))">Set</button></span>'
    +'<span>Empties chest<small>'+(lit.emptiesSet?lit.emptiesX+' '+lit.emptiesY+' '+lit.emptiesZ:'empty shulkers go back where they came from')+'</small></span>'
      +(lit.emptiesSet?'<span class="acr-row"><button class="vw-qbtn" onclick="bldRun(\'litematica empties clear\')">Clear</button></span>':'<span></span>')
    +'<span class="acr-row wide" style="justify-content:flex-end">'+bldXYZ('bldE',lit.emptiesSet?[lit.emptiesX,lit.emptiesY,lit.emptiesZ]:null,56)
      +'<button class="vw-qbtn" onclick="const v=bldReadXYZ(\'bldE\');if(!v)return alert(\'Enter whole-number X, Y and Z.\');bldRun(\'litematica empties \'+v.join(\' \'))">Set</button></span>'
    +'<span>Shulkers carried per trip<small>0 = as many as fit</small></span><span class="acr-row"><input class="acr-in n" id="bldCarry" type="number" min="0" max="30" value="'+(lit.carryShulkers||0)+'">'
      +'<button class="vw-qbtn" onclick="const v=parseInt($(\'bldCarry\').value,10);if(v>=0&&v<=30)bldRun(\'litematica carry \'+v)">Set</button></span>'
    +bldSw(lit.restockFromChests!==false,'litematica restock chests','Take from loose chest stacks')
    +bldSw(lit.restockFromShulkers!==false,'litematica restock shulkers','Take from shulkers')
    +(hasLog?bldSw(lit.kitShulkers!==false,'litematica kit','Take just what\'s needed at the storage','opens a shulker there and leaves it, instead of carrying the whole thing'):'')
    +(hasLog?bldSw(lit.handBack!==false,'litematica handback','Hand back half-used shulkers','on each trip, so other bots can use them'):'')
    +(hasLog?bldSw(!!lit.craftMissing,'litematica craft','Craft what runs out','planks from logs, stairs, doors… from what it carries; carry a crafting table'):'')
    +bldSw(!!lit.useEnderChest,'litematica echest','Ender chest overflow','extra shulkers go in its ender chest; needs an ender chest and a silk-touch pickaxe')
    +(hasLog&&lit.useEnderChest?'<span>Extra shulkers per trip<small>for the ender chest</small></span><span class="acr-row"><input class="acr-in n" id="bldEcN" type="number" min="1" max="27" value="'+(lit.enderChestShulkers||12)+'">'
      +'<button class="vw-qbtn" onclick="const v=parseInt($(\'bldEcN\').value,10);if(v>=1&&v<=27)bldRun(\'litematica echest shulkers \'+v)">Set</button></span>':'')
    +(hasLog?'<span>Material check<small>what\'s left to build against what\'s in storage (and what the fleet carries)</small></span><span class="acr-row"><button class="vw-qbtn" onclick="bldRun(\'litematica check\')">Check</button></span>':'')
    +'<span>Search radius<small>when no storage area is set</small></span><span class="acr-row"><input class="acr-in n" id="bldRad" type="number" min="1" max="64" value="'+(lit.restockRadius||16)+'">'
      +'<button class="vw-qbtn" onclick="const v=parseInt($(\'bldRad\').value,10);if(v>0)bldRun(\'litematica restock radius \'+v)">Set</button></span>'
    +'</div>';
  bldRenderSeries();
}
function bldSplit(){
  if(!BLD.sel) return;
  const n=parseInt(($('bldSplitN')||{}).value,10)||20000, ex=(($('bldSplitEx')||{}).value||'').trim().replace(/\s+/g,''), ar=(($('bldSplitArea')||{}).value||'').trim().replace(/\s+/g,'');
  if(ar&&!/^-?\d+,-?\d+,-?\d+,-?\d+$/.test(ar)) return alert('Area is x0,z0,x1,z1 inside the schematic, e.g. 0,0,255,255');
  bldRun('litematica split '+BLD.sel+' --blocks='+n+(BLD.splitTerrain?' --terrain':'')+(ex?' --exclude='+ex:'')+(ar?' --area='+ar:''));
  setTimeout(bldLoadFiles,5000);
}
function bldRenderSeries(){
  const el=$('bldSeries'); if(!el||el.contains(document.activeElement)) return;
  const lit=bldCfgLit()||{}, cur=lit.seriesDir||'', S=BLD.series||[];
  if(!S.length){ el.innerHTML='<div class="acr-dim">No split builds yet. Split a schematic above; its parts show up here.</div>'; return; }
  el.innerHTML=S.map(x=>{
    const pc=x.blocks?Math.floor(x.doneBlocks*1000/x.blocks)/10:0, on=x.name===cur;
    return '<div class="bld-f'+(on?' on':'')+'" style="cursor:default;display:block">'
      +'<div style="display:flex;align-items:center;gap:.4rem"><b>'+esc(x.name)+'</b>'+(on?'<span class="bld-tag cur">this bot</span>':'')+'<span style="flex:1"></span>'
      +(on?'<button class="vw-qbtn" onclick="bldRun(\'litematica series status\')">Status</button><button class="vw-qbtn" onclick="bldRun(\'litematica series materials\')" title="writes materials.txt with what the whole series needs">Materials</button><button class="vw-qbtn" onclick="bldRun(\'litematica series off\')">Leave</button>'
          :'<button class="vw-qbtn" onclick="bldRun(\'litematica series '+jsq(x.name)+'\');setTimeout(bldLoadFiles,1500)">Use on this bot</button>')
      +'<button class="vw-qbtn" onclick="if(confirm(\'Forget which parts are done in '+jsq(x.name)+'? Every part becomes free again.\'))bldRun(\'litematica series reset\')"'+(on?'':' disabled')+'>Reset</button></div>'
      +'<small class="acr-dim">'+x.parts+' parts · '+(x.blocks||0).toLocaleString()+' blocks'+(x.excluded?' · '+x.excluded+' terrain types left out':'')+' · from '+esc(x.source||'?')
      +(x.origin?' · origin '+x.origin.join(' '):' · origin not set')+'</small>'
      +'<div class="bld-bar"><i style="width:'+pc+'%"></i></div><small class="acr-dim">'+x.done+' / '+x.parts+' parts done ('+pc+'%)'
      +(x.active.length?' · building: '+x.active.map(a=>esc(a.bot)+' #'+a.part+' '+a.placed+'/'+a.blocks).join(', '):'')+'</small></div>';
  }).join('');
}
function bldGhost(){
  try{ localStorage.setItem('abm3dGhost','1'); }catch(e){}
  if(typeof vwSetTab==='function') vwSetTab('pov');
}
