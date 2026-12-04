/* /statarb · Live comparison panel. Every paper book measured from Live's first decision bar.
   Books that started later are REPLAYED on Live's recorded bars (dotted) and continue with their real journal (solid).
   Data: GET /api/statarb-compare?v=<version>  (full payload when the structure changed, a light block otherwise). */
(()=>{
const root=document.getElementById('cmp_b');if(!root)return;
const COL={live:'#4f8fe6',A:'#c38cf0',B:'#3fc1c9',C:'#e8a44a',D:'#9bd35a',E:'#f0815a'};
const css=`
#cmp .cm-top{display:flex;flex-wrap:wrap;gap:6px 14px;font:11px var(--mono);color:var(--mu);padding-bottom:6px}#cmp .cm-top b{color:var(--tx);font-weight:600}
#cmp .cm-note{font:11px var(--sans);color:var(--mu);margin:4px 0 6px;line-height:1.4}
#cmp .cm-lg{display:flex;flex-wrap:wrap;gap:4px 6px;margin:2px 0 4px}
#cmp .cm-chip{border:1px solid var(--ln2);border-radius:3px;padding:2px 7px;font:600 10.5px var(--mono);color:var(--tx);cursor:pointer;background:#0d1217;user-select:none}
#cmp .cm-chip.off{opacity:.38}#cmp .cm-chip i{display:inline-block;width:14px;height:0;border-top:2px solid;margin-right:5px;vertical-align:middle}
#cmp .cm-chip i.d{border-top-style:dotted}
#cmp .cm-ch{position:relative;border:1px solid var(--ln);border-radius:3px;background:#0b1015;margin:2px 0 8px;touch-action:pan-y}
#cmp .cm-ch svg{display:block;width:100%}#cmp .cm-tip{position:absolute;pointer-events:none;background:#0b1118;border:1px solid var(--ln2);padding:4px 7px;font:11px var(--mono);display:none;z-index:6;white-space:nowrap}
#cmp .rp{font:600 9.5px var(--mono);color:var(--a);border:1px solid #7a5a17;border-radius:2px;padding:0 4px;margin-left:5px;cursor:help}
#cmp .pl{font:600 9.5px var(--mono);color:var(--mu);border:1px solid var(--ln2);border-radius:2px;padding:0 4px;margin-left:5px}
#cmp td.l .sw{margin-right:6px}#cmp tr.cm-first td{background:#10201a}
#cmp details.cm-d{margin-top:4px;border-top:1px solid var(--ln)}#cmp details.cm-d summary{padding:6px 0}
#cmp .cm-rp{font:11px var(--mono);color:var(--tx);padding:4px 0 6px;line-height:1.45}#cmp .cm-rp ul{margin:2px 0 0 14px;padding:0;color:var(--mu)}
#cmp .cm-rp .h{color:var(--hi);font-weight:700}
@media (max-width:700px){#cmp .cm-hide{display:none}}`;
const st=document.createElement('style');st.textContent=css;document.head.appendChild(st);
const $=s=>root.querySelector(s);
const f=(x,d=2)=>x==null||!isFinite(x)?'—':Number(x).toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
const sg=(x,d=0)=>x==null||!isFinite(x)?'—':(x>0?'+':x<0?'−':'')+'$'+f(Math.abs(x),d);
const pc=(x,d=2)=>x==null||!isFinite(x)?'—':(x>0?'+':x<0?'−':'')+f(Math.abs(x),d)+'%';
const cls=x=>x>0?'pos':x<0?'neg':'';
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmt=(t,o)=>new Date(t*1000).toLocaleString([], o);
const S={d:null,v:null,off:{},bt:'oos',tm:null,busy:false,open:{}};
function colour(id){return COL[id]||'#9aa6b5'}
function merge(light){const d=S.d;if(!d)return;d.asof=light.asof;
  light.books.forEach(l=>{const b=d.books.find(x=>x.id===l.id);if(b){b.place=l.place;b.score=l.score;b.stats=l.stats;b.now=l.now;b.asof=l.asof}});
  d.books.sort((a,b)=>a.place-b.place)}
async function load(){if(S.busy)return;S.busy=true;
  try{const r=await fetch('/api/statarb-compare'+(S.v?'?v='+encodeURIComponent(S.v):''),{cache:'no-store'});const j=await r.json();
    if(j.error){if(!S.d)root.innerHTML='<div class="empty">'+esc(j.error)+'</div>';}
    else if(j.same&&S.d){merge(j);render()}
    else if(!j.same){S.d=j;S.v=j.v;render()}
  }catch(e){if(!S.d)root.innerHTML='<div class="empty">comparison unavailable ('+esc(e.message)+')</div>'}
  S.busy=false;clearTimeout(S.tm);S.tm=setTimeout(load,document.hidden?30000:4000)}
document.addEventListener('visibilitychange',()=>{if(!document.hidden){clearTimeout(S.tm);load()}});
window.SGCMPtick=load;
function pts(b){const p=b.eq.slice();if(b.now&&(!p.length||b.now[0]>p[p.length-1][0]))p.push(b.now);return p}
function render(){const d=S.d;if(!d||!d.books)return;
  ['cm_rp','cm_bt'].forEach(k=>{const e=document.getElementById(k);if(e)S.open[k]=e.open});
  const r=document.getElementById('cmp_r');if(r)r.textContent='from '+d.t0_ist+' · $'+f(d.capital,0)+' each';
  window.SGCMP=Object.fromEntries(d.books.map(b=>[b.id,b]));window.SGCMPT0=d.t0_ist;window.SGCMPCAP=d.capital;
  try{if(typeof cards==='function'&&typeof D!=='undefined'&&D.variants){cards();if(typeof hdr==='function')hdr(D.live||{});if(typeof equity==='function')equity()}}catch(e){}
  let h=`<div class="cm-top"><span>Common start <b>${esc(d.t0_ist)}</b> (Live's first decision bar)</span><span>capital <b>$${f(d.capital,0)}</b> per book</span><span>ranked on <b>${esc(d.rank_basis||'—')}</b></span><span>updated <b>${fmt(Date.parse(d.asof)/1000,{hour:'2-digit',minute:'2-digit',second:'2-digit'})}</b></span>${(d.pending||[]).length?`<span class="am">starting: <b>${d.pending.map(esc).join(', ')}</b></span>`:''}</div>`;
  h+=`<div class="scrollx"><table><thead><tr><th class="l">#</th><th class="l">Book</th><th>Trades</th><th>Win %</th><th>Net $</th><th>Return</th><th>Max DD</th><th>PF</th><th>Sharpe</th><th class="cm-hide">Avg trade</th><th>Open</th><th class="l cm-hide">Real start</th></tr></thead><tbody>`;
  d.books.forEach((b,i)=>{const s=b.stats||{},rp=b.replay;
    const badge=rp&&rp.from_t?`<span class="rp" title="Replayed from recorded live data: ${esc(rp.from_ist)} → ${esc(rp.to_ist)} (${rp.bars_used}/${rp.bars_expected} bars). Real journal after that.">REPLAYED</span>`:(b.kind==='live'?'<span class="pl">REAL</span>':(rp&&rp.error?`<span class="rp" title="${esc(rp.error)}">NO REPLAY</span>`:''));
    h+=`<tr class="${i===0?'cm-first':''}"><td class="l mono">${b.place}</td><td class="l"><span class="sw" style="background:${colour(b.id)}"></span><b>${esc(b.id==='live'?'Live':b.id)}</b> <span class="mu cm-hide">${esc((b.label||'').replace(/^[A-E]: /,''))}</span>${badge}</td>`+
    `<td>${s.trades??0}${s.carried?`<span class="mu" title="${s.carried} position(s) carried over the replay→real handoff are in Net but not counted as trades"> +${s.carried}c</span>`:''}</td><td>${s.win_pct==null?'—':f(s.win_pct,1)}</td><td class="${cls(s.net)}">${sg(s.net,2)}</td><td class="${cls(s.ret_pct)}">${pc(s.ret_pct,2)}</td><td class="${cls(s.max_dd)}">${s.max_dd?sg(s.max_dd,2):'—'}</td><td>${s.pf==null?(s.wins>0&&s.trades===s.wins?'∞':'—'):f(s.pf,2)}</td><td>${s.sharpe==null?`<span class="mu" title="needs ${d.min_sharpe_days} trading days; has ${s.sharpe_days||0}">—</span>`:f(s.sharpe,2)}</td><td class="cm-hide ${cls(s.avg_trade)}">${s.avg_trade==null?'—':sg(s.avg_trade,2)}</td><td>${s.open??'—'}</td><td class="l mu cm-hide">${esc(b.start_ist||'—')}</td></tr>`});
  h+=`</tbody></table></div><div class="cm-note"><b class="am">REPLAYED</b> = this book started after Live, so from Live's start to its real start it is <b>replayed</b> on the live bars Live recorded (same prices, same rules, same fees / slippage); from there its real journal is used. Replayed parts are <b>dotted</b> on the chart. Nothing is invented: if bars are missing it is listed below. <b>+Nc</b> = N positions carried over the replay→real handoff (in Net, not in trade counts). Cards, header KPIs and the equity chart use these same from-Live-start numbers (there is no own-start view). Win %, PF and average trade count closed trades only; Sharpe appears after ${d.min_sharpe_days} trading days.</div>`;
  h+=`<div class="cm-lg" id="cm_lg">${d.books.map(b=>`<span class="cm-chip ${S.off[b.id]?'off':''}" data-id="${b.id}"><i style="border-color:${colour(b.id)}"></i>${esc(b.id==='live'?'Live':b.id)}</span>`).join('')}<span class="cm-chip" style="cursor:default;opacity:.8"><i class="d" style="border-color:#9aa6b5"></i>replayed</span></div>`;
  h+=`<div class="cm-ch" id="cm_ch"><svg id="cm_svg" height="230"></svg><div class="cm-tip" id="cm_tip"></div></div>`;
  h+=replayNotes(d)+btSection(d);
  root.innerHTML=h;chart();
  root.querySelectorAll('.cm-chip[data-id]').forEach(c=>c.onclick=()=>{S.off[c.dataset.id]=!S.off[c.dataset.id];render()});
  root.querySelectorAll('[data-bt]').forEach(c=>c.onclick=()=>{S.bt=c.dataset.bt;S.open.cm_bt=true;render()});
}
function replayNotes(d){const rows=d.books.filter(b=>b.replay);if(!rows.length)return'';
  return `<details class="cm-d" id="cm_rp" ${S.open.cm_rp?'open':''}><summary>Replay details · what was replayed and how</summary>${rows.map(b=>{const r=b.replay;
   if(r.error||!r.from_t)return`<div class="cm-rp"><span class="h">${esc(b.id)}</span> not replayed: ${esc(r.error||'no recorded bars before it started')}. Shown from its real start (${esc(b.start_ist)}) only.</div>`;
   return`<div class="cm-rp"><span class="h">${esc(b.id)}</span> replayed from recorded live data, <b>${esc(r.from_ist)}</b> → <b>${esc(r.to_ist)}</b> (${r.bars_used}/${r.bars_expected} ${r.bar_minutes}-minute bars; ${r.n_trades} closed trade${r.n_trades===1?'':'s'}; ${r.n_carried} position${r.n_carried===1?'':'s'} still open at the handoff were settled at the last replayed bar with exit costs, ${sg(r.carried_pnl,2)}, because the real book started flat). Real journal from ${esc(b.start_ist)}.${r.missing&&r.missing.length?` <span class="am">Missing recorded bars (no orders on a missing bar, as the engine does): ${r.missing.map(m=>esc(fmt(Date.parse(m)/1000,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}))).join(', ')}.</span>`:' No bars missing.'}
   ${r.gates&&Object.keys(r.gates).length?`<div class="mu">entries blocked while replaying: ${Object.entries(r.gates).map(([k,v])=>esc(k)+' ×'+v).join(', ')}</div>`:''}
   <ul>${(r.approx||[]).map(a=>'<li>'+esc(a)+'</li>').join('')}</ul></div>`}).join('')}</details>`}
function btSection(d){const bt=d.backtest;if(!bt||!bt.windows)return'';
  const w=bt.windows[S.bt]||bt.windows.oos,keys=Object.keys(bt.windows);
  return `<details class="cm-d" id="cm_bt" ${S.open.cm_bt?'open':''}><summary>Backtest ranking · same costs, walk-forward out-of-sample (${esc(bt.generated||'')})</summary>
  <div style="padding:2px 0 6px"><span class="tabs">${keys.map(k=>`<button class="${k===S.bt?'on':''}" data-bt="${k}">${esc(bt.windows[k].label)}${bt.windows[k].days?' · '+bt.windows[k].days+'d':''}</button>`).join('')}</span></div>
  <div class="scrollx"><table><thead><tr><th class="l">#</th><th class="l">Book</th><th>Trades</th><th>Win %</th><th>Net $</th><th>Return</th><th>Max DD</th><th>PF</th><th>Sharpe</th><th class="cm-hide">Avg trade</th></tr></thead><tbody>
  ${w.rows.map(r=>`<tr><td class="l mono">${r.place??'—'}</td><td class="l"><span class="sw" style="background:${colour(r.id)}"></span><b>${esc(r.name)}</b></td><td>${r.trades??'—'}</td><td>${f(r.win_pct,1)}</td><td class="${cls(r.net)}">${sg(r.net,0)}</td><td class="${cls(r.ret_pct)}">${pc(r.ret_pct,1)}</td><td class="${cls(r.max_dd)}">${sg(r.max_dd,0)}</td><td>${f(r.pf,2)}</td><td>${f(r.sharpe,2)}</td><td class="cm-hide ${cls(r.avg_trade)}">${sg(r.avg_trade,2)}</td></tr>`).join('')}</tbody></table></div>
  <div class="cm-note">${esc(bt.method||'')}. ${(bt.verdict||[]).map(esc).join(' ')} <span class="mu">Backtest = history; the table above = what the books are doing live, from the same start.</span></div></details>`}
function chart(){const d=S.d,svg=document.getElementById('cm_svg'),box=document.getElementById('cm_ch');if(!svg||!d)return;
  const W=box.clientWidth||600,H=230,m={l:46,r:66,t:10,b:20};svg.setAttribute('viewBox',`0 0 ${W} ${H}`);
  const bs=d.books.filter(b=>!S.off[b.id]);const all=bs.flatMap(b=>pts(b));
  if(!all.length){svg.innerHTML='';return}
  const t0=Math.min(...all.map(p=>p[0])),t1=Math.max(...all.map(p=>p[0]),t0+60);
  let lo=Math.min(0,...all.map(p=>p[1])),hi=Math.max(0,...all.map(p=>p[1]));if(hi-lo<5){hi+=2.5;lo-=2.5}const pad=(hi-lo)*.08;hi+=pad;lo-=pad;
  const X=t=>m.l+(t-t0)/(t1-t0)*(W-m.l-m.r),Y=v=>m.t+(hi-v)/(hi-lo)*(H-m.t-m.b);
  let g='';const n=5;for(let i=0;i<=n;i++){const v=lo+(hi-lo)*i/n,y=Y(v);g+=`<line x1="${m.l}" x2="${W-m.r}" y1="${y}" y2="${y}" stroke="#161d26" stroke-dasharray="1 3"/><text x="${m.l-4}" y="${y+3}" fill="#6e7b8b" font-size="9.5" text-anchor="end" font-family="ui-monospace,Menlo,monospace">${v<0?'−':''}$${Math.abs(v)>=100?Math.abs(v).toFixed(0):Math.abs(v).toFixed(1)}</text>`}
  const tx=4;for(let i=0;i<=tx;i++){const t=t0+(t1-t0)*i/tx;g+=`<text x="${X(t)}" y="${H-5}" fill="#6e7b8b" font-size="9.5" text-anchor="${i===0?'start':i===tx?'end':'middle'}" font-family="ui-monospace,Menlo,monospace">${fmt(t,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'})}</text>`}
  /* $0 baseline + profit/loss shading under the focus book (Live when shown): teal above $0, red below */
  const y0=Y(0),fb=bs.find(b=>b.id==='live')||bs[0],fp=fb?pts(fb):[];
  let A='';if(fp.length>1){const path=`M${X(fp[0][0]).toFixed(1)},${y0.toFixed(1)} `+fp.map(x=>`L${X(x[0]).toFixed(1)},${Y(x[1]).toFixed(1)}`).join(' ')+` L${X(fp[fp.length-1][0]).toFixed(1)},${y0.toFixed(1)} Z`;
    A=`<defs><linearGradient id="cmU" x1="0" y1="${m.t}" x2="0" y2="${y0}" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="rgb(43,179,156)" stop-opacity=".34"/><stop offset="1" stop-color="rgb(43,179,156)" stop-opacity=".02"/></linearGradient>
    <linearGradient id="cmD" x1="0" y1="${y0}" x2="0" y2="${H-m.b}" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="rgb(239,83,80)" stop-opacity=".02"/><stop offset="1" stop-color="rgb(239,83,80)" stop-opacity=".34"/></linearGradient>
    <clipPath id="cmCU"><rect x="0" y="0" width="${W}" height="${y0}"/></clipPath><clipPath id="cmCD"><rect x="0" y="${y0}" width="${W}" height="${H}"/></clipPath></defs>
    <path d="${path}" fill="url(#cmU)" clip-path="url(#cmCU)"/><path d="${path}" fill="url(#cmD)" clip-path="url(#cmCD)"/>`}
  g+=A+`<line x1="${m.l}" x2="${W-m.r}" y1="${y0}" y2="${y0}" stroke="#4a5768" stroke-dasharray="4 3"/>`;
  let L='',ends=[];bs.slice().reverse().forEach(b=>{const p=pts(b),c=colour(b.id),ru=b.rp_until;if(!p.length)return;
    if(ru){const i=p.findIndex(x=>x[0]>ru);const a=p.slice(0,i<0?p.length:i),z=p.slice(i<0?p.length-1:i-1);
      L+=poly(a,c,true,b)+poly(z,c,false,b)}else L+=poly(p,c,false,b);
    const e=p[p.length-1];L+=`<circle cx="${X(e[0])}" cy="${Y(e[1])}" r="3" fill="${c}" stroke="#0b1015" stroke-width="1.5"/>`;ends.push({b,c,v:e[1],y:Y(e[1])})});
  /* end-of-line value tags, de-overlapped (13 px apart) */
  ends.sort((a,b)=>a.y-b.y);for(let i=1;i<ends.length;i++)ends[i].y=Math.max(ends[i].y,ends[i-1].y+13);
  const over=ends.length?ends[ends.length-1].y-(H-m.b-6):0;if(over>0)ends.forEach(e=>e.y=Math.max(m.t+6,e.y-over));
  ends.forEach(e=>{L+=`<rect x="${W-m.r+4}" y="${(e.y-6.5).toFixed(1)}" width="${m.r-6}" height="13" rx="2" fill="${e.c}" opacity=".9"/><text x="${W-m.r+7}" y="${(e.y+3.5).toFixed(1)}" fill="#0b1015" font-size="9.5" font-weight="700" font-family="ui-monospace,Menlo,monospace">${(e.v<0?'−':'+')+'$'+Math.abs(e.v).toFixed(Math.abs(e.v)>=100?0:1)}</text>`});
  function poly(q,c,dash,b){if(q.length<2)return'';return`<polyline fill="none" stroke="${c}" stroke-width="${b.id==='live'?2.4:1.7}" ${dash?'stroke-dasharray="2 3" opacity=".8"':''} stroke-linejoin="round" points="${q.map(x=>X(x[0]).toFixed(1)+','+Y(x[1]).toFixed(1)).join(' ')}"/>`}
  svg.innerHTML=g+L+'<line id="cm_x" y1="'+m.t+'" y2="'+(H-m.b)+'" stroke="#3a4656" stroke-dasharray="3 3" style="display:none"/>';
  const tip=document.getElementById('cm_tip'),xl=svg.querySelector('#cm_x');
  const at=(ev)=>{const rc=svg.getBoundingClientRect(),cx=(ev.touches?ev.touches[0].clientX:ev.clientX)-rc.left,t=t0+(cx/rc.width*W-m.l)/(W-m.l-m.r)*(t1-t0);
    if(t<t0||t>t1){tip.style.display='none';xl.style.display='none';return}
    const rows=bs.map(b=>{const p=pts(b);let v=null;for(const q of p){if(q[0]<=t)v=q[1];else break}return[b,v]}).filter(r=>r[1]!=null).sort((a,b)=>b[1]-a[1]);
    tip.innerHTML=`<div class="mu">${fmt(t,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'})}</div>`+rows.map(([b,v])=>`<div><span class="sw" style="background:${colour(b.id)}"></span>${esc(b.id==='live'?'Live':b.id)} <b class="${cls(v)}">${sg(v,2)}</b>${b.rp_until&&t<=b.rp_until?' <span class="mu">replayed</span>':''}</div>`).join('');
    tip.style.display='block';const x=cx;tip.style.left=Math.min(Math.max(4,x+10),rc.width-tip.offsetWidth-4)+'px';tip.style.top='8px';xl.setAttribute('x1',X(t));xl.setAttribute('x2',X(t));xl.style.display=''};
  svg.onmousemove=at;svg.ontouchmove=at;svg.ontouchstart=at;svg.onmouseleave=()=>{tip.style.display='none';xl.style.display='none'}}
addEventListener('resize',()=>{clearTimeout(S.rz);S.rz=setTimeout(chart,150)});
load();
})();
