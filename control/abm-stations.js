/* ---------- Renamer + BundleMaker panels (viewer → 🏷 Rename / Bundles tab) ---------- */
(function(){ if(document.getElementById('stnCss')) return; const st=document.createElement('style'); st.id='stnCss'; st.textContent=`
.stn-pick{display:inline-flex;border:1px solid var(--line);border-radius:9px;overflow:hidden;margin-bottom:.7rem}
.stn-pick button{border:0;border-right:1px solid var(--line);background:var(--panel);color:var(--dim);font-size:.74rem;padding:.4rem .9rem;cursor:pointer;margin:0;width:auto}
.stn-pick button:last-child{border-right:0}
.stn-pick button.on{background:var(--acc);color:#000;font-weight:700}
.stn-rule .acr-k b{font-weight:600}
.stn-rule .stn-name{font-family:var(--mono);color:var(--acc);max-width:46%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.stn-chest{display:grid;grid-template-columns:1fr auto;gap:.3rem .6rem;align-items:center;padding:.4rem 0;border-bottom:1px solid #ffffff0a;font-size:.72rem}
.stn-chest:last-child{border-bottom:0}
.stn-chest small{display:block;color:var(--dim);font-size:.6rem;font-family:var(--mono)}
.stn-chest .acr-row{justify-content:flex-end}
.stn-chest .acr-in{width:56px}
.stn-off{opacity:.45}
`; document.head.appendChild(st); })();

const STN={inst:null,mod:'renamer',cfg:{},status:{},offline:false,control:true,timer:null,tick:0,sig:{},ruleKind:'item'};
const STN_MODS={
  renamer:{cmd:'rename',key:'renamer',title:'Renamer',perm:'the Renamer'},
  bundles:{cmd:'bundlemaker',key:'bundleMaker',title:'BundleMaker',perm:'the BundleMaker'}
};
try{ const m=localStorage.getItem('abmStnMod'); if(STN_MODS[m]) STN.mod=m; }catch(e){}

async function stnSend(inst,cmd){
  try{ const r=await fetch('/api/instances/'+encodeURIComponent(inst)+'/control/command',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({command:cmd})});
    let d; try{ d=await r.json(); }catch(e){ d={error:'HTTP '+r.status}; }
    if(d.offline) d.error=d.error||'bot viewer is offline';
    if(r.status===403) d.error=d.error==='forbidden'?'your role may not use '+STN_MODS[STN.mod].perm+' on this bot':(d.error==='control disabled'?'control is off on this bot (server.viewer.control)':(d.error||'forbidden'));
    let lines=(d.lines||[]).map(l=>String(l).replace(/\n+$/,''));
    if(!/ status$/.test(cmd)){ const fi=lines.findIndex((l,i)=>i>0&&/^Enabled: (on|off)$/.test(l)&&/^State: /.test(lines[i+1]||'')); if(fi>0) lines=lines.slice(0,fi); }
    const bad=!!d.error||/^(unknown|names must|no chest|no rule|incorrect|error)/i.test(String(lines[0]||''));
    return {ok:!bad,lines:lines.length?lines:[d.error||'(no output)'],error:d.error};
  }catch(e){ return {ok:false,lines:['error: '+e],error:String(e)}; }
}
function stnField(lines,name){ const p=name+': '; const l=(lines||[]).find(x=>x.indexOf(p)===0); return l?l.slice(p.length):''; }

function stnShow(inst){
  clearInterval(STN.timer); STN.timer=null;
  if(!inst){ STN.inst=null; return; }
  if(STN.inst!==inst){ STN.inst=inst; STN.cfg={}; STN.status={}; STN.sig={}; stnBuild(); }
  stnLoad(true); STN.timer=setInterval(stnTick,3000);
}
function stnPick(m){
  if(!STN_MODS[m]||STN.mod===m) return; STN.mod=m;
  try{ localStorage.setItem('abmStnMod',m); }catch(e){}
  STN.sig={}; stnBuild(); stnRender(true); stnStatusNow(true);
}
function stnBuild(){
  const el=$('vwStnWrap'); if(!el) return;
  const M=STN_MODS[STN.mod];
  const pick='<div class="stn-pick">'+Object.keys(STN_MODS).map(k=>'<button class="'+(k===STN.mod?'on':'')+'" onclick="stnPick(\''+k+'\')">'+(k==='renamer'?'🏷 Renamer':'🎒 BundleMaker')+'</button>').join('')+'</div>';
  const head=`<div class="vw-card"><div class="acr-head">
    <div class="vw-sec" style="margin:0">${M.title}</div>
    <span class="vw-sw" id="stnSw" onclick="stnToggle()" title="start / stop"><i></i></span>
    <div class="acr-status" id="stnStatus">loading…</div>
    <button class="vw-qbtn" onclick="stnStatusNow()">⟳ Status</button>
  </div><div class="acr-dim" id="stnSub" style="margin-top:.35rem;font-family:var(--mono)"></div></div>`;
  let body;
  if(STN.mod==='renamer') body=`
  <div class="vw-cols" style="grid-template-columns:1fr 1fr">
    <div class="vw-card"><div class="vw-sec">Rename rules <span class="acr-dim" style="text-transform:none;letter-spacing:0;font-weight:400">a whole stack costs one level</span></div>
      <div id="rnRules"></div>
      <div style="border-top:1px dashed #ffffff14;margin-top:.5rem;padding-top:.55rem" id="rnAdd"></div>
      <datalist id="stnItemList">${((window.ABMItems&&ABMItems.all)||(typeof ACR_ITEMS!=='undefined'?ACR_ITEMS:[])).map(i=>'<option value="'+i+'">').join('')}</datalist>
    </div>
    <div class="vw-card"><div class="vw-sec">Chests &amp; settings</div><div id="rnSettings"></div></div>
  </div>`;
  else body=`
  <div class="vw-cols" style="grid-template-columns:1fr 1fr">
    <div class="vw-card"><div class="vw-sec">What to make</div><div id="bmMake"></div></div>
    <div class="vw-card"><div class="vw-sec">Automate with chests</div><div id="bmAuto"></div></div>
  </div>`;
  el.innerHTML=pick+'<div id="stnNote"></div>'+head+body+'<div class="vw-card"><div class="vw-sec">Bot reply</div><div id="stnResult" class="vw-result" style="max-height:220px">—</div></div>';
  if(STN.mod==='renamer') rnRenderAdd();
}
async function stnLoad(force){
  const inst=STN.inst; if(!inst) return;
  let d=null; try{ d=await(await fetch('/api/instances/'+encodeURIComponent(inst)+'/control/config',{cache:'no-store'})).json(); }catch(e){}
  if(inst!==STN.inst) return;
  STN.offline=!d||!!d.offline;
  const ex=(d&&d.client&&d.client.extra)||{};
  STN.cfg={renamer:ex.renamer||null,bundles:ex.bundleMaker||null};
  STN.control=!!(d&&d.server&&d.server.viewer&&d.server.viewer.control);
  stnRender(force);
  if(force) stnStatusNow(true);
}
async function stnTick(){
  if(document.hidden||!STN.inst) return;
  STN.tick++;
  const c=STN.cfg[STN.mod];
  if(c&&c.enabled&&STN.control) stnStatusNow(true);
  if(STN.tick%5===0) stnLoad(false);
}
function stnChanged(part,data){ const s=JSON.stringify(data); if(STN.sig[part]===s) return false; STN.sig[part]=s; return true; }
function stnNote(){
  const n=$('stnNote'); if(!n) return; const M=STN_MODS[STN.mod]; let h='';
  if(STN.offline) h='<div class="vw-banner">This bot’s viewer is offline, so the '+M.title+' can’t be reached. Start the bot (and turn on its viewer on the Map tab).</div>';
  else if(!STN.cfg[STN.mod]) h='<div class="vw-banner">This bot’s AquariusProxy has no '+M.title+' yet. It arrives with the next AquariusProxy update.</div>';
  else if(!STN.control) h='<div class="vw-banner">Control is read-only. Enable <code>server.viewer.control</code> on the bot to change the '+M.title+'.</div>';
  n.innerHTML=h;
}
function stnRender(force){
  if(force) STN.sig={};
  stnNote();
  const c=STN.cfg[STN.mod], s=STN.status[STN.mod]||{};
  const sw=$('stnSw'); if(sw){ sw.classList.toggle('on',!!(c&&c.enabled)); sw.classList.toggle('na',!c); }
  const st=$('stnStatus'); if(st) st.textContent=c?(s.state||(c.enabled?'running…':'stopped')):(STN.offline?'offline':'not available');
  const sb=$('stnSub'); if(sb) sb.textContent=c&&s.sub?s.sub:'';
  if(STN.mod==='renamer'){
    if(stnChanged('r',c&&c.rules)) rnRenderRules();
    const se=$('rnSettings'); if(se&&!se.contains(document.activeElement)&&stnChanged('rs',c)) rnRenderSettings();
  } else {
    const a=$('bmMake'), b=$('bmAuto');
    if(a&&!a.contains(document.activeElement)&&stnChanged('bm',c)) bmRenderMake();
    if(b&&!b.contains(document.activeElement)&&stnChanged('ba',c)) bmRenderAuto();
  }
}
function stnShowReply(cmd,r){
  const el=$('stnResult'); if(!el) return;
  el.innerHTML='<div class="vw-rcmd">› '+esc(cmd)+'</div>'+(r.lines||[]).map(l=>'<div'+(r.ok?'':' style="color:var(--crash)"')+'>'+esc(l)+'</div>').join('');
}
async function stnRun(cmd,opt){
  opt=opt||{}; if(!STN.inst) return {ok:false};
  const r=await stnSend(STN.inst,cmd);
  if(!opt.quiet||!r.ok) stnShowReply(cmd,r);
  if(!opt.noReload) setTimeout(()=>stnLoad(false),250);
  return r;
}
async function stnStatusNow(quiet){
  const mod=STN.mod, M=STN_MODS[mod];
  if(!STN.inst||!STN.cfg[mod]) return;
  const r=await stnSend(STN.inst,M.cmd+' status');
  if(mod!==STN.mod) return;
  if(r.ok){
    const sub=mod==='renamer'?stnField(r.lines,'Station'):'';
    STN.status[mod]={state:stnField(r.lines,'State'),sub:sub&&!/^anvil -, output -, xp chest -, sources 0$/.test(sub)?'Station: '+sub:''};
    const en=stnField(r.lines,'Enabled'); if(en&&STN.cfg[mod]) STN.cfg[mod].enabled=en==='on';
    stnRender(false);
  }
  if(!quiet) stnShowReply(M.cmd+' status',r);
}
function stnToggle(){ const c=STN.cfg[STN.mod]; if(!c) return; stnRun(STN_MODS[STN.mod].cmd+' '+(c.enabled?'off':'on')).then(()=>setTimeout(()=>stnStatusNow(true),600)); }

function stnSwitch(on,cmd,label,sub){ return '<span>'+label+(sub?'<small>'+sub+'</small>':'')+'</span><span class="vw-sw'+(on?' on':'')+'" onclick="stnRun(\''+cmd+' '+(on?'off':'on')+'\')"><i></i></span>'; }
function stnNum(v,cmd,label,sub,min,max){ return '<span>'+label+(sub?'<small>'+sub+'</small>':'')+'</span><input class="acr-in n" type="number" min="'+min+'" max="'+max+'" value="'+v+'" onchange="stnRunNum(\''+cmd+'\',this,'+min+','+max+')">'; }
function stnRunNum(cmd,el,min,max){ const n=parseInt(el.value,10); if(isNaN(n)||n<min||n>max){ alert('Enter a number from '+min+' to '+max+'.'); return; } stnRun(cmd+' '+n); }
function stnChest(id,label,sub,set,x,y,z,cmd,clearable){
  return '<div class="stn-chest"><span>'+label+'<small>'+(set?('at '+x+' '+y+' '+z):sub)+'</small></span>'
    +'<span class="acr-row"><button class="vw-qbtn" onclick="stnRun(\''+cmd+' here\')" title="the chest, trapped chest or barrel nearest the bot (within 5 blocks)">Nearest chest</button>'
    +(clearable&&set?'<button class="acr-x" onclick="stnRun(\''+cmd+' clear\')" title="clear">✕</button>':'')+'</span>'
    +'<span class="acr-row" style="grid-column:1/-1"><span class="acr-dim" style="margin-right:auto">or coordinates</span>'
    +['X','Y','Z'].map((a,i)=>'<input class="acr-in" id="'+id+a+'" placeholder="'+a+'" inputmode="numeric" value="'+(set?[x,y,z][i]:'')+'">').join('')
    +'<button class="vw-qbtn" onclick="stnSetChest(\''+id+'\',\''+cmd+'\')">Set</button></span></div>';
}
function stnSetChest(id,cmd){ const v=['X','Y','Z'].map(a=>parseInt(($(id+a)||{}).value,10)); if(v.some(isNaN)) return alert('Enter whole-number X, Y and Z.'); stnRun(cmd+' '+v.join(' ')); }

/* ---------- Renamer ---------- */
function rnLabel(k){ return k==='*'?'Every item':(k==='shulkers'?'Shulker boxes (any colour)':k.replace(/_/g,' ').replace(/\b\w/g,m=>m.toUpperCase())); }
function rnIcon(k){ return vwIconHtml(k==='*'?'name_tag':(k==='shulkers'?'shulker_box':k)); }
function rnRenderRules(){
  const el=$('rnRules'); if(!el) return; const c=STN.cfg.renamer;
  if(!c){ el.innerHTML='<div class="acr-dim">—</div>'; return; }
  const rules=Object.entries(c.rules||{});
  if(!rules.length){ el.innerHTML='<div class="acr-dim" style="padding:.3rem .2rem">No rules yet. Add one below: the bot only renames items that match a rule.</div>'; return; }
  el.innerHTML=rules.map(([k,v])=>'<div class="acr-tgt stn-rule"><div class="vw-slot">'+rnIcon(k)+'</div><div class="acr-k"><b>'+esc(rnLabel(k))+'</b><small>'+esc(k==='*'?'anything without a more specific rule':(k==='shulkers'?'keeps contents and colour':k))+'</small></div>'
    +'<span class="stn-name" title="'+esc(v)+'">“'+esc(v)+'”</span><button class="acr-x" onclick="rnDel(\''+esc(jsq(k))+'\')" title="remove rule">✕</button></div>').join('');
}
function rnDel(k){ stnRun('rename del '+(k==='*'?'all':k)); }
function rnRenderAdd(){
  const el=$('rnAdd'); if(!el) return; const kd=STN.ruleKind;
  el.innerHTML='<div class="acr-row" style="margin-bottom:.4rem"><span class="acr-seg">'
    +[['item','One item'],['shulkers','Shulker boxes'],['all','Every item']].map(([k,l])=>'<button class="'+(kd===k?'on':'')+'" onclick="STN.ruleKind=\''+k+'\';rnRenderAdd()">'+l+'</button>').join('')+'</span></div>'
    +'<div class="acr-row">'+(kd==='item'?'<input class="acr-in" id="rnItem" list="stnItemList" placeholder="item, e.g. diamond_sword" style="flex:1;min-width:120px">':'')
    +'<input class="acr-in" id="rnName" maxlength="50" placeholder="new name" style="flex:1;min-width:120px" onkeydown="if(event.key===\'Enter\')rnAdd()">'
    +'<button class="vw-qbtn" style="border-color:var(--acc-dim);color:var(--acc);font-weight:700" onclick="rnAdd()">＋ Add</button></div>'
    +'<div class="acr-dim" style="margin-top:.35rem">'+(kd==='all'?'Every item in the input chest gets this name, unless a more specific rule matches. Set an input chest so it doesn’t take from every chest in range.':kd==='shulkers'?'Any colour of shulker box. Contents and colour stay as they are.':'Items that already carry this name are skipped.')+' XP bottles and anvils are never renamed.</div>';
}
function rnAdd(){
  const kd=STN.ruleKind, name=(($('rnName')||{}).value||'').trim();
  let it=kd==='item'?(($('rnItem')||{}).value||'').trim().toLowerCase().replace(/^minecraft:/,'').replace(/ /g,'_'):kd;
  if(!it) return alert('Pick an item.');
  if(!name||name.length>50) return alert('Names must be 1-50 characters.');
  stnRun('rename add '+it+' '+name).then(r=>{ if(r.ok){ const n=$('rnName'); if(n) n.value=''; } });
}
function rnRenderSettings(){
  const el=$('rnSettings'); if(!el) return; const c=STN.cfg.renamer; if(!c){ el.innerHTML='<div class="acr-dim">—</div>'; return; }
  el.innerHTML=stnChest('rnIn','Input chest','not set: takes matching items from every chest in range',c.inputSet,c.inputX,c.inputY,c.inputZ,'rename input',true)
    +stnChest('rnOut','Output chest','not set: uses the first empty chest it finds',c.outputSet,c.outputX,c.outputY,c.outputZ,'rename output',true)
    +'<div class="acr-set" style="margin-top:.5rem">'
    +stnNum(c.maxItems,'rename max','Stop after (items)','0 = everything; stacks are never split',0,100000)
    +stnNum(c.scanRadius,'rename radius','Chest search radius','blocks',1,32)
    +stnSwitch(c.throwXp,'rename xp','Pay with XP bottles','from a nearby chest of bottles')
    +stnNum(c.xpBottleReserve,'rename xpreserve','XP bottles to carry','',1,2304)
    +stnNum(c.reserveSlots,'rename reserve','Inventory slots kept free','',0,30)
    +'<span>Pace<small>action · settle · fill (ticks)</small></span><span class="acr-row">'
      +['actionDelayTicks','settleTicks','fillDelayTicks'].map(k=>'<input class="acr-in n" style="width:52px" id="rnP'+k+'" type="number" min="1" value="'+c[k]+'">').join('')
      +'<button class="vw-qbtn" onclick="rnPace()">Set</button></span>'
    +'</div>';
}
function rnPace(){ const v=['actionDelayTicks','settleTicks','fillDelayTicks'].map(k=>parseInt(($('rnP'+k)||{}).value,10)); if(v.some(n=>isNaN(n)||n<1)) return alert('Enter whole numbers of 1 or more.'); stnRun('rename pace '+v.join(' ')); }

/* ---------- BundleMaker ---------- */
function bmRenderMake(){
  const el=$('bmMake'); if(!el) return; const c=STN.cfg.bundles; if(!c){ el.innerHTML='<div class="acr-dim">—</div>'; return; }
  const dye=c.dyeColor||'';
  el.innerHTML='<div class="acr-set">'
    +stnSwitch(c.craft,'bundlemaker craft','Craft bundles','1 string + 1 leather each, in the inventory grid')
    +stnSwitch(c.pack,'bundlemaker pack','Pack into holders','empty bundles go inside another bundle')
    +'<span>Bundles per holder<small>16 fills a holder</small></span><span class="acr-seg">'+[1,4,8,16].map(n=>'<button class="'+(c.perHolder===n?'on':'')+'" onclick="stnRun(\'bundlemaker perholder '+n+'\')">'+n+'</button>').join('')
      +(![1,4,8,16].includes(c.perHolder)?'<button class="on">'+c.perHolder+'</button>':'')+'</span>'
    +'<span>Dye every bundle<small>'+(dye?DYE_NAME(dye)+' · 1 dye each, before packing':'off · bundles stay plain')+'</small></span>'
      +'<span class="acr-row">'+(dye?'<button class="acr-x" onclick="stnRun(\'bundlemaker dye off\')" title="stop dyeing">✕</button>':'')+'</span>'
    +'<span class="acr-row acr-wide">'+swatches(dye,'stnRun(\'bundlemaker dye $C\')')+'</span>'
    +stnSwitch(c.allowDyed,'bundlemaker dyed','Also pack coloured bundles','otherwise only plain ones (or the dye colour)')
    +'</div>';
}
function bmRenderAuto(){
  const el=$('bmAuto'); if(!el) return; const c=STN.cfg.bundles; if(!c){ el.innerHTML='<div class="acr-dim">—</div>'; return; }
  const dim=c.automate?'':' stn-off';
  el.innerHTML='<div class="acr-set">'+stnSwitch(c.automate,'bundlemaker automate','Run from supply chests','round after round until string or leather runs out')
    +stnNum(c.stacksPerTrip,'bundlemaker trip','Stacks per round','of string and of leather',1,16)+'</div>'
    +'<div class="'+dim+'" style="margin-top:.4rem">'
    +stnChest('bmLea','Leather chest','not set · required',c.leatherSet,c.leatherX,c.leatherY,c.leatherZ,'bundlemaker leather',false)
    +stnChest('bmStr','String chest','not set · required',c.stringSet,c.stringX,c.stringY,c.stringZ,'bundlemaker string',false)
    +stnChest('bmDye','Dye chest','only needed when dyeing; spare dye goes back here',c.dyeSet,c.dyeX,c.dyeY,c.dyeZ,'bundlemaker dyechest',false)
    +stnChest('bmOut','Output chest','not set · required: full holders go here',c.outputSet,c.outputX,c.outputY,c.outputZ,'bundlemaker output',false)
    +'</div><div class="acr-set" style="margin-top:.5rem;border-top:1px dashed #ffffff14;padding-top:.5rem">'
    +'<span>Pace<small>click · settle (ticks)</small></span><span class="acr-row">'
      +'<input class="acr-in n" style="width:52px" id="bmPc" type="number" min="0" value="'+c.clickDelayTicks+'"><input class="acr-in n" style="width:52px" id="bmPs" type="number" min="1" value="'+c.settleTicks+'">'
      +'<button class="vw-qbtn" onclick="bmPace()">Set</button></span>'
    +stnSwitch(c.debug,'bundlemaker debug','Debug details in status','')
    +'</div>';
}
function bmPace(){ const a=parseInt(($('bmPc')||{}).value,10), b=parseInt(($('bmPs')||{}).value,10); if(isNaN(a)||a<0||isNaN(b)||b<1) return alert('Click 0 or more, settle 1 or more.'); stnRun('bundlemaker pace '+a+' '+b); }
