import {tasks, milestones, statuses, statusOf, blocked, hasEvidence, verifiedCount, filterTasks, move, invalidate, fresh} from './model.mjs';

const $ = id => document.getElementById(id);
const key = 'jarvis-project-phase4-v1';
const state = fresh();
try { Object.assign(state, JSON.parse(localStorage.getItem(key))); } catch {}
const narrow = matchMedia('(max-width:650px)');
const query = new URLSearchParams(location.search);
if (query.get('task') && tasks.some(t=>t.id===query.get('task'))) {
 state.view='board'; state.selected=query.get('task');
} else if (state.startup!=='resume') {
 state.view=state.startup; state.selected='';
}
let linked = '';
let timer;
const tr = (en,ar) => state.ar ? ar : en;
const escape = s => String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
const labels = {todo:['Todo','للعمل'],active:['In progress','قيد العمل'],review:['In review','قيد المراجعة'],verified:['Verified','تم التحقق'],high:['High','عالية'],normal:['Normal','عادية'],low:['Low','منخفضة']};
const name = key => (labels[key]||milestones[key])?.[+state.ar] ?? '';
const taskTitle = t => tr(t.en,t.ar);
const icon = path => '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="'+path+'"/></svg>';
const icons = {grid:icon('M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z'), graph:icon('M5 6l14 6-14 6V6z M3 6a2 2 0 104 0 2 2 0 10-4 0 M17 12a2 2 0 104 0 2 2 0 10-4 0'), filter:icon('M3 5h18 M6 11h12 M10 17h4'), list:icon('M4 5h16 M4 12h16 M4 19h16'), terminal:icon('M3 5h18v14H3z M7 9l3 3-3 3 M13 15h4'), check:icon('M5 12l4 4 10-10')};
const save = () => {try {localStorage.setItem(key, JSON.stringify(state));} catch {}};
function tell(text) {
 $('notice').textContent=text; clearTimeout(timer);
 timer=setTimeout(()=>$('notice').textContent='',3500);
}
const options = (items, selected, blank) => (blank ? '<option value="">'+blank+'</option>' : '') +
 items.map(x=>'<option value="'+x+'" '+(x===selected?'selected':'')+'>'+name(x)+'</option>').join('');
const action = (id, text, glyph='', active=false) => '<button data-action="'+id+'"'+(active?' aria-current="page"':'')+'>'+glyph+text+'</button>';
const mark = '<i class="mark" aria-hidden="true"></i>';
const allVerified = () => verifiedCount(tasks,state);
const activeLayout = () => narrow.matches && !state.compactBoard ? 'list' : state.layout;

function overview() {
 const count=allVerified();
 return `<article class="overview"><div><span class="project-icon">${icons.grid}</span>
 <h1>Atlas Lantern</h1><p class="summary">${tr('Prepare the local engineering workspace for its internal pilot.','تهيئة مساحة العمل الهندسية المحلية للتجربة الداخلية.')}</p>
 <section class="section stack"><h3>${tr('Project brief','ملخص المشروع')}</h3><p>${tr('Validate the project workflow from task selection through evidence review. The pilot covers keyboard navigation, workspace isolation and a repeatable release checklist.','التحقق من سير العمل من اختيار المهمة إلى مراجعة الأدلة. تشمل التجربة التنقل بلوحة المفاتيح وعزل مساحة العمل وقائمة تحقق للإصدار.')}</p></section>
 <section class="section stack"><h3>${tr('Latest update','آخر تحديث')}</h3><p>${tr('Isolation and repository checks passed in the fixture. The pilot checklist is waiting on keyboard review.','نجحت اختبارات العزل والمستودع في البيانات التجريبية. تنتظر قائمة التحقق مراجعة لوحة المفاتيح.')}</p>
 ${action('report',tr('Open verification report','فتح تقرير التحقق'),icons.check)}
 ${state.report?'<p class="muted">'+tr('Fixture report: current evidence is tied to task revision 2 where shown.','تقرير تجريبي: الأدلة الحالية مرتبطة بالمراجعة الثانية حيثما يظهر ذلك.')+'</p>':''}</section>
 <section class="section stack"><h3>${tr('Resources','الموارد')}</h3>${action('developer',tr('Developer workspace','مساحة التطوير'),icons.terminal)}</section></div>
 <aside><section class="stack"><h3>${tr('Properties','الخصائص')}</h3><dl><dt>${tr('Status','الحالة')}</dt><dd>${name('active')}</dd><dt>${tr('Lead','المسؤول')}</dt><dd>NK</dd><dt>${tr('Plan','الخطة')}</dt><dd>${state.approved?tr('Demo approved','موافق عليها تجريبياً'):tr('Awaiting review','بانتظار المراجعة')}</dd></dl></section>
 <section class="section stack"><h3>${tr('Milestones','المراحل')}</h3>${Object.keys(milestones).map(m=>{const rows=tasks.filter(t=>t.milestone===m);return '<button class="flat" data-milestone="'+m+'"><span>◇　'+name(m)+'</span><small>'+verifiedCount(rows,state)+' / '+rows.length+'</small></button>';}).join('')}</section>
 <section class="section stack"><h3>${tr('Verification progress','تقدم التحقق')}</h3><progress aria-label="${tr('Verified tasks','المهام المتحقق منها')}" value="${count}" max="${tasks.length}"></progress><p>${tr(count+' of '+tasks.length+' tasks verified',count+' من '+tasks.length+' مهام تم التحقق منها')}</p><small>${tr('Blocked','محظورة')}: ${tasks.filter(t=>blocked(t,state)).length}</small></section></aside></article>`;
}
function board() {
 const rows=filterTasks(state);
 if (!rows.length) return '<p class="empty">'+tr('No matching tasks. Clear filters to see the project.','لا توجد مهام مطابقة. امسح عوامل التصفية لعرض المشروع.')+'</p>';
 return '<div class="'+activeLayout()+'">'+statuses.map(status=>{
  const matching=rows.filter(t=>statusOf(t,state)===status);
  return '<section class="column '+status+'" data-drop="'+status+'"><h3>'+mark+name(status)+' <small>'+matching.length+'</small></h3>'+matching.map(t=>
   '<button class="card" draggable="true" data-task="'+t.id+'" aria-pressed="'+(state.selected===t.id)+'"><small dir="ltr">ATL-'+t.id+'</small><span class="title">'+taskTitle(t)+'</span><span class="meta">'+name(t.priority)+' · '+name(t.milestone)+(blocked(t,state)?' · '+tr('Blocked','محظورة'):'')+'</span><span class="owner" aria-label="'+tr('Demo assignee','المكلّف التجريبي')+'">'+t.owner+'</span></button>'
  ).join('')+'</section>';
 }).join('')+'</div>';
}
function controls() {
 $('filters').hidden=linked!==''||state.view!=='board';
 if ($('filters').hidden) return;
 const wasOpen=$('filter-menu')?.open;
 $('filters').innerHTML=`<input id="search" type="search" aria-label="${tr('Search tasks','بحث في المهام')}" placeholder="${tr('Search tasks…','بحث في المهام…')}" value="${escape(state.search)}">
 <details id="filter-menu" ${wasOpen?'open':''}><summary>${tr('Filter','تصفية')}</summary><div class="menu">
 <label>${tr('Milestone','المرحلة')}<select id="milestone">${options(Object.keys(milestones),state.milestone,tr('Any milestone','كل المراحل'))}</select></label>
 <label>${tr('Priority','الأولوية')}<select id="priority">${options(['high','normal','low'],state.priority,tr('Any priority','كل الأولويات'))}</select></label>
 <label>${tr('Status','الحالة')}<select id="status">${options(statuses,state.status,tr('Any status','كل الحالات'))}</select></label>
 <label class="check"><input id="blocked" type="checkbox" ${state.blocked?'checked':''}>${tr('Blocked only','المحظورة فقط')}</label></div></details>
 <span class="chips">${['milestone','priority','status','blocked'].filter(k=>state[k]).map(k=>'<button class="chip" data-clear="'+k+'">'+(k==='blocked'?tr('Blocked','محظورة'):name(state[k]))+' ×</button>').join('')}</span>
 ${state.search||state.milestone||state.priority||state.status||state.blocked?action('reset',tr('Reset','إعادة ضبط')):''}
 <span class="end"></span><span class="muted" id="result-count" aria-live="polite"></span>
 <button data-action="layout-board" aria-pressed="${activeLayout()==='board'}">${icons.grid}${tr('Board','لوحة')}</button>
 <button data-action="layout-list" aria-pressed="${activeLayout()==='list'}">${icons.list}${tr('List','قائمة')}</button>`;
}
function renderInspector(focus=false) {
 const t=tasks.find(x=>x.id===state.selected);
 const panel=$('inspector');
 panel.hidden=!t||Boolean(linked);
 const modal=t&&!linked&&matchMedia('(max-width:900px)').matches;
 for(const id of ['rail','bar','filters','content'])$(id).inert=Boolean(modal);
 if(panel.hidden)return;
 panel.setAttribute('role',modal?'dialog':'complementary');
 panel.setAttribute('aria-labelledby','task-title');
 if(modal)panel.setAttribute('aria-modal','true');else panel.removeAttribute('aria-modal');
 panel.innerHTML=`<header><small dir="ltr">ATL-${t.id}</small>${action('close',tr('Close','إغلاق'))}</header>
 <h2 id="task-title" tabindex="-1">${taskTitle(t)}</h2><p class="muted">${tr('Synthetic task in the Atlas Lantern project.','مهمة تجريبية في مشروع Atlas Lantern.')}</p>
 <section class="section"><dl><dt>${tr('Status','الحالة')}</dt><dd><select id="move" aria-label="${tr('Move task','نقل المهمة')}">${options(statuses,statusOf(t,state))}</select></dd><dt>${tr('Priority','الأولوية')}</dt><dd>${name(t.priority)}</dd><dt>${tr('Milestone','المرحلة')}</dt><dd>${name(t.milestone)}</dd><dt>${tr('Assignee','المكلّف')}</dt><dd>${t.owner}</dd></dl></section>
 ${t.dependency?'<section class="section stack"><h3>'+tr('Dependencies','التبعيات')+'</h3><p>'+tr('Checklist publication requires keyboard review.','يتطلب نشر قائمة التحقق مراجعة لوحة المفاتيح.')+'</p><button data-task="'+t.dependency+'">ATL-'+t.dependency+'</button></section>':''}
 <section class="section stack"><h3>${tr('Acceptance criterion','معيار القبول')}</h3><p>${tr('Record a passing check for the current task revision and snapshot.','تسجيل تحقق ناجح للمراجعة واللقطة الحاليتين.')}</p></section>
 <section class="section stack"><h3>${tr('Verification evidence','أدلة التحقق')}</h3><p>${hasEvidence(t,state)?tr('Passing fixture evidence · revision 2','دليل تجريبي ناجح · المراجعة ٢'):t.evidence?tr('Stale fixture evidence · review required','دليل تجريبي قديم · يلزم المراجعة'):tr('No passing evidence recorded','لا يوجد دليل تحقق ناجح')}</p>
 <small dir="ltr">demo-atlas-001 · r${t.revision}</small>
 ${hasEvidence(t,state)?action('invalidate',tr('Simulate stale evidence','محاكاة دليل قديم')):''}
 ${t.id==='103'?action('developer',tr('Open linked developer session','فتح جلسة التطوير المرتبطة'),icons.terminal):''}</section>`;
 if(focus)$('task-title').focus();
}
function render(focus=false) {
 document.documentElement.lang=state.ar?'ar':'en';document.documentElement.dir=state.ar?'rtl':'ltr';
 document.body.classList.toggle('linked',Boolean(linked));
 $('rail').innerHTML=`<strong>Jarvis</strong><small>${tr('Workspace','مساحة العمل')}</small>${action('galaxy',tr('Galaxy','المجرة'),icons.graph,linked==='galaxy')}${action('project',tr('Project Center','مركز المشاريع'),icons.grid,!linked)}${action('developer',tr('Developer Workspace','مساحة التطوير'),icons.terminal,linked==='developer')}<small>${tr('Projects','المشاريع')}</small><button class="desktop" data-action="overview">Atlas Lantern</button><footer><label for="startup">${tr('Project startup','بدء المشروع')}</label><select id="startup" aria-label="${tr('Project startup','بدء المشروع')}"><option value="resume">${tr('Resume last view','استئناف العرض الأخير')}</option><option value="overview">${tr('Overview','نظرة عامة')}</option><option value="board">${tr('Board','لوحة')}</option></select>${action('language','العربية / English')}</footer>`;
 $('startup').value=state.startup;
 $('bar').innerHTML=`<strong>Atlas Lantern</strong>${action('overview',tr('Overview','نظرة عامة'),'',!linked&&state.view==='overview')}${action('board',tr('Board','لوحة'),'',!linked&&state.view==='board')}<span class="end muted">${tr('Synthetic preview','معاينة تجريبية')}</span>${action('approval',tr('Approval queue','قائمة الموافقات'),icons.check)}`;
 controls();
 if(!linked) renderContent();
 renderInspector(focus);
 save();
}
function renderContent() {
 $('content').innerHTML=state.view==='overview'?overview():board();
 if($('result-count'))$('result-count').textContent=filterTasks(state).length+' '+tr('tasks','مهام');
 $('content').scrollTop=state.scroll[state.view]?.top||0;
 $('content').scrollLeft=state.scroll[state.view]?.left||0;
}
function openLinked(kind) {
 linked=kind;
 const target=$('linked');
 target.hidden=false;
 let frame=target.querySelector('iframe[data-kind="'+kind+'"]');
 if(!frame){
  frame=document.createElement('iframe');frame.dataset.kind=kind;
  frame.src=kind==='galaxy'?'../galaxy-phase2/':'../developer-phase3/';
  target.append(frame);
 }
 target.querySelectorAll('iframe').forEach(f=>{f.hidden=f!==frame;});
 frame.title=kind==='galaxy'?'Galaxy preview':'Developer workspace preview';
 target.querySelector('header')?.remove();
 const header=document.createElement('header');
 header.innerHTML=action('project',tr('Return to Project Center','العودة إلى مركز المشاريع'))+
   (kind==='galaxy'?action('overview',tr('Open Atlas Lantern · demo','فتح Atlas Lantern · تجريبي')):'');
 target.prepend(header);
 render();
 header.querySelector('button').focus();
}
function returnProject() {
 if(!linked)return;
 linked='';$('linked').hidden=true;render(Boolean(state.selected));
 if(!state.selected)$('content').focus();
}
function changeStatus(task,status) {
 if(!move(task,status,state))tell(tr('Current passing evidence and cleared dependencies are required.','يلزم دليل ناجح حديث وتسوية التبعيات.'));
 else tell(tr('Demo task status updated.','تم تحديث حالة المهمة التجريبية.'));
 save();renderContent();renderInspector();$('move')?.focus();
}
document.addEventListener('click',e=>{
 const b=e.target.closest('button');if(!b)return;
 if(b.dataset.task){state.selected=b.dataset.task;renderContent();renderInspector(true);save();return;}
 if(b.dataset.milestone){state.milestone=b.dataset.milestone;state.view='board';render();$('content').focus();return;}
 if(b.dataset.clear){state[b.dataset.clear]=b.dataset.clear==='blocked'?false:'';render();$('filter-menu')?.querySelector('summary').focus();return;}
 const task=tasks.find(x=>x.id===state.selected);
 switch(b.dataset.action){
 case 'close':state.selected='';render();($('content').querySelector('[data-task="'+task.id+'"]')||$('content')).focus();break;
 case 'overview':case 'board':if(linked)returnProject();state.view=b.dataset.action;state.selected='';render();$('bar').querySelector('[aria-current]').focus();break;
 case 'layout-board':case 'layout-list':state.layout=b.dataset.action.slice(7);state.compactBoard=state.layout==='board';render();$('filters').querySelector('[aria-pressed=true]').focus();break;
 case 'reset':Object.assign(state,{search:'',milestone:'',priority:'',status:'',blocked:false});render();$('search').focus();break;
 case 'language':state.ar=!state.ar;render();document.querySelector('[data-action=language]').focus();break;
 case 'invalidate':invalidate(task,state);render(true);tell(tr('Fixture evidence is stale.','الدليل التجريبي قديم.'));break;
 case 'report':state.report=!state.report;render();document.querySelector('[data-action=report]').focus();break;
 case 'galaxy':case 'developer':openLinked(b.dataset.action);break;
 case 'project':returnProject();break;
 case 'approval':$('approval').innerHTML='<h2 id="approval-title">'+tr('Pilot plan review','مراجعة خطة التجربة')+'</h2><p>'+tr('Review fixture plan r2. A demo plan approval records intent only. Execution stays unavailable.','راجع الخطة التجريبية للمراجعة ٢. تسجل الموافقة النية فقط ويظل التنفيذ غير متاح.')+'</p>'+(!state.approved?action('approve',tr('Approve demo plan','الموافقة على الخطة التجريبية')):'<p>'+tr('Demo plan approved','تمت الموافقة التجريبية')+'</p>')+' <form method="dialog"><button>'+tr('Close','إغلاق')+'</button></form>';$('approval').setAttribute('aria-labelledby','approval-title');$('approval').showModal();break;
 case 'approve':state.approved=true;$('approval').close();render();document.querySelector('[data-action=approval]').focus();break;
 }
});
document.addEventListener('input',e=>{
 if(e.target.id!=='search')return;
 state.search=e.target.value;save();renderContent();
 if($('result-count'))$('result-count').textContent=filterTasks(state).length+' '+tr('tasks','مهام');
});
document.addEventListener('change',e=>{
 const {id,value,checked}=e.target;
 if(['milestone','priority','status','blocked','startup'].includes(id)){state[id]=id==='blocked'?checked:value;render();$(id)?.focus();}
 if(id==='move')changeStatus(tasks.find(x=>x.id===state.selected),value);
});
$('content').addEventListener('scroll',()=>{state.scroll[state.view]={top:$('content').scrollTop,left:$('content').scrollLeft};save();});
document.addEventListener('pointerdown',e=>{
 const menu=$('filter-menu');if(menu?.open&&!menu.contains(e.target))menu.open=false;
});
document.addEventListener('keydown',e=>{
 if(e.key==='Escape'&&!$('approval').open){
  if($('filter-menu')?.open){$('filter-menu').open=false;$('filter-menu').querySelector('summary').focus();}
  else if(!$('inspector').hidden)$('inspector').querySelector('[data-action=close]').click();
 }
 if(e.key==='Tab'&&$('inspector').getAttribute('aria-modal')==='true'&&!$('inspector').hidden){
  const controls=[...$('inspector').querySelectorAll('button,select')];
  if(e.shiftKey&&(document.activeElement===controls[0]||document.activeElement===$('task-title'))){e.preventDefault();controls.at(-1).focus();}
  else if(!e.shiftKey&&document.activeElement===controls.at(-1)){e.preventDefault();controls[0].focus();}
 }
 if(e.key.toLowerCase()==='f'&&!e.ctrlKey&&!e.metaKey&&!e.altKey&&!$('approval').open&&!$('content').inert&&!$('filters').hidden&&!e.target.matches('input,select,textarea')){
  e.preventDefault();$('filter-menu').open=true;$('milestone').focus();
 }
});
$('content').addEventListener('dragstart',e=>{const card=e.target.closest('[data-task]');if(card)e.dataTransfer.setData('text/plain',card.dataset.task);});
$('content').addEventListener('dragover',e=>{if(e.target.closest('[data-drop]'))e.preventDefault();});
$('content').addEventListener('drop',e=>{const col=e.target.closest('[data-drop]');if(col){e.preventDefault();changeStatus(tasks.find(t=>t.id===e.dataTransfer.getData('text/plain')),col.dataset.drop);}});
narrow.addEventListener('change',()=>render());
matchMedia('(max-width:900px)').addEventListener('change',()=>renderInspector(Boolean(state.selected)));
render();
