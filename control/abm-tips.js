/* ---------- Tooltips: every title="…" shows in the page's own style instead of the browser's ----------
   Quicker and readable, and on a phone you press and hold. While the pointer is on an element its title is emptied, so the
   browser doesn't show a second one; it goes back when the pointer leaves. Loaded by every ABM page. */
(function(){
  'use strict';
  if(window.ABMTips) return;
  const st=document.createElement('style'); st.textContent=`
#abmTip{position:fixed;left:0;top:0;z-index:2147483000;max-width:min(290px,calc(100vw - 16px));box-sizing:border-box;padding:.5rem .7rem;border-radius:9px;pointer-events:none;visibility:hidden;
  background:var(--panel,#11171e);color:var(--txt,#cdd9e2);border:1px solid var(--acc-dim,var(--line,#2a3744));box-shadow:0 10px 28px #000a;
  font:500 13px/1.45 var(--sans,system-ui,sans-serif);letter-spacing:0;text-transform:none;text-align:left;white-space:pre-line;overflow-wrap:anywhere}
#abmTip.on{visibility:visible}
@media(hover:none){button[title],label[title],.star,.crsw,.mig,.cstate{-webkit-touch-callout:none;-webkit-user-select:none;user-select:none}}
`; (document.head||document.documentElement).appendChild(st);

  const WAIT=350, HOLD=450;
  let tip=null, el=null, text='', timer=0, warm=0, px=0, py=0, mo=null, held=false, hold=0, sx=0, sy=0, byTouch=false, lx=-1, ly=-1;
  const find=t=>{ const e=t&&t.nodeType===1?t.closest('[title]'):null; return e&&e.tagName!=='IFRAME'?e:null; };
  const shown=()=>!!tip&&tip.classList.contains('on');

  function take(e){                         // keeps the title in `text`, also when the page changes it while the pointer is on it
    text=e.getAttribute('title')||''; e.setAttribute('title','');
    mo=new MutationObserver(()=>{ if(e!==el) return; const t=e.getAttribute('title'); if(t===null){ leave(); return; } if(t){ text=t; e.setAttribute('title',''); if(shown()) draw(); } });
    mo.observe(e,{attributes:true,attributeFilter:['title']});
  }
  function leave(){
    clearTimeout(timer); if(mo){ mo.disconnect(); mo=null; }
    if(el&&!byTouch&&el.getAttribute('title')==='') el.setAttribute('title',text);
    el=null; hide();
  }
  function hide(){ clearTimeout(timer); if(shown()){ tip.classList.remove('on'); warm=Date.now(); } }
  function draw(){
    if(!el||!text.trim()) return;
    if(!tip){ tip=document.createElement('div'); tip.id='abmTip'; tip.setAttribute('role','tooltip'); }
    const host=document.fullscreenElement||document.body; if(tip.parentNode!==host) host.appendChild(tip);
    if(tip.textContent!==text) tip.textContent=text;
    const r=el.getBoundingClientRect(), w=tip.offsetWidth, h=tip.offsetHeight, v=window.visualViewport;
    const L=v?v.offsetLeft:0, T=v?v.offsetTop:0, R=L+(v?Math.min(v.width,document.documentElement.clientWidth):document.documentElement.clientWidth), B=T+(v?v.height:window.innerHeight);   // what a phone shows of a wider page
    const mid=r.width>160&&px?px:r.left+r.width/2;                      // on something wide it stays near the pointer
    const below=r.bottom+8, above=r.top-h-8;
    const y=byTouch?(above>=T+8?above:below):(below+h<=B-8?below:above);    // above a finger, below a pointer
    tip.style.left=Math.round(Math.max(L+8,Math.min(mid-w/2,R-w-8)))+'px'; tip.style.top=Math.round(Math.max(T+8,Math.min(y,B-h-8)))+'px';
    tip.classList.add('on');
  }

  /* ---- mouse and pen ---- */
  document.addEventListener('pointerover',e=>{
    if(e.pointerType==='touch') return;
    const still=e.clientX===lx&&e.clientY===ly; lx=px=e.clientX; ly=py=e.clientY;
    if(still&&byTouch&&el) return;                                      // the page moved under a resting mouse: a hint opened by keyboard stays
    const n=find(e.target); if(n===el) return;
    leave(); byTouch=false; if(!n||!n.getAttribute('title')) return;
    el=n; take(n); timer=setTimeout(draw,Date.now()-warm<400?60:WAIT);
  },true);
  document.addEventListener('pointermove',e=>{ if(e.pointerType==='touch') return; lx=e.clientX; ly=e.clientY; if(!shown()){ px=lx; py=ly; } },{capture:true,passive:true});
  document.documentElement.addEventListener('pointerleave',e=>{ if(e.pointerType!=='touch') leave(); });
  setInterval(()=>{ if(el&&!el.isConnected) leave(); },300);

  /* ---- keyboard ---- */
  document.addEventListener('focusin',e=>{
    if(!e.target.matches||!e.target.matches(':focus-visible')||/^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
    const n=find(e.target); if(!n||n!==e.target||n===el||!n.getAttribute('title')) return;
    leave(); byTouch=true; el=n; text=n.getAttribute('title'); px=0; timer=setTimeout(()=>{ byTouch=false; draw(); byTouch=true; },WAIT);
  });
  document.addEventListener('focusout',()=>{ if(el&&byTouch) leave(); });
  document.addEventListener('keydown',()=>hide(),true);

  /* ---- finger: press and hold ---- */
  const stop=()=>clearTimeout(hold);
  document.addEventListener('pointerdown',e=>{
    if(e.pointerType!=='touch'){ hide(); return; }
    stop(); held=false; if(el) leave();
    const n=find(e.target); if(!n||!n.getAttribute('title')||/^(INPUT|TEXTAREA|SELECT|CANVAS)$/.test(e.target.tagName)) return;
    sx=e.clientX; sy=e.clientY;
    hold=setTimeout(()=>{ if(!n.isConnected) return; byTouch=true; held=true; el=n; text=n.getAttribute('title')||''; px=sx; py=sy; draw(); clearTimeout(timer); timer=setTimeout(leave,6000); },HOLD);
  },true);
  document.addEventListener('pointermove',e=>{ if(e.pointerType==='touch'&&Math.hypot(e.clientX-sx,e.clientY-sy)>10) stop(); },{capture:true,passive:true});
  ['pointerup','pointercancel'].forEach(v=>document.addEventListener(v,e=>{ if(e.pointerType!=='touch') return; stop(); if(held) setTimeout(()=>{ held=false; },400); },true));
  document.addEventListener('click',e=>{ if(held){ held=false; e.preventDefault(); e.stopPropagation(); } },true);      // holding reads the hint, it doesn't press the button
  document.addEventListener('contextmenu',e=>{ if(held) e.preventDefault(); },true);

  window.addEventListener('scroll',e=>{ if(!el||e.target===document||(e.target.contains&&e.target.contains(el))){ stop(); hide(); } },{capture:true,passive:true});   // not when the console beside it scrolls
  window.addEventListener('wheel',hide,{capture:true,passive:true});
  window.addEventListener('blur',leave); window.addEventListener('resize',hide);
  window.ABMTips={hide:leave};
})();
