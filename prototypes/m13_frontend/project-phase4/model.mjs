export const statuses = ['todo', 'active', 'review', 'verified'];
export const milestones = {pilot:['Internal pilot','التجربة الداخلية'], release:['Release readiness','جاهزية الإطلاق']};
const rows = [
 ['101','Review keyboard navigation','مراجعة التنقل بلوحة المفاتيح','pilot','high','review','NK'],
 ['102','Publish pilot checklist','نشر قائمة التحقق التجريبية','pilot','normal','todo','LM','101'],
 ['103','Check launch-date handling','التحقق من معالجة تاريخ الإطلاق','pilot','high','active','NK'],
 ['104','Validate workspace isolation','التحقق من عزل مساحة العمل','pilot','high','verified','SA'],
 ['105','Review release evidence','مراجعة أدلة الإصدار','release','high','review','SA'],
 ['106','Verify responsive layouts','التحقق من التخطيطات المتجاوبة','release','normal','active','LM'],
 ['107','Prepare rollback notes','إعداد ملاحظات التراجع','release','low','todo','SA'],
 ['108','Check repository snapshot','التحقق من لقطة المستودع','release','normal','verified','NK'],
 ['109','Review Arabic task labels','مراجعة تسميات المهام العربية','release','normal','todo','LM'],
];
export const tasks = rows.map(([id,en,ar,milestone,priority,status,owner,dependency])=>({id,en,ar,milestone,priority,status,owner,dependency,revision:2,evidence:status==='verified'||id==='103'?2:id==='105'?1:null}));
export const statusOf = (task, state) => state.moves[task.id] ?? task.status;
export const hasEvidence = (task, state) => task.evidence === task.revision && !state.stale[task.id];
export const blocked = (task,state) => Boolean(task.dependency && statusOf(tasks.find(t=>t.id===task.dependency), state)!=='verified');
export const verifiedCount = (rows,state) => rows.filter(t=>statusOf(t,state)==='verified'&&hasEvidence(t,state)).length;
export function move(task, status, state) {
 if (!task || !statuses.includes(status) || (status==='verified' && (!hasEvidence(task,state)||blocked(task,state)))) return false;
 state.moves[task.id]=status;
 return true;
}
export function invalidate(task,state) {
 state.stale[task.id]=true;
 if(statusOf(task,state)==='verified') move(task,'review',state);
}
export function filterTasks(state) {
 const q=state.search.trim().toLowerCase();
 return tasks.filter(t=>(!q||('ATL-'+t.id+' '+t.en+' '+t.ar).toLowerCase().includes(q)) &&
   (!state.milestone||state.milestone===t.milestone) && (!state.priority||state.priority===t.priority) &&
   (!state.status||state.status===statusOf(t,state)) && (!state.blocked||blocked(t,state)))
   .sort((a,b)=>['high','normal','low'].indexOf(a.priority)-['high','normal','low'].indexOf(b.priority));
}
export function fresh() {
 return {view:'overview',layout:'board',selected:'',search:'',milestone:'',priority:'',status:'',blocked:false,moves:{},stale:{},approved:false,ar:false,startup:'resume',scroll:{},report:false};
}
