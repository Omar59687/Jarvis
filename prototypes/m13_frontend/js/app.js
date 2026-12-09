import {workspaces,projects,models,tools,galaxy,reply} from './mock-api.js';

const concept=document.body.dataset.concept;
const root=document.querySelector('#app');
const key='jarvis-m13:'+concept;
const defaults=()=>({route:'Galaxy',task:0,taskStages:[0,1,2],visited:false,view:'Overview',startup:'Resume last view',selection:'root',filter:'All',zoom:1,x:0,y:0,mode:'general',model:0,voice:'Idle',messages:[],approval:'Pending',steps:0,positions:{},panels:{}});
let data;
try {data=JSON.parse(localStorage.getItem(key))||{};} catch {data={};}
data.scopes??={};
if (!workspaces.includes(data.scope)) data.scope=workspaces[0];
let s;
const save=()=>{ data.scopes[data.scope]=s; localStorage.setItem(key,JSON.stringify(data)); };
const pick=()=>{s={...defaults(),...data.scopes[data.scope],voice:'Idle'};};pick();
const esc=value=>String(value).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
const btn=(label,action,arg='',extra='')=>'<button type="button" data-do="'+action+'" data-arg="'+esc(arg)+'" '+extra+'>'+esc(label)+'</button>';
const nav=(name,label=name)=>btn(label,'nav',name,s.route===name?'aria-current="page"':'');
const panelOpen=()=>!!s.panels[s.route];
const routes=['Galaxy','Project','Board','Session','Knowledge','Armory','Approvals','Settings'];
const projectRoutes=['Overview','Board','Session','Report','Task'];
const conceptNames={'workbench':'Desktop Workbench','project-canvas':'Project Canvas','command-workspace':'Command Workspace'};
let running=null;
function continueRun(){
  if(running||s.steps<1||s.steps>=4) return;
  const scope=data.scope;
  running=setInterval(()=>{
    const current=data.scopes[scope];
    if(!current||current.steps>=4){clearInterval(running);running=null;continueRun();return;}
    current.steps++;
    localStorage.setItem(key,JSON.stringify(data));
    if(scope===data.scope){
      const activity=root.querySelector('#activity');
      if(activity) activity.innerHTML=activityRows();
      if(current.steps===4&&activity) activity.insertAdjacentHTML('beforeend',nav('Report','Open website report'));
    }
  },2100);
}
function go(route, task){
  s.positions[s.route]=window.scrollY;
  if(route==='Project'){
    route=!s.visited?'Overview':({'Project overview':'Overview','Project board':'Board'}[s.startup]||s.view);
  }
  if(task!==undefined) s.task=task;
  if(projectRoutes.includes(route)){s.visited=true;s.view=route;}
  s.route=route; save(); render(true);
}
function graphView(compact=false){
  const nodes=galaxy(data.scope), selected=nodes.find(n=>n.id===s.selection)||nodes[0];
  const visible=nodes.filter(n=>s.filter==='All'||n.kind===s.filter||n.id===selected.id||n.id==='root');
  const ids=new Set(visible.map(n=>n.id));
  const related=new Set([selected.id, selected.parent,...nodes.filter(n=>n.parent===selected.id).map(n=>n.id)]);
  const palette={Workspace:'#d3bdea',Project:'#be9ad8',Session:'#89a8e4',Evidence:'#ebbd83',Task:'#a5a1e0',Memory:'#82c6b4',Reference:'#74819c'};
  return '<div class="split"><div class="galaxy earth"><div class="toolbar"><label>Filter <select id="filter">'+['All','Workspace','Project','Session','Evidence','Task','Memory','Reference'].map(k=>'<option '+(s.filter===k?'selected':'')+'>'+k+'</option>').join('')+'</select></label>'+btn('−','zoom','-1','aria-label="Zoom out"')+btn('+','zoom','1','aria-label="Zoom in"')+btn('Fit','fit')+'</div>'+
  '<svg class="graph" viewBox="0 0 900 600" aria-hidden="true"><g id="camera" transform="translate('+s.x+' '+s.y+') translate(450 300) scale('+s.zoom+') translate(-450 -300)">'+visible.filter(n=>ids.has(n.parent)).map(n=>{const p=nodes.find(item=>item.id===n.parent);return '<line class="'+(related.has(p.id)&&related.has(n.id)&&s.selection!=='root'?'lit':'')+'" x1="'+p.x+'" y1="'+p.y+'" x2="'+n.x+'" y2="'+n.y+'"/>';}).join('')+visible.map(n=>'<g class="node '+(n.id===selected.id?'selected':s.selection!=='root'&&!related.has(n.id)?'faded':'')+'" data-node="'+n.id+'" transform="translate('+n.x+' '+n.y+')"><circle class="hit" r="16"/><circle r="'+(n.kind==='Reference'?3:8)+'" fill="'+palette[n.kind]+'"/>'+((n.kind!=='Reference'||n.id===selected.id)?'<text x="12" y="-7">'+esc(n.label)+'</text>':'')+'</g>').join('')+'</g></svg>'+
  (!compact?'<div class="dock toolbar"><span class="eyebrow">◉ JARVIS</span>'+btn('Ask or find…','palette')+nav('Session','Conversation')+'</div>':'')+'</div>'+
  '<aside class="inspect"><p class="eyebrow">NODE INSPECTOR</p><h2>'+esc(selected.label)+'</h2><p class="muted">'+selected.kind+' · '+(related.size-1)+' visible relationship candidates</p>'+(selected.route?nav(selected.route,'Open '+selected.kind.toLowerCase()):'')+
  '<p><label for="node-search">Find a node</label></p><input id="node-search" type="search" placeholder="Search nodes"><div class="list" id="node-list">'+visible.map(n=>btn(n.label,'node',n.id,'aria-pressed="'+(n.id===selected.id)+'"')).join('')+'</div></aside></div>';
}
const stages=['Open approved synthetic target','Capture page and inspect structure','Record source excerpts','Publish evidence report'];
function activityRows(){
 return stages.map((name,i)=>'<div class="row"><span>'+name+'</span><span class="'+(s.steps>i+1||s.steps===4?'good':'muted')+'">'+(s.steps===4||s.steps>i+1?'Complete':s.steps===i+1?'Working…':'Pending')+'</span></div>').join('');
}
function session(){
 return '<div class="transcript"><div><p class="eyebrow">SESSION / SYNTHETIC</p><h1>Website investigation</h1><p class="muted">Read-only workflow demonstration · local mock responses</p></div><div class="message">Jarvis · Preview the investigation, follow its activity, then open the supporting report.</div><div class="evidence"><h2>Execution activity</h2><div id="activity">'+activityRows()+(s.steps===4?nav('Report','Open website report'):'')+'</div>'+btn('Run simulated analysis','run','',s.steps?'disabled':'')+'</div><details><summary>Git and code context · synthetic</summary><pre>branch: demo/atlas-review\ncommit: synthetic-e1\n+ &lt;main&gt;Evidence capture&lt;/main&gt;</pre></details>'+
 s.messages.map(m=>'<div class="message user">'+esc(m.text)+'</div><div class="message">'+esc(m.answer)+'</div>').join('')+'</div>'+
 '<form class="composer" id="chat"><label>Message<textarea name="message" maxlength="1500" rows="3" placeholder="Ask Jarvis…" required></textarea></label><div class="toolbar"><label>Conversation mode<select id="mode"><option value="general" '+(s.mode==='general'?'selected':'')+'>General conversation</option><option value="knowledge" '+(s.mode==='knowledge'?'selected':'')+'>Workspace knowledge</option></select></label><label>Model · simulated<select id="model">'+models.map((m,i)=>'<option value="'+i+'" '+(s.model===i?'selected':'')+'>'+m+'</option>').join('')+'<option disabled>External providers · gated</option></select></label>'+btn('Voice demo · '+s.voice,'voice')+'<span class="grow"></span><button>Send mock message</button></div><p class="muted" role="status" id="audio-status">'+esc(s.voice)+' · no microphone access</p></form>';
}
let category='Tools';
function view(){
 const p=projects[data.scope];
 switch(s.route){
 case 'Galaxy':return '<p class="eyebrow">WORKSPACE GRAPH</p><h1>Knowledge Galaxy</h1>'+graphView();
 case 'Overview':return '<p class="eyebrow">PROJECT / OVERVIEW</p><h1>'+p.name+'</h1><p>'+p.goal+'</p><div class="row"><strong>Milestone · Evidence review</strong><span>'+ (s.steps===4?'Report available':'Capture pending')+'</span></div>'+board();
 case 'Board':return '<p class="eyebrow">PROJECT / TASKS</p><h1>'+p.name+' board</h1>'+board();
 case 'Task':return '<p class="eyebrow">PROJECT / TASK '+(s.task+1)+'</p><h1>'+p.tasks[s.task]+'</h1><p>'+p.goal+'</p><div class="toolbar">'+btn('Move to To do','move',0)+btn('Move to In progress','move',1)+btn('Move to In review','move',2)+nav('Session','Open developer session')+nav('Report','Review evidence')+nav('Board')+'</div>';
 case 'Session':return session();
 case 'Report':return '<p class="eyebrow">REPORT / EVIDENCE E1</p><h1>Website analysis</h1><div class="split"><div class="evidence"><div class="capture">Synthetic page capture · example.invalid</div><h2>Observed structure</h2><p>The fixture contains a header, a main region, and an evidence link.</p><h2>Inference</h2><p>The main region may be the best entry point for navigation review.</p></div><aside class="inspect"><h2>Evidence E1</h2><p>Source: section 1 of the mock capture.</p><details><summary>View source excerpt</summary><pre>&lt;main id="content"&gt;Release notes&lt;/main&gt;</pre></details>'+btn('Request mock export','request')+'</aside></div>';
 case 'Approvals':return '<p class="eyebrow">GLOBAL REVIEW QUEUE</p><h1>Approvals</h1>'+workspaces.map(w=>{const approval=(data.scopes[w]||defaults()).approval;return '<div class="row"><span>'+esc(w)+' / '+esc(projects[w].name)+' · export evidence report<br><small>Simulated · '+esc(approval)+'</small></span>'+btn('Review exact preview','review',w)+'</div>';}).join('');
 case 'Armory':return '<p class="eyebrow">CAPABILITIES</p><h1>Tool Armory</h1><div class="toolbar">'+Object.keys(tools).map(t=>btn(t,'category',t,'aria-pressed="'+(t===category)+'"')).join('')+'</div><label>Search '+category+' <input type="search" id="armory-search"></label><div id="inventory">'+tools[category].map(([name,desc,status])=>'<details class="row"><summary>'+name+' · '+status+'</summary><p>'+desc+' · Scope: '+data.scope+'.</p></details>').join('')+'</div>';
 case 'Knowledge':return '<p class="eyebrow">WORKSPACE SOURCES</p><h1>Knowledge &amp; memory</h1><details class="row"><summary>Approved note · Launch brief</summary><p>Synthetic document · Workspace: '+data.scope+'.</p>'+nav('Report','Open cited evidence')+'</details><details class="row"><summary>Pending memory proposal · Review required</summary><p>Fictional proposal. Permanent memory writes are deferred in this prototype.</p></details>';
 case 'Settings':return '<p class="eyebrow">LOCAL DEMO PREFERENCES</p><h1>Settings &amp; permissions</h1><div class="row"><label>Project startup <select id="startup">'+['Resume last view','Project overview','Project board'].map(o=>'<option '+(s.startup===o?'selected':'')+'>'+o+'</option>').join('')+'</select></label></div><div class="row">'+btn('Compact density','density','', 'aria-pressed="'+!!data.compact+'"')+btn('Hide wallpaper','art','','aria-pressed="'+!!data.noArt+'"')+btn('معاينة العربية / RTL','rtl','','aria-pressed="'+!!data.rtl+'"')+'</div><p>Permissions are illustrative. Backend authorization and external delegation are unavailable here.</p>';
 }
}
function board(){
 const p=projects[data.scope];
 return '<div class="columns">'+['To do','In progress','In review'].map((name,i)=>'<section class="column"><h2>'+name+'</h2>'+p.tasks.map((task,j)=>s.taskStages[j]===i?btn(task,'task',j):'').join('')+'</section>').join('')+'</div>';
}
const subnav=()=>['Overview','Board','Session','Report'].map(n=>nav(n)).join('');
function render(focus=false){
 const scroll=s.positions[s.route]||0;
 document.documentElement.dir=data.rtl?'rtl':'ltr';
 document.body.className=(data.compact?'compact ':'')+(data.noArt?'no-art':'');
 root.innerHTML='<div class="shell"><header class="topbar"><strong>JARVIS</strong><small>'+conceptNames[concept]+' · Prototype · Synthetic data</small><span class="grow"></span><label>Workspace <select id="scope">'+workspaces.map(w=>'<option '+(data.scope===w?'selected':'')+'>'+w+'</option>').join('')+'</select></label>'+btn('Find / Navigate','palette')+nav('Approvals','Review queue')+'<a href="../index.html">Compare A / B / C</a></header>'+
 (concept==='workbench'?'<nav class="rail" aria-label="Workspace navigation"><p class="eyebrow">WORKSPACE</p>'+routes.map(n=>nav(n)).join('')+'</nav>':'')+
 '<div class="body">'+(concept==='project-canvas'?'<nav class="tabs" aria-label="Project views">'+nav('Galaxy')+nav('Project',projects[data.scope].name)+subnav()+nav('Armory')+'</nav>':concept==='command-workspace'?'<nav class="tabs" aria-label="Current workspace shortcuts">'+nav('Galaxy')+nav('Project','Resume project')+nav('Board')+btn('Sessions','sessions')+'</nav>':'')+
 '<main tabindex="-1" class="surface '+(s.route==='Galaxy'?'galaxy-surface':s.route==='Session'?'earth':'')+'" id="surface">'+(data.rtl?'<p lang="ar" dir="rtl">مساحة العمل · بيانات تجريبية · مراجعة الأدلة</p>':'')+
 (projectRoutes.includes(s.route)?'<div class="toolbar">'+nav('Board','Project board')+btn(panelOpen()?'Hide knowledge graph':'Show knowledge graph','panel','','aria-expanded="'+panelOpen()+'"')+'</div>':'')+view()+
 (projectRoutes.includes(s.route)&&panelOpen()?'<section aria-label="Related knowledge">'+graphView(true)+'</section>':'')+'</main></div></div><dialog id="dialog"></dialog><div id="feedback" role="status"></div>';
 window.scrollTo(0,scroll);
 if(focus) document.querySelector('#surface').focus({preventScroll:true});
 const graph=root.querySelector('.graph');if(graph) bindGraph(graph);
}
function dialog(kind, scope=data.scope){
 const d=root.querySelector('#dialog');
 const p=projects[scope];
 const content=kind==='review'?'<h2>Exact preview · mock export</h2><div class="evidence"><p>Workspace: '+scope+' · '+p.name+'</p><p>Export: synthetic evidence E1 · Destination: simulated local report.</p><p>State: '+(data.scopes[scope]||defaults()).approval+'</p></div>'+((data.scopes[scope]||defaults()).approval==='Pending'?'<div class="toolbar">'+btn('Confirm simulated approval','decision',scope)+btn('Decline','decline',scope)+'</div>':''):
 kind==='sessions'?'<h2>Session tray</h2>'+nav('Session','Website investigation · '+(s.steps>0&&s.steps<4?'Running':'Open')):
 '<h2>Find / Navigate</h2><label>Filter destinations <input type="search" id="destination-search" autofocus></label><div class="tray" id="destinations">'+routes.map(n=>nav(n)).join('')+'</div>';
 d.innerHTML=content+'<form method="dialog"><button>Close</button></form>';
 const opener=document.activeElement;
 d.addEventListener('close',()=>{if(opener?.isConnected)opener.focus();},{once:true});
 d.showModal();
}
function toast(message){
 const f=root.querySelector('#feedback');f.textContent=message;f.className='toast';
 setTimeout(()=>{f.textContent='';f.className='';},4500);
}
function bindGraph(svg){
 let pointer;
 svg.onpointerdown=e=>{if(e.target.closest('[data-node]'))return;pointer=[e.clientX,e.clientY,s.x,s.y];svg.setPointerCapture(e.pointerId);};
 svg.onpointermove=e=>{if(!pointer)return;const ratio=1/(svg.getScreenCTM()?.a||1);s.x=pointer[2]+(e.clientX-pointer[0])*ratio;s.y=pointer[3]+(e.clientY-pointer[1])*ratio;svg.querySelector('#camera').setAttribute('transform','translate('+s.x+' '+s.y+') translate(450 300) scale('+s.zoom+') translate(-450 -300)');};
 svg.onlostpointercapture=()=>{pointer=null;save();};
}
root.onclick=e=>{
 const n=e.target.closest('[data-node]'); if(n){s.selection=n.dataset.node;save();render();return;}
 const b=e.target.closest('[data-do]');if(!b)return;
 const {do:action,arg}=b.dataset;
 if(action==='nav'){go(arg);return;}
 if(action==='task'){go('Task',Number(arg));return;}
 if(action==='palette'||action==='sessions'||action==='review'){dialog(action,arg||data.scope);return;}
 if(action==='move'){s.taskStages[s.task]=Number(arg);save();render(true);toast('Mock task status updated.');return;}
 if(action==='panel')s.panels[s.route]=!panelOpen();
 if(action==='node')s.selection=arg;
 if(action==='fit')Object.assign(s,{x:0,y:0,zoom:1});
 if(action==='zoom')s.zoom=Math.max(.5,Math.min(3,s.zoom+Number(arg)*.2));
 if(action==='category')category=arg;
 if(action==='density')data.compact=!data.compact;
 if(action==='art')data.noArt=!data.noArt;
 if(action==='rtl')data.rtl=!data.rtl;
 if(action==='voice'){const phases=['Idle','Listening','Processing','Speaking'];s.voice=phases[(phases.indexOf(s.voice)+1)%phases.length];b.textContent='Voice demo · '+s.voice;root.querySelector('#audio-status').textContent=s.voice+' · no microphone access';save();return;}
 if(action==='run'){s.steps=1;save();continueRun();}
 if(action==='decision'||action==='decline'){const target=data.scopes[arg]??=defaults();if(target.approval==='Pending')target.approval=action==='decision'?'Mock approved':'Mock declined';}
 if(action==='request'){if(s.approval==='Pending'&&!s.notified){s.notified=true;save();toast('Mock approval waiting in the global review queue.');}else toast('See the simulated request in the global review queue.');return;}
 save();render();
 const focusTarget=[...root.querySelectorAll('[data-do]')].find(el=>el.dataset.do===action&&el.dataset.arg===arg);
 if(focusTarget) focusTarget.focus({preventScroll:true}); else if(action==='decision'||action==='decline')root.querySelector('#surface').focus({preventScroll:true});
};
root.onchange=e=>{
 const {id,value}=e.target;
 if(id==='scope'){save();data.scope=value;pick();save();render(true);continueRun();}
 if(id==='filter'){s.filter=value;save();render();root.querySelector('#filter').focus();}
 if(['startup','mode','model'].includes(id)){s[id]=id==='model'?Number(value):value;save();}
};
root.oninput=e=>{
 const group={'node-search':'#node-list button','destination-search':'#destinations button','armory-search':'#inventory details'}[e.target.id];
 if(group)root.querySelectorAll(group).forEach(item=>{item.hidden=!item.textContent.toLowerCase().includes(e.target.value.toLowerCase());});
};
root.onsubmit=e=>{
 if(e.target.id!=='chat')return;
 e.preventDefault();const msg=new FormData(e.target).get('message').trim();if(!msg)return;
 s.messages.push({text:msg,answer:reply(s.mode,data.scope)});s.messages=s.messages.slice(-30);save();render();root.querySelector('textarea').focus();
};
window.addEventListener('scroll',()=>{const current=s;const route=s.route;current.positions[route]=window.scrollY;if(current===s)save();},{passive:true});
document.addEventListener('keydown',e=>{if(e.altKey&&e.key.toLowerCase()==='k'&&!root.querySelector('dialog').open){e.preventDefault();dialog('palette');}});
render();save();continueRun();
