// Appended inside the Phase 1 module by prepare.mjs; no renderer source edits.
const homeKinds={skill:['Skills','مهارات'],note:['Notes','ملاحظات'],hub:['Concepts','مفاهيم'],suite:['Suites','مجموعات'],file:['Files','ملفات'],wiki:['Wiki','ويكي'],tool:['Tools','أدوات'],world:['Worlds','عوالم']};
const homeText={atmosphere:'أجواء الفضاء',navigation:'التنقل',search:'ابحث عن عقدة',inspector:'المفتش',hubs:'أبرز العقد',controls:'عناصر تحكم الرسم',reduce:'تقليل الحركة',fit:'ملاءمة',focus:'عرض التركيز',restore:'استعادة العرض',filters:'التصفية',reset:'إعادة ضبط',preview:'معاينة',simulated:'محاكاة',mode:'وضع المحادثة',general:'محادثة عامة',knowledge:'معرفة مساحة العمل',send:'إرسال تجريبي',manage:'إدارة الاختصارات',close:'إغلاق'};
let homeArabic=false;
const homeOriginal=new Map([...document.querySelectorAll('[data-t]')].map(e=>[e,e.textContent]));
const homeActive=new Set(Object.keys(homeKinds));
const homeDegree=new Map();
for(const l of data.links)for(const endpoint of [l.source,l.target]){
  const id=endpoint.id??endpoint;homeDegree.set(id,(homeDegree.get(id)||0)+1);
}
const homeVisible=n=>homeActive.has(n.kind);
function homeApplyFilter(){
  graph.nodeVisibility(homeVisible).linkVisibility(l=>[l.source,l.target].every(n=>homeVisible(typeof n==='object'?n:data.nodes[n])));
  for(const [id,el] of labelsById)el.style.display=homeVisible(data.nodes[id])?'':'none';
  homeInspect();
}
function homeButton(label, action){
  const b=document.createElement('button');b.type='button';b.textContent=label;b.onclick=action;return b;
}
function homeRow(parent,label,color,count,action){
  const b=homeButton('',action);b.className='row';
  const dot=document.createElement('i');dot.className='dot';dot.style.background='#'+color.toString(16).padStart(6,'0');
  const title=document.createElement('span');title.append(dot,label);
  const total=document.createElement('span');total.className='count';total.textContent=count;b.append(title,total);parent.append(b);return b;
}
function homeInspect(){
  const target=$('inspector'), n=data.nodes[selected];
  target.replaceChildren();
  const p=document.createElement('p');
  if(n){
    const title=document.createElement('strong');title.dir='auto';title.textContent=n.name;target.append(title);
    p.textContent=homeKinds[n.kind][+homeArabic]+' · '+(homeDegree.get(n.id)||0)+(homeArabic?' روابط':' connections');
    if(!homeVisible(n))p.textContent+=homeArabic?' · مخفية بالتصفية':' · hidden by filters';
    const note=document.createElement('small');note.textContent=homeArabic?'عقدة من البيانات التجريبية':'Synthetic fixture node';
    target.append(p,note);
  }else{p.textContent=homeArabic?'اختر عقدة لعرض تفاصيلها وروابطها.':'Select a node to inspect its connections.';target.append(p);}
}
const homeSelect=select;
select=function(id){homeSelect(id);for(const [i,el] of labelsById)el.style.display=homeVisible(data.nodes[i])?'':'none';homeInspect();};
function homePanels(){
  $('hubs').replaceChildren();$('categories').replaceChildren();
  for(const n of data.nodes.filter(n=>n.label).sort((a,b)=>homeDegree.get(b.id)-homeDegree.get(a.id))){
    homeRow($('hubs'),n.name,colors[n.kind],homeDegree.get(n.id),()=>homeFocus(n));
  }
  for(const [kind,names] of Object.entries(homeKinds)){
    const b=homeRow($('categories'),names[+homeArabic],colors[kind],data.nodes.filter(n=>n.kind===kind).length,()=>{
      if(homeActive.has(kind))homeActive.delete(kind);else homeActive.add(kind);
      b.setAttribute('aria-pressed',homeActive.has(kind));homeApplyFilter();
    });
    b.setAttribute('aria-pressed',homeActive.has(kind));
  }
}
function homeFocus(n){if(!homeVisible(n)){homeActive.add(n.kind);homePanels();homeApplyFilter();}focus(n.id);}
$('reset').onclick=()=>{for(const k of Object.keys(homeKinds))homeActive.add(k);homePanels();homeApplyFilter();};
function homeResults(){
 const q=$('search').value.trim().toLowerCase();
 $('nodes').hidden=!q&&document.activeElement!==$('search');
 const hits=data.nodes.filter(n=>!q||n.name.toLowerCase().includes(q));
 $('result-count').textContent=homeArabic?hits.length+' نتيجة':hits.length+' results';
 $('result-count').hidden=$('nodes').hidden;
 $('nodes').replaceChildren(...hits.map(n=>{const b=homeButton(n.name,()=>homeFocus(n));b.className='row';return b;}));
}
$('search').onfocus=homeResults;$('search').oninput=homeResults;
$('search').onkeydown=e=>{
 if(e.key==='Enter'){e.preventDefault();$('nodes').querySelector('button')?.click();}
 if(e.key==='Escape'){$('nodes').hidden=true;$('result-count').hidden=true;}
 if(e.key==='ArrowDown'){$('nodes').querySelector('button')?.focus();e.preventDefault();}
};
const homeNarrow=matchMedia('(max-width: 62rem), (max-height: 37.5rem)');
function homeRail(open,moveFocus){$('rail').hidden=!open;$('rail-toggle').hidden=open;$('rail-toggle').setAttribute('aria-expanded',open);if(moveFocus)$(open?'search':'rail-toggle').focus();}
$('rail-toggle').onclick=()=>homeRail(true,true);$('rail-close').onclick=()=>homeRail(false,true);
homeNarrow.addEventListener('change',()=>homeRail(!homeNarrow.matches,false));homeRail(!homeNarrow.matches,false);
const homeTools={tools:['Tools','الأدوات','⌘'],knowledge:['Knowledge','المعرفة','◇'],projects:['Projects','المشاريع','▤'],approvals:['Approvals','الموافقات','✓'],voice:['Voice demo','محاكاة الصوت','♩']};
const homeIconPaths={
 tools:'M4 7h16v13H4z M8 7V4h8v3 M4 12h16',
 knowledge:'M12 5c-3-2-6-2-9-1v14c3-1 6-1 9 1 3-2 6-2 9-1V4c-3-1-6-1-9 1z M12 5v14',
 projects:'M3 6h7l2 2h9v11H3z',
 approvals:'M12 3l8 3v5c0 5-4 8-8 10-4-2-8-5-8-10V6z M8 12l3 3 5-6',
 voice:'M3 12h2m2-4v8m5-12v16m5-12v8m2-4h2'
};
const homeStorage='jarvis-phase2-dock';
let homeOrder=Object.keys(homeTools);
try{const saved=JSON.parse(localStorage.getItem(homeStorage));if(Array.isArray(saved))homeOrder=[...new Set(saved.filter(k=>Object.hasOwn(homeTools,k)))];}catch{}
function homeSave(){try{localStorage.setItem(homeStorage,JSON.stringify(homeOrder));}catch{}}
const homeStates=[['idle','Idle','خامل'],['listening','Listening','استماع'],['processing','Processing','معالجة'],['speaking','Speaking','تحدث']];
let homeVoice=0;
function homeVoiceRender(){const state=homeStates[homeVoice];$('core').dataset.state=state[0];$('voice-state').textContent=state[homeArabic?2:1]+' · '+(homeArabic?'محاكاة':'Simulated');}
function homeDock(){
 $('shortcuts').replaceChildren(...homeOrder.map(k=>{
    const [name,ar]=homeTools[k];
    const b=homeButton('',()=>{
      if(k==='voice'){homeVoice=(homeVoice+1)%homeStates.length;homeVoiceRender();}
      else if(k==='knowledge'){homeRail(true,true);}
      else if(k==='tools')homeManage();
      else $('reply').textContent=homeArabic?'غير متاح في هذه المعاينة.':name+' · deferred in this preview';
    });
    b.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="'+homeIconPaths[k]+'"/></svg>';
    b.dataset.tool=k;b.className='round';b.title=homeArabic?ar:name;b.setAttribute('aria-label',b.title);return b;
 }));
}
function homeToolList(){
 $('tool-list').replaceChildren(...Object.entries(homeTools).map(([k,[label,ar]])=>{
   const line=document.createElement('div');line.className='shortcut-row';
   const title=document.createElement('span');title.textContent=homeArabic?ar:label;line.append(title);
   const pos=homeOrder.indexOf(k);
   const pin=homeButton(pos<0?(homeArabic?'إضافة':'Pin'):(homeArabic?'إزالة':'Remove'),()=>{
      homeOrder=pos<0?[...homeOrder,k]:homeOrder.filter(x=>x!==k);homeSave();homeDock();homeToolList();$('tool-list').querySelector('[data-pin="'+k+'"]').focus();
   });const actions=document.createElement('div');actions.className='shortcut-actions';pin.dataset.pin=k;actions.append(pin);line.append(actions);
   if(pos>0)actions.append(homeButton(homeArabic?'تقديم':'Move earlier',()=>{
      [homeOrder[pos-1],homeOrder[pos]]=[homeOrder[pos],homeOrder[pos-1]];homeSave();homeDock();homeToolList();$('tool-list').querySelector('[data-pin="'+k+'"]').focus();
   }));
   return line;
 }));
}
function homeManage(){homeToolList();$('tools').showModal();}
$('manage').onclick=homeManage;
$('composer').onsubmit=e=>{
 e.preventDefault();if(!$('message').value.trim())return;
 $('reply').textContent=$('mode').value==='knowledge'
   ?(homeArabic?'رد تجريبي · وضع معرفة مساحة العمل · بيانات اصطناعية.':'Simulated reply · workspace knowledge mode · synthetic fixture only.')
   :(homeArabic?'رد تجريبي · وضع المحادثة العامة.':'Simulated reply · general conversation.');
 $('message').value='';
};
$('language').onclick=()=>{
 homeArabic=!homeArabic;document.documentElement.lang=homeArabic?'ar':'en';document.documentElement.dir=homeArabic?'rtl':'ltr';
 for(const [el,en] of homeOriginal)el.textContent=homeArabic?homeText[el.dataset.t]||en:en;
 homePanels();homeInspect();homeDock();homeVoiceRender();homeResults();
};
$('reduce').addEventListener('change',()=>document.body.classList.toggle('reduce-motion',$('reduce').checked));
const homeTicks=Array.from({length:84},(_,i)=>'<path d="M90 5v'+(i%7===0?9:4)+'" transform="rotate('+i*360/84+' 90 90)" opacity="'+(i%7===0?.95:.43)+'"/>').join('');
$('core').innerHTML='<svg viewBox="0 0 180 180" aria-hidden="true"><defs><radialGradient id="dial"><stop stop-color="#203237"/><stop offset="1" stop-color="#0b1419"/></radialGradient></defs><circle cx="90" cy="90" r="76" fill="#0b1117" stroke="#23383f"/><g fill="none" stroke="#8bceda" stroke-width="1">'+homeTicks+'<circle cx="90" cy="90" r="68" opacity=".55" stroke-dasharray="103 11 31 8"/><circle cx="90" cy="90" r="54" opacity=".5" stroke-dasharray="1 5"/></g><g class="signal" fill="none" stroke-linecap="round"><path class="orbit-blue" d="M96 18A72 72 0 0 1 158 68" stroke="#9ddbdf" stroke-width="2.4"/><path class="orbit-amber" d="M144 51A66 66 0 0 1 147 124" stroke="#d8ae66" stroke-width="3"/><path class="orbit-blue" d="M54 152A72 72 0 0 1 20 108" stroke="#649eb1" stroke-width="2"/></g><circle cx="90" cy="90" r="37" fill="url(#dial)" stroke="#48616b"/><circle cx="90" cy="90" r="31" fill="none" stroke="#32464f"/><text x="90" y="94" text-anchor="middle" fill="#e8f9f9" font-family="monospace" font-weight="700" font-size="12" letter-spacing="2">J.A.R.V.I.S.</text></svg>';
homePanels();homeInspect();homeDock();homeVoiceRender();
const backdrop=document.createElement('div');backdrop.className='contours';backdrop.setAttribute('aria-hidden','true');
backdrop.innerHTML='<svg viewBox="0 0 1600 900" preserveAspectRatio="xMidYMid slice">'+Array.from({length:19},(_,i)=>{
  const x=90+i*24,y=54+i*17;
  return '<path d="M'+(-x)+' '+y+' C '+(100+i*13)+' '+(-40+i*10)+' '+(220+i*12)+' '+(166+i*15)+' 429 0 M'+(1170-i*6)+' 900 C '+(1270+i*15)+' '+(690+i*7)+' '+(1470+i*15)+' '+(995-i*10)+' 1650 '+(719-i*8)+'"/>';
}).join('')+'</svg>';
document.body.append(backdrop);

const sky=document.createElement('div');
sky.className='space-atmosphere';sky.setAttribute('aria-hidden','true');
const clouds=document.createElement('div');clouds.className='nebula';
const meteor=document.createElement('div');meteor.className='meteor';
sky.append(clouds);
document.body.prepend(sky);
// Fixed seed for comparable browser captures. Each distance band is one layer.
let starSeed=93471;
function starRandom(){starSeed=(Math.imul(starSeed,1664525)+1013904223)>>>0;return starSeed/4294967296;}
for(const [band,count,radius,alpha] of [['far',74,.62,.25],['mid',39,.83,.38],['near',16,1.05,.52]]){
 const layer=document.createElement('div');
 layer.className='star-depth '+band;
 layer.style.backgroundImage=Array.from({length:count},()=>{
   const x=starRandom()*100,y=starRandom()*100,brightness=alpha*(.42+starRandom()*.58);
   return `radial-gradient(circle at ${x.toFixed(3)}% ${y.toFixed(3)}%,rgba(199,217,246,${brightness.toFixed(3)}) 0 ${radius}px,transparent ${radius+.65}px)`;
 }).join(',');
 sky.append(layer);
}
sky.append(meteor);
function syncAtmosphere(){
 const enabled=$('atmosphere').checked;
 sky.hidden=!enabled;
 graph.backgroundColor(enabled?'rgba(11,13,16,0)':'#0b0d10');
}
try{$('atmosphere').checked=localStorage.getItem('jarvis-phase2-atmosphere')!=='off';}catch{}
$('atmosphere').onchange=()=>{
 syncAtmosphere();
 try{localStorage.setItem('jarvis-phase2-atmosphere',$('atmosphere').checked?'on':'off');}catch{}
};
function syncHomeMotion(){
 document.body.classList.toggle('reduce-motion',$('reduce').checked);
 document.body.classList.toggle('page-hidden',document.hidden);
}
$('reduce').addEventListener('change',syncHomeMotion);
reduced.addEventListener('change',syncHomeMotion);
document.addEventListener('visibilitychange',syncHomeMotion);
syncAtmosphere();syncHomeMotion();

// Adjust projection only. Orbit, target, saved poses and both presets stay intact.
function homeFrameViewport(){
  const aspect = innerWidth / Math.max(1, innerHeight);
  const camera = graph.camera();
  camera.zoom = Math.min(1, aspect / 1.55);
  camera.updateProjectionMatrix();
}
window.addEventListener('resize', homeFrameViewport);
homeFrameViewport();
