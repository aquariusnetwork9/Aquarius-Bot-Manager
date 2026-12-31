/* Mask coordinates: one switch for every ABM page (dashboard, control page, live map, 3D view, Cam Wall).
   Remembered per browser and shared by all open tabs and embedded views.
   Text is covered with the CSS Custom Highlight API, so nothing in the page is rewritten and the scripts that
   redraw it keep working. .coordv marks text that is always a coordinate, whatever it looks like. */
(function(){
  'use strict';
  if(window.ABMCoords) return;
  var KEY='abmMaskCoords', root=document.documentElement, on=false;
  try{ on=localStorage.getItem(KEY)==='1'; }catch(e){}
  root.classList.toggle('coords-hidden',on);

  var st=document.createElement('style'), BAR='rgba(125,140,156,.5)';
  st.textContent='::highlight(abm-coords){color:transparent;-webkit-text-fill-color:transparent;text-shadow:none;background-color:'+BAR+'}'+
    '.coords-hidden .coordv,.coords-hidden .coordv *{color:transparent!important;-webkit-text-fill-color:transparent!important;text-shadow:none!important}'+
    '.coords-hidden .coordv{background:'+BAR+'!important;border-radius:4px;user-select:none}'+
    '.coords-hidden [data-cmask=text]{filter:blur(6px);user-select:none}'+
    '.coords-hidden input[data-cmask=field]{transition:none!important;color:transparent!important;-webkit-text-fill-color:transparent!important;background-image:linear-gradient('+BAR+','+BAR+')!important;'+
      'background-size:calc(100% - 12px) 55%!important;background-position:center!important;background-repeat:no-repeat!important;-webkit-text-security:disc}'+
    '.coords-hidden input[data-cmask=field]::placeholder{color:transparent!important;-webkit-text-fill-color:transparent!important}'+
    '.coords-hidden input[data-cmask=field]:focus{color:inherit!important;-webkit-text-fill-color:currentColor!important;background-image:none!important}'+
    '.coords-hidden textarea[data-cmask=field]{filter:blur(6px)}'+
    '.coordMaskBtn.on{color:#3ddc97!important;border-color:#3ddc97!important}'+
    '#coordMaskBtn{position:fixed;left:50%;bottom:14px;transform:translateX(-50%);z-index:9999;font-family:inherit;font-size:.74rem;font-weight:600;color:#cdd9e2;'+
      'background:rgba(10,14,18,.85);border:1px solid rgba(255,255,255,.18);border-radius:20px;padding:.42rem .85rem;cursor:pointer;box-shadow:0 8px 24px #0008}';
  (document.head||root).appendChild(st);

  /* ---------- what looks like a coordinate ---------- */
  var N='[~\\-\u2212]{0,2}(?:\\d{1,3}(?:,\\d{3})+(?!\\d)|\\d+)(?:\\.\\d+)?[kKmM]?', LB='(?<![\\w./\\-\u2212]|\\d:)', EN='(?!\\d|[.:/]\\d)',
      SEP='(?:[ \\t]*[,;|][ \\t]*|[ \\t]+)', MONTH=/(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*$/i,
      PLACE=/(?:goto|trip|nether|overworld|end|at|to|pos|position|near|coords?|waypoint|wp|from|origin|corner|chest|heading for)\W{0,3}$/i;
  function val(s){ var v=parseFloat(s.replace(/[~,]/g,'').replace('\u2212','-')); return /k$/i.test(s)?v*1e3:/m$/i.test(s)?v*1e6:v; }
  function big(a,min){ return a.some(function(v){ return v<0||v>=min; }); }
  var RULES=[
    [new RegExp(LB+'('+N+')'+SEP+'('+N+')'+SEP+'('+N+')'+EN,'g'),function(m,before){ return !grouped(m[0])&&!MONTH.test(before)&&big([val(m[1]),val(m[2]),val(m[3])],32); }],
    [new RegExp(LB+'('+N+')[ \\t]*[,;][ \\t]*('+N+')'+EN,'g'),function(m,before){ if(grouped(m[0])) return /(?:goto|pos|coords?|waypoint|wp)\W{0,3}$/i.test(before); return !MONTH.test(before)&&(PLACE.test(before)||big([val(m[1]),val(m[2])],100)); }],
    [new RegExp(LB+'('+N+')[ \\t]+('+N+')'+EN,'g'),function(m,before){ var a=val(m[1]),b=val(m[2]);
      return PLACE.test(before)&&big([a,b],32) || (a<0||b<0)&&Math.max(Math.abs(a),Math.abs(b))>=10 || Math.min(Math.abs(a),Math.abs(b))>=1000; }],
    [new RegExp('(?<![\\w./])('+N+')/('+N+')/('+N+')'+EN,'g'),function(m){ var a=val(m[1]),c=val(m[3]); return a<0||val(m[2])<0||c<0||(a>31&&c>=100); }],
    [/(?<![A-Za-z0-9])[xX][ :=]{0,3}[~\-\u2212]?\d[\d.,]*[\s,;]{1,3}(?:[yY][ :=]{0,3}[~\-\u2212]?\d[\d.,]*[\s,;]{1,3})?[zZ][ :=]{0,3}[~\-\u2212]?\d[\d.]*/g],
    [/(?:(?<![A-Za-z0-9])[xyzXYZ]|(?<=[a-z0-9])[XYZ])\d?["']?[ \t]*[:=][ \t]*["']?[~\-\u2212]?\d[\d,]*(?:\.\d+)?/g],
    [/(?<![A-Za-z0-9])(?:[XZ] ?[~\-\u2212]?\d{2,}|[xz] ?[\-\u2212]\d+|[xz] \d{3,})(?:\.\d+)?/g],
    [/(?<![A-Za-z])(?:chunk|region)s?\W{0,3}-?\d+[ ,]+-?\d+/gi],
    [/(?<![A-Za-z0-9])r\.-?\d+\.-?\d+/g],
    [/(?<!\d)(?:-\d{2,}_-?\d{2,}|\d{2,}_-\d{2,})/g]
  ];
  function grouped(s){ return /^\d{1,3}(?:,\d{3})+$/.test(s); }
  function find(s){
    if(!s||!/\d/.test(s)) return [];
    var out=[];
    RULES.forEach(function(r){ var re=r[0], m; re.lastIndex=0;
      while((m=re.exec(s))){ if(!m[0]){ re.lastIndex++; continue; }
        if(!r[1]||r[1](m,s.slice(Math.max(0,m.index-24),m.index))) out.push([m.index,m.index+m[0].length]); else re.lastIndex=m.index+Math.max(1,m[1]?m[1].length:1); } });
    out.sort(function(a,b){ return a[0]-b[0]; });
    return out.reduce(function(a,r){ var l=a[a.length-1]; if(l&&r[0]<=l[1]) l[1]=Math.max(l[1],r[1]); else a.push(r); return a; },[]);
  }
  function hide(s){ var r=find(s), o='', p=0; r.forEach(function(x){ o+=s.slice(p,x[0])+'•••'; p=x[1]; }); return o+s.slice(p); }

  /* ---------- page text ---------- */
  var INLINE=/^(?:SPAN|B|I|EM|SMALL|A|CODE|STRONG|U|S|FONT|MARK|SUB|SUP|BDI|LABEL)$/, SKIP=/^(?:SCRIPT|STYLE|TEXTAREA|NOSCRIPT|CANVAS|IFRAME)$/;
  var HL=null, known=new Map();
  if(window.CSS&&CSS.highlights&&window.Highlight){ HL=new Highlight(); CSS.highlights.set('abm-coords',HL); }
  function drop(b){ var a=known.get(b); if(!a) return; known.delete(b); a.forEach(function(r){ if(HL) HL.delete(r); else if(r.removeAttribute) r.removeAttribute('data-cmask'); }); }
  function blockOf(n){ var p=n.nodeType===1?n:n.parentElement; while(p&&INLINE.test(p.tagName)&&p.parentElement) p=p.parentElement; return p; }
  function scanBlock(b){
    drop(b); if(!b||SKIP.test(b.tagName)||b.closest('.coordv,.hlp-a')||b.tagName==='SELECT'||b.tagName==='OPTION') return;
    var txt='', map=[];
    (function walk(e){ for(var c=e.firstChild;c;c=c.nextSibling){
      if(c.nodeType===3){ var d=c.data; if(!d) continue;
        if(map.length&&/\w$/.test(txt)&&/^[\w\-\u2212]/.test(d)) txt+=' ';     // two elements next to each other, no space in the source
        map.push([txt.length,c]); txt+=d; }
      else if(c.nodeType===1){ if(c.classList.contains('coordv')) txt+='\n'; else if(INLINE.test(c.tagName)) walk(c); else txt+='\n'; } } })(b);
    var hits=find(txt); if(!hits.length) return;
    var got=[];
    function at(p,end){ for(var i=map.length-1;i>=0;i--) if(map[i][0]<(end?p:p+1)) return [map[i][1],Math.max(0,Math.min(p-map[i][0],map[i][1].length))]; return [map[0][1],0]; }
    hits.forEach(function(h){ var a=at(h[0]), z=at(h[1],true);
      if(HL){ var r=document.createRange(); r.setStart(a[0],a[1]); r.setEnd(z[0],z[1]); HL.add(r); got.push(r); }
      else { a[0].parentElement.setAttribute('data-cmask','text'); got.push(a[0].parentElement); } });
    known.set(b,got);
  }

  /* ---------- input boxes, dropdowns, tooltips ---------- */
  var AXIS=/(?:^|[^A-Za-z])[xyzXYZ]\d?$|[a-z0-9][XYZ]\d?$/;
  var HEIGHT=/(?:min|max|ceiling|floor|cruise|ground)\w*[ _]?Y$/i;           // height limits say nothing about where the bot is
  function axis(s){ s=(s||'').trim(); return AXIS.test(s)&&!HEIGHT.test(s); }
  function isField(f){
    if(f.type==='checkbox'||f.type==='radio'||f.type==='range'||f.type==='file'||f.type==='password') return false;
    if(f.closest('.coord,.leXYZ,[data-coords]')) return true;
    if(f.tagName==='INPUT'){
      if(axis(f.id)||axis(f.name)||axis(orig(f,'placeholder'))) return true;
      var path=f.dataset.path; if(path) return axis(path.split('.').pop())||find(f.value).length>0;      // control page: the settings list
      var row=f.closest('.frow,.leRow'), l=row&&row.querySelector('.flabel,label');
      if(l){ var t=''; for(var c=l.firstChild;c;c=c.nextSibling) if(c.nodeType===3) t+=c.data; if(axis(t)||/coordinates?\s*$/i.test(t)) return true; }
    }
    return find(f.value).length>0;
  }
  function field(f){ if(on&&isField(f)) f.setAttribute('data-cmask','field'); else f.removeAttribute('data-cmask'); }
  function options(s){ [].forEach.call(s.options,function(o){ var t=o.textContent, h=on?hide(t):t;
    if(h!==t){ if(o.label!==h){ o.setAttribute('label',h); o.__cm=1; } } else if(o.__cm){ o.removeAttribute('label'); o.__cm=0; } }); }
  var ATTRS=['title','aria-label','placeholder'], saved=new WeakMap();
  function orig(e,a){ var s=saved.get(e); return s&&s[a]&&e.getAttribute(a)===s[a][1]?s[a][0]:e.getAttribute(a); }
  function attrs(e){ ATTRS.forEach(function(a){ var cur=e.getAttribute(a); if(cur==null) return;
    var o=orig(e,a), h=on?hide(o):o; if(h===cur) return;
    var s=saved.get(e)||{}; s[a]=[o,h]; saved.set(e,s); e.setAttribute(a,h); }); }

  function scan(e){
    if(e.nodeType!==1){ if(e.nodeType===3) scanBlock(blockOf(e)); return; }
    var seen=new Set(), w=document.createTreeWalker(e,NodeFilter.SHOW_TEXT), n;
    while((n=w.nextNode())){ var b=blockOf(n); if(b&&!seen.has(b)){ seen.add(b); scanBlock(b); } }
    var q='input,textarea,select,[title],[aria-label],[placeholder]', l=[].slice.call(e.querySelectorAll(q)); if(e.matches(q)) l.push(e);
    l.forEach(function(x){ if(x.tagName==='SELECT') options(x); else if(x.tagName==='INPUT'||x.tagName==='TEXTAREA') field(x); attrs(x); });
  }
  function clear(){ if(HL) HL.clear(); known.forEach(function(v,b){ drop(b); }); known.clear(); if(document.body) scanAttrs(); }
  function scanAttrs(){ [].forEach.call(document.querySelectorAll('input,textarea,select,[title],[aria-label],[placeholder]'),function(x){
    if(x.tagName==='SELECT') options(x); else if(x.tagName==='INPUT'||x.tagName==='TEXTAREA') field(x); attrs(x); }); }

  /* observer callbacks run before the browser paints, so a new coordinate is covered in the same frame it appears in */
  var mo=new MutationObserver(function(list){
    var blocks=new Set(), els=new Set();
    list.forEach(function(m){
      if(m.type==='attributes'){ var t=m.target; if(t.tagName==='INPUT'||t.tagName==='TEXTAREA') field(t); attrs(t); return; }
      var b=blockOf(m.target); if(b) blocks.add(b);
      if(m.type==='childList') [].forEach.call(m.addedNodes,function(n){ if(n.nodeType===1&&n.isConnected) els.add(n); });
      if(b&&(b.tagName==='OPTION'||b.tagName==='SELECT')){ var s=b.closest('select'); if(s) options(s); }
    });
    els.forEach(function(e){ for(var p=e.parentElement;p;p=p.parentElement) if(els.has(p)) return; scan(e); });
    blocks.forEach(function(b){ if(b.isConnected) scanBlock(b); });
    if(known.size) known.forEach(function(v,b){ if(!b.isConnected) drop(b); });
  });
  [HTMLInputElement,HTMLTextAreaElement].forEach(function(C){ var d=Object.getOwnPropertyDescriptor(C.prototype,'value'); if(!d||!d.set) return;
    Object.defineProperty(C.prototype,'value',{configurable:true,enumerable:d.enumerable,get:d.get,set:function(v){ d.set.call(this,v); if(on) field(this); }}); });
  document.addEventListener('input',function(e){ var t=e.target; if(on&&(t.tagName==='INPUT'||t.tagName==='TEXTAREA')) field(t); },true);

  /* ---------- the switch ---------- */
  function label(){ [].forEach.call(document.querySelectorAll('.coordMaskBtn'),function(b){ var s=b.hasAttribute('data-short'), t=on?'Reveal coordinates':'Mask coordinates';
    b.classList.toggle('on',on); b.setAttribute('aria-pressed',on); var h=(on?'👁':'🙈')+(s?'':' '+t); if(b.textContent!==h) b.textContent=h;
    if(!b.title) b.title='Hides every coordinate on all pages in this browser, for streaming or screenshots'; if(s) b.setAttribute('aria-label',t); }); }
  function apply(){
    root.classList.toggle('coords-hidden',on); mo.disconnect();
    if(on){ if(document.body) scan(document.body); mo.observe(root,{subtree:true,childList:true,characterData:true,attributes:true,attributeFilter:['title','aria-label','placeholder','value']}); }
    else clear();
    label();
    try{ window.dispatchEvent(new CustomEvent('abm-coords',{detail:on})); }catch(e){}
  }
  function set(v){ v=!!v; if(v===on) return; on=v; try{ localStorage.setItem(KEY,on?'1':'0'); }catch(e){} apply(); }
  window.addEventListener('storage',function(e){ if(e.key===KEY||e.key===null){ var v=false; try{ v=localStorage.getItem(KEY)==='1'; }catch(x){} if(v!==on){ on=v; apply(); } } });
  document.addEventListener('click',function(e){ var b=e.target.closest&&e.target.closest('.coordMaskBtn'); if(b){ e.preventDefault(); set(!on); } },true);      // capture: dialogs stop clicks from bubbling
  window.ABMCoords={ get hidden(){ return on; }, set:set, toggle:function(){ set(!on); }, label:label, find:find, hide:hide };
  if(on) apply();
  function ready(){
    if(window.self===window.top&&!document.querySelector('.coordMaskBtn')&&!root.hasAttribute('data-own-mask-btn')){
      var b=document.createElement('button'); b.id='coordMaskBtn'; b.type='button'; b.className='coordMaskBtn'; document.body.appendChild(b); }
    label();
  }
  if(document.readyState==='loading') document.addEventListener('DOMContentLoaded',ready); else ready();
})();
