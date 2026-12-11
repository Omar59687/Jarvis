export const sessions = [
  {id:'atlas',project:'Atlas Lantern',title:'Verify the launch-date handling',branch:'demo/atlas-dates',commit:'demo-atlas-001',
   request:'Review date handling and propose the smallest correction. Use the screenshot as context.',skill:'date-review',file:'src/launch.py',
   plan:'Normalize the incoming date before comparing it. Run the protected date fixtures and attach the captured output.',
   before:'return raw_date == launch_date',after:'return parse_date(raw_date) == launch_date'},
  {id:'index',project:'Atlas Lantern',title:'Inspect the search index',branch:'demo/search-index',commit:'demo-index-002',
   request:'Check how the index handles an empty query.',skill:'index-review',file:'src/search.py',
   plan:'Return an empty result for blank input and verify the existing bounded query fixtures.',
   before:'return index.search(query)',after:'return index.search(query) if query.strip() else []'}
];
export const mentions = session => ({
  '@': [session.file,'verification/expected-results.txt'],
  '$': [session.skill,'accessible-review'],
  '/': ['plan','evidence','help']
});
export function replyFor(mode,session){
  return mode===1
    ? 'Synthetic workspace evidence: '+session.file+' is part of snapshot '+session.commit+'. Open Evidence to inspect the fixture.'
    : 'Scripted general reply. Use the session plan and evidence views to explore this workflow.';
}
export const freshSession=()=>({draft:'',model:0,mode:0,scroll:null,panel:null,output:false,status:'pending',messages:[],turn:'repair'});
export function readState(raw){
  try{const s=JSON.parse(raw);if(s&&sessions.some(row=>row.id===s.active)&&s.threads&&typeof s.threads==='object')return s;}catch{}
  return {active:sessions[0].id,threads:{},arabic:false};
}
