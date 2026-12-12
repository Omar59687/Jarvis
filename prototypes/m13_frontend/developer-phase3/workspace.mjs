import {resolveThreadDetailsCardLayout} from './details-layout.mjs';
import {inspectionMarkdown, renderFixtureMarkdown} from './conversation-fixture.mjs';
import {sessions,mentions,replyFor,freshSession,readState} from './fixtures.mjs';
const $=id=>document.getElementById(id);
const storageKey='jarvis-m13-developer-preview';
let state=readState(localStorage.getItem(storageKey));
let session,thread, noticeTimer;
const timers=new Map();
const save=()=>localStorage.setItem(storageKey,JSON.stringify(state));
const html=(value)=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
const label=(en,ar)=>state.arabic?ar:en;
function info(text){
 $('notice').textContent=text;clearTimeout(noticeTimer);
 noticeTimer=setTimeout(()=>{$('notice').textContent='';},3600);
}
function rail(){
 const q=$('search').value.toLowerCase().trim();
 const rows=sessions.filter(s=>(s.title+' '+s.project+' '+s.branch).toLowerCase().includes(q));
 $('sessions').innerHTML='<h2>ATLAS LANTERN</h2>'+rows.map(s=>'<button class="session" data-session="'+s.id+'" aria-current="'+(s.id===session.id)+'"><span>'+html(s.title)+'</span><small dir="ltr">'+html(s.branch)+' · '+html(state.threads[s.id]?.status||'pending')+'</small></button>').join('');
}
function timeline(){
 $('timeline').innerHTML='<article class="turn user">'+(session.id==='atlas'?'<img src="capture.svg" width="440" height="170" alt="Synthetic launch preview showing date input 2031-04-12">':'')+html(session.request)+'</article>'+
 '<article class="turn prose">'+renderFixtureMarkdown(inspectionMarkdown(session),html)+
 '<details class="event"><summary>Tool calls · 3</summary><p><code dir="ltr">'+html(session.file)+'</code> · Opened synthetic source</p><p>Compared expected fixture values</p><p>Prepared approval snapshot</p></details>'+
 '<p>'+html(session.plan)+'</p>'+(['pending','interrupted'].includes(thread.status)?'<button data-open-plan>Review exact plan</button> ':'')+
 '<small>'+html(thread.status)+'</small></article>'+
 (thread.status==='running'?'<article class="turn" role="status">Running simulated verification…</article>':'')+
 (thread.status==='verified'?'<article class="turn"><p>Demo verification completed.</p><details class="event" open><summary>Changed files (1) · +1 −1</summary><p><bdi>'+html(session.file)+'</bdi></p><button data-panel="diff">View diff</button> <button data-panel="evidence">Evidence</button></details></article>':'')+
 thread.messages.map(m=>'<article class="turn '+(m.type==='user'?'user':'')+'" dir="auto">'+(m.attachment?'<img src="capture.svg" width="440" height="170" alt="Synthetic launch preview">':'')+html(m.text)+'</article>').join('');
 $('stop').hidden=thread.status!=='running';
 $('detail-files').textContent=thread.status==='verified'?'1 file · +1 −1':'No changes';
}
function panels(){
 const p=thread.panel;
 document.querySelectorAll('.titlebar [data-panel]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.panel==='output'?thread.output:b.dataset.panel===p));
 $('context').hidden=!p;
 const file=html(session.file);
 const verified=thread.status==='verified';
 const headings={diff:'Changes by turn',evidence:'Verification evidence',review:'Global review queue',knowledge:'Workspace knowledge'};
 if(p){
 let content='';
 if(p==='diff'){
   content='<label>Turn <select id="turn"><option value="repair">Repair</option><option value="inspect">Inspection</option></select></label>';
   content+=verified&&thread.turn==='repair'?'<h2 dir="ltr">'+file+' <small>−1 +1</small></h2><pre><span class="removed">− 12  '+html(session.before)+'</span><span class="added">+ 12  '+html(session.after)+'</span></pre>':'<p>No changes recorded for this simulated turn.</p>';
 }else if(p==='evidence'){
   content='<p>Source fixture <bdi>'+file+'</bdi></p><p>Snapshot <code dir="ltr">'+html(session.commit)+'</code></p>'+
   (verified?'<p>Simulated verifier record · Exit <code>0</code> · Date/query fixture assertions passed in the scripted scenario.</p>':'<p>Verification evidence has yet to be generated in this demo.</p>');
 }else if(p==='review'){
   content=sessions.map(s=>'<p>'+html(s.title)+' · '+html(state.threads[s.id]?.status||'pending')+' <button data-review="'+s.id+'">Review</button></p>').join('');
 }else{
   content='<p>Active workspace · Atlas Lantern</p><button data-panel="evidence">Open source evidence</button>';
 }
 $('context').innerHTML='<header><h2 id="context-title" tabindex="-1">'+headings[p]+'</h2><div class="panel-actions"><button id="panel-width" aria-pressed="'+document.body.classList.contains('wide-context')+'">'+label('Expand','توسيع')+'</button><button data-close>'+label('Close','إغلاق')+'</button></div></header>'+content;
 $('panel-width').onclick=e=>e.currentTarget.setAttribute('aria-pressed',document.body.classList.toggle('wide-context'));
 if(p==='diff')$('turn').value=thread.turn;
 }
 $('output').hidden=!thread.output;
 if(thread.output)$('output').innerHTML='<header><h2>Execution output · read-only demo</h2><button data-panel="output">Close</button></header><pre>'+ (verified?'$ verify fixture\nfixture assertions passed\nexit: 0':thread.status==='running'?'$ verify fixture\nRunning…':'No output captured.')+'</pre>';
}
function render(){
 $('title').textContent=session.title;
 $('detail-branch').textContent=session.branch;
 $('attachment').setAttribute('aria-pressed',Boolean(thread.attachment));
 $('git').textContent=session.project+' / '+session.branch+' · synthetic worktree';
 $('model').selectedIndex=thread.model;$('mode').selectedIndex=thread.mode;$('draft').value=thread.draft;
 $('suggestions').hidden=true;
 rail();timeline();panels();
}
function activate(id){
 if(thread)thread.scroll=$('scroll').scrollTop;
 state.active=id;session=sessions.find(s=>s.id===id);
 thread=state.threads[id]??=freshSession();
 if(thread.status==='running'&&!timers.has(id))thread.status='interrupted';
 render();$('scroll').scrollTop=thread.scroll??$('scroll').scrollHeight;save();
}
function openPlan(){
 const pending=thread.status==='pending'||thread.status==='interrupted';
 $('preview').innerHTML='<p><strong>Plan</strong> · '+html(thread.status)+'</p><p>'+html(session.plan)+'</p><p>Scope <code dir="ltr">'+html(session.file)+'</code></p><p>Base <code dir="ltr">'+html(session.commit)+'</code></p><p>This decision updates browser-local demo state.</p>';
 $('approve').hidden=!pending;$('decline').hidden=!pending;$('approval').showModal();
}
function complete(id){
 timers.delete(id);
 const t=state.threads[id];if(t.status!=='running')return;
 t.status='verified';save();
 rail();
 if(state.active===id){timeline();panels();info('Simulated verification complete.');}
}
function decide(approved){
 if(!['pending','interrupted'].includes(thread.status))return;
 $('approval').close();
 thread.status=approved?'running':'declined';save();timeline();panels();rail();
 if(approved){const id=session.id;timers.set(id,setTimeout(()=>complete(id),2400));}
}
$('approve').onclick=()=>decide(true);$('decline').onclick=()=>decide(false);
$('stop').onclick=()=>{
 clearTimeout(timers.get(session.id));timers.delete(session.id);thread.status='interrupted';save();timeline();panels();rail();
};
let panelOpener;
document.addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b)return;
 if(b.dataset.session||b.dataset.review){
   activate(b.dataset.session||b.dataset.review);
   if(railMedia.matches)setRail(false);
   if(b.dataset.review)openPlan();else $('draft').focus({preventScroll:true});
 }
 if(b.hasAttribute('data-open-plan'))openPlan();
 if(b.dataset.panel){
   const p=b.dataset.panel;
   if(p==='output'){thread.output=!thread.output;save();panels();(thread.output?$('output').querySelector('button'):document.querySelector('.titlebar [data-panel=output]')).focus();return;}
   const card=$('thread-details');if(card.matches(':popover-open'))card.hidePopover();
   panelOpener=card.contains(b)?$('details-toggle'):b;thread.panel=p;save();panels();$('context-title').focus();
 }
 if(b.hasAttribute('data-close')){
   thread.panel=null;save();panels();
   (panelOpener?.isConnected?panelOpener:$('draft')).focus();
 }
});
$('context').addEventListener('keydown',e=>{
 if(e.key==='Escape')$('context').querySelector('[data-close]')?.click();
});
$('context').onchange=e=>{if(e.target.id==='turn'){thread.turn=e.target.value;save();panels();$('turn').focus();}};
$('search').oninput=rail;
const railMedia=matchMedia('(max-width: 47.5rem)');
function setRail(open, restoreFocus=false){
 document.body.classList.toggle('rail-closed',!open);
 $('toggle-rail').setAttribute('aria-expanded',open);
 if(restoreFocus)$(open?'search':'toggle-rail').focus();
}
$('toggle-rail').onclick=()=>setRail(document.body.classList.contains('rail-closed'),true);
$('close-rail').onclick=()=>setRail(false,true);
$('rail').addEventListener('keydown',e=>{
 if(e.key==='Escape'&&railMedia.matches)setRail(false,true);
});
railMedia.addEventListener('change',e=>setRail(!e.matches,$('rail').contains(document.activeElement)));
setRail(!railMedia.matches);
function language(){
 document.documentElement.dir=state.arabic?'rtl':'ltr';document.documentElement.lang=state.arabic?'ar':'en';
 document.querySelectorAll('[data-en]').forEach(e=>{e.textContent=label(e.dataset.en,e.dataset.en==='Synthetic preview'?'معاينة اصطناعية':'مساحة التطوير');});
 $('draft').placeholder=label('Ask Jarvis… @ files, $ skills, / commands','اسأل جارفيس… @ ملفات، $ مهارات، / أوامر');
 $('mode').options[0].text=label('General conversation','محادثة عامة');
 $('mode').options[1].text=label('Workspace knowledge','معرفة مساحة العمل');
}
$('language').onclick=()=>{state.arabic=!state.arabic;save();language();};
$('model').onchange=()=>{thread.model=$('model').selectedIndex;thread.messages.push({type:'event',text:'Model for future demo turns: '+$('model').selectedOptions[0].text});save();timeline();};
$('mode').onchange=()=>{thread.mode=$('mode').selectedIndex;save();};
let tokenStart;
function suggest(){
 const prefix=$('draft').value.slice(0,$('draft').selectionStart);
 const match=prefix.match(/(?:^|\s)([@$/])([^\s]*)$/);
 const box=$('suggestions');box.replaceChildren();
 if(match){
   tokenStart=prefix.length-match[1].length-match[2].length;
   for(const item of mentions(session)[match[1]].filter(i=>i.toLowerCase().startsWith(match[2].toLowerCase()))){
     const b=document.createElement('button');b.type='button';b.textContent=match[1]+item;
     b.onclick=()=>{
       $('draft').setRangeText(b.textContent+' ',tokenStart,prefix.length,'end');
       thread.draft=$('draft').value;save();box.hidden=true;$('draft').focus();
     };box.append(b);
   }
 }
 box.hidden=!box.childElementCount;
}
$('draft').oninput=()=>{thread.draft=$('draft').value;save();suggest();};
$('draft').onkeydown=e=>{
 if(e.key==='ArrowDown'&&!$('suggestions').hidden){e.preventDefault();$('suggestions').firstElementChild.focus();}
 if(e.key==='Escape')$('suggestions').hidden=true;
};
$('suggestions').onkeydown=e=>{
 if(e.key==='Escape'){$('suggestions').hidden=true;$('draft').focus();}
 if(['ArrowDown','ArrowUp'].includes(e.key)){
   e.preventDefault();(e.key==='ArrowDown'?e.target.nextElementSibling:e.target.previousElementSibling)?.focus();
 }
};
$('composer').onsubmit=e=>{
 e.preventDefault();const message=$('draft').value.trim();if(!message)return;
 thread.messages.push({type:'user',text:message,attachment:Boolean(thread.attachment)});
 thread.attachment=false;$('attachment').setAttribute('aria-pressed','false');
 const command=message.split(/\s+/)[0];
 if(command==='/plan')openPlan();
 else if(command==='/evidence'){thread.panel='evidence';panels();$('context-title').focus();}
 else thread.messages.push({type:'assistant',text:command==='/help'?'Demo commands: /plan and /evidence. Use @ for files and $ for skill references.':replyFor(thread.mode,session)});
 thread.messages=thread.messages.slice(-60);thread.draft='';$('draft').value='';$('suggestions').hidden=true;
 save();timeline();$('scroll').scrollTop=$('scroll').scrollHeight;
};
$('scroll').onscroll=()=>{
 thread.scroll=$('scroll').scrollTop;save();
 $('latest').hidden=$('scroll').scrollHeight-$('scroll').clientHeight-thread.scroll<75;
};
$('latest').onclick=()=>{$('scroll').scrollTop=$('scroll').scrollHeight;};
document.addEventListener('keydown',e=>{
 if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'&&!$('approval').open){e.preventDefault();setRail(true,true);}
});
const iconPaths={
 terminal:'M3 4h18v16H3z M7 8l4 4-4 4 M13 16h4',
 details:'M4 4h16v16H4z M4 9h16 M14 9v11',
 attachment:'M9 15l6-6a3 3 0 014 4l-8 8a5 5 0 01-7-7l8-8',
 send:'M12 19V5 M6 11l6-6 6 6'
};
document.querySelectorAll('[data-icon]').forEach(button=>{
 button.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="'+iconPaths[button.dataset.icon]+'"/></svg>';
});
$('attachment').onclick=()=>{
 thread.attachment=!thread.attachment;save();
 $('attachment').setAttribute('aria-pressed',thread.attachment);
 info(thread.attachment?'Synthetic image attached.':'Synthetic image removed.');
};
const sizeKey=storageKey+'-size';
const updateSize=()=>{
 const size=$('font-size').value;
 document.documentElement.style.fontSize=size+'%';
 localStorage.setItem(sizeKey,size);
};
$('font-size').value=['100','112.5','125'].includes(localStorage.getItem(sizeKey))?localStorage.getItem(sizeKey):'100';
$('font-size').onchange=updateSize;
updateSize();
const conversation=document.querySelector('.conversation');
new ResizeObserver(([{contentRect:{width,height}}])=>{
 const cardWidth=17.5*parseFloat(getComputedStyle(document.documentElement).fontSize);
 const fit=resolveThreadDetailsCardLayout({container:{width,height},width:cardWidth,lane:{padding:24,minChatWidth:440},frame:null});
 $('thread-details').classList.toggle('floating-card',Boolean(fit));
 if(fit)$('thread-details').style.setProperty('--card-max',fit.height+'px');
}).observe(conversation);
activate(state.active);language();
