import {tasks, statuses, milestones} from '../project-phase4/model.mjs';
import {sessions} from '../developer-phase3/fixtures.mjs';

const by = id => document.getElementById(id);
const cache = 'jarvis-design-lab-v1';
let stored;
try { stored = JSON.parse(localStorage.getItem(cache)); } catch {}
const allowed = (v, set, fallback) => set.includes(v) ? v : fallback;
const names = ['developer','project','galaxy'];
const labels = {developer:'Developer',project:'Projects',galaxy:'Galaxy',todo:'Todo',active:'In progress',review:'In review',verified:'Verified'};
const state = {
 concept:allowed(stored?.concept,['a','b','c'],'a'),
 page:allowed(stored?.startup==='resume'?stored?.page:stored?.startup,names,'developer'),
 startup:allowed(stored?.startup,['resume',...names],'resume'),
 pin:stored?.pin!==false, thread:0, task:'103', list:false, filter:'', context:false
};
const drafts = ['',''];
let hovered=false, explicit=false, hideTimer;
const small=matchMedia('(max-width: 800px)');
const iconPaths = {developer:'M3 5h18v14H3z M7 9l3 3-3 3 M13 15h4',project:'M3 4h7v7H3z M14 4h7v7h-7z M3 15h7v5H3z M14 15h7v5h-7z',galaxy:'M3 18l7-13 11 9-18 4 M3 18l7-13'};
const icon = key => '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="'+iconPaths[key]+'"/></svg>';
const escape = text => String(text).replace(/[&<>"]/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'})[x]);
function save(){try{localStorage.setItem(cache,JSON.stringify(state));}catch{}}
function sidebar(){
 const pinned=state.pin&&!small.matches;
 const visible=pinned||hovered||explicit;
 by('shell').classList.toggle('pinned',pinned);
 by('shell').classList.toggle('nav-visible',visible);
 by('nav').inert=!visible;
 by('reveal').setAttribute('aria-expanded',visible);
}
function routeRail(){
 by('routes').innerHTML=names.map(k=>'<button data-route="'+k+'" aria-pressed="'+(state.page===k)+'">'+icon(k)+labels[k]+'</button>').join('');
 by('rail-content').innerHTML=state.page==='developer'?'<h2>Sessions</h2>'+sessions.map((s,i)=>'<button data-thread="'+i+'" aria-pressed="'+(state.thread===i)+'">'+escape(s.title)+'<small>'+escape(s.branch)+'</small></button>').join(''):
 state.page==='project'?'<h2>Milestones</h2>'+Object.entries(milestones).map(([k,v])=>'<button data-filter="'+k+'" aria-pressed="'+(state.filter===k)+'">'+escape(v[0])+'</button>').join(''):'';
}
function developer(){
 const t=sessions[state.thread];
 return '<div class="developer"><section class="reading"><small>Atlas Lantern / Engineering</small><h1>'+escape(t.title)+'</h1><div class="turn user"><small>You</small><p>'+escape(t.request)+'</p></div><div class="turn"><small>Jarvis · Synthetic result</small><h2>Inspection summary</h2><p>Reviewed <code>'+escape(t.file)+'</code> against the fixture snapshot. The smallest change stays inside the selected source file.</p><details><summary>Tool activity · 3 events</summary><p>Read fixture source · Compared expected output · Prepared review plan</p></details><h2>Proposed change</h2><p>'+escape(t.plan)+'</p><pre>'+escape(t.after)+'</pre><button data-show="diff">View fixture diff</button></div></section><form id="composer"><textarea aria-label="Message" placeholder="Draft a follow-up" rows="2">'+escape(drafts[state.thread])+'</textarea><div><label class="sr" for="model">Model</label><select id="model"><option>Local model · Preview</option><option>Fixture reviewer · Preview</option></select><button type="submit">Preview message</button></div><output id="reply"></output></form></div>';
}
function project(){
 const rows=tasks.filter(t=>!state.filter||t.milestone===state.filter);
 return '<section class="project"><div class="project-head"><div><small>Engineering / Projects</small><h1>Atlas Lantern</h1><p>Prepare the local engineering workspace for its internal pilot.</p></div><div class="progress"><strong>2 / 9 verified</strong><progress value="2" max="9" aria-label="Verified fixture tasks"></progress></div></div><div class="filters"><button data-layout aria-pressed="'+state.list+'">'+(state.list?'Board view':'List view')+'</button><label>Milestone <select id="milestone"><option value="">All milestones</option>'+Object.entries(milestones).map(([k,v])=>'<option value="'+k+'" '+(state.filter===k?'selected':'')+'>'+escape(v[0])+'</option>').join('')+'</select></label></div><div class="'+(state.list?'list':'board')+'">'+statuses.map(k=>'<section class="lane '+k+'"><h2><i></i>'+labels[k]+' <small>'+rows.filter(t=>t.status===k).length+'</small></h2>'+rows.filter(t=>t.status===k).map(t=>'<button class="task" data-task="'+t.id+'" aria-pressed="'+(state.context&&state.task===t.id)+'"><small>ATL-'+t.id+'</small><strong>'+escape(t.en)+'</strong><span>'+escape(t.priority)+' · '+escape(t.owner)+'</span></button>').join('')+'</section>').join('')+'</div></section>';
}
function context(){
 const task=tasks.find(t=>t.id===state.task);
 const thread=sessions[state.thread];
 by('context').hidden=!state.context||state.page==='galaxy';
 by('context-control').setAttribute('aria-expanded',!by('context').hidden);
 by('context').innerHTML=state.page==='project'?'<small>ATL-'+task.id+'</small><h2 tabindex="-1">'+escape(task.en)+'</h2><dl><dt>Status</dt><dd>'+labels[task.status]+'</dd><dt>Milestone</dt><dd>'+escape(milestones[task.milestone][0])+'</dd><dt>Evidence</dt><dd>'+(task.evidence===task.revision?'Current fixture evidence':task.evidence?'Stale fixture evidence':'Pending verification')+'</dd></dl><button data-route="developer">Open developer workspace</button>':
 '<small>Review evidence</small><h2 tabindex="-1">Fixture diff</h2><p><code>'+escape(thread.file)+'</code></p><pre class="diff">− '+escape(thread.before)+'\n+ '+escape(thread.after)+'</pre><p>Snapshot <code>'+escape(thread.commit)+'</code></p><small>Review only · execution unavailable</small>';
 by('context').insertAdjacentHTML('afterbegin','<button class="close" data-close aria-label="Close details">×</button>');
}
function galaxy(){
 if(by('galaxy').firstElementChild)return;
 const frame=document.createElement('iframe');
 frame.src='../galaxy-phase2/';
 frame.title='Approved Galaxy preview';
 frame.addEventListener('load',()=>{
   const doc=frame.contentDocument;
   if(!doc?.querySelector('#view'))return;
   const css=doc.createElement('style');
   css.textContent='#core{width:min(100%,11rem,23dvh)} #rail header strong{display:none}';
   const collapse = () => doc.querySelector('#rail-close')?.click();
   if(doc.querySelector('#core svg'))collapse();
   else {
     const observer=new MutationObserver(()=>{
       if(doc.querySelector('#core svg')){observer.disconnect();collapse();}
     });
     observer.observe(doc.querySelector('#core'),{childList:true});
   }
   doc.head.append(css);
 });
 by('galaxy').append(frame);
}
function render(){
 document.body.dataset.concept=state.concept;
 document.body.dataset.page=state.page;
 document.querySelectorAll('[data-concept]').forEach(b=>{if(b.tagName==='BUTTON')b.setAttribute('aria-pressed',b.dataset.concept===state.concept);});
 by('breadcrumb').textContent=state.page==='galaxy'?'Knowledge Galaxy':'Atlas Lantern / '+labels[state.page];
 by('context-control').hidden=state.page==='galaxy';
 by('work').hidden=state.page==='galaxy';
 by('galaxy').hidden=state.page!=='galaxy';
 if(state.page==='galaxy')galaxy();
 else by('work').innerHTML=state.page==='developer'?developer():project();
 routeRail();context();sidebar();save();
}
let opener;
document.addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b)return;
 if(b.dataset.concept){state.concept=b.dataset.concept;document.body.dataset.concept=state.concept;document.querySelectorAll('button[data-concept]').forEach(x=>x.setAttribute('aria-pressed',x===b));save();}
 if(b.dataset.route){state.page=b.dataset.route;state.context=false;explicit=false;hovered=false;render();by('reveal').focus();}
 if(b.dataset.thread){state.thread=Number(b.dataset.thread);render();by('rail-content').querySelector('[aria-pressed=true]').focus();}
 if(b.dataset.filter){state.filter=state.filter===b.dataset.filter?'':b.dataset.filter;render();by('milestone').focus();}
 if(b.hasAttribute('data-layout')){state.list=!state.list;render();document.querySelector('[data-layout]').focus();}
 if(b.dataset.task||b.dataset.show||b.id==='context-control'){if(b.dataset.task)state.task=b.dataset.task;state.context=b.id==='context-control'?!state.context:true;opener=b;context();if(state.context)by('context').querySelector('h2').focus();}
 if(b.hasAttribute('data-close')){state.context=false;context();(opener?.isConnected?opener:by('context-control')).focus();}
});
document.addEventListener('input',e=>{if(e.target.matches('#composer textarea'))drafts[state.thread]=e.target.value;});
document.addEventListener('submit',e=>{if(e.target.id==='composer'){e.preventDefault();by('reply').textContent='Draft staged for preview. No message sent.';}});
document.addEventListener('change',e=>{if(e.target.id==='milestone'){state.filter=e.target.value;render();by('milestone').focus();}});
by('settings').onclick=()=>{by('pin').checked=state.pin;by('startup').value=state.startup;by('settings-panel').showModal();};
by('pin').onchange=()=>{state.pin=by('pin').checked;explicit=false;sidebar();save();};
by('startup').onchange=()=>{state.startup=by('startup').value;save();};
by('reveal').onclick=()=>{if(state.pin&&!small.matches){state.pin=false;explicit=false;}else{explicit=!explicit;}sidebar();save();if(explicit)by('routes').querySelector('button').focus();};
function reveal(e){if(e.pointerType==='touch')return;clearTimeout(hideTimer);hovered=true;sidebar();}
function leave(){clearTimeout(hideTimer);hideTimer=setTimeout(()=>{if(!by('nav').contains(document.activeElement)){hovered=false;sidebar();}},200);}
for(const id of ['edge','nav']){by(id).addEventListener('pointerenter',reveal);by(id).addEventListener('pointerleave',leave);}
by('nav').addEventListener('focusout',leave);
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!by('settings-panel').open){if(state.context)by('context').querySelector('[data-close]').click();else if(explicit||hovered){explicit=false;hovered=false;sidebar();by('reveal').focus();}}});
small.addEventListener('change',sidebar);
render();
