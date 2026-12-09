export const workspaces = ['Personal', 'Studio'];
export const projects = {
  Personal: {name:'Atlas Lantern', goal:'Verify the launch brief and its supporting evidence', tasks:['Trace website structure','Review source capture','Approve report export']},
  Studio: {name:'Northstar', goal:'Review the release brief and component inventory', tasks:['Inventory site components','Review accessibility notes','Approve report export']}
};
export const models = ['Qwen 3.5 4B · Local', 'Bonsai 27B · Local'];
export const tools = {
  Tools: [['Repository index','Commit-pinned source exploration','Existing capability · demo only'],['Website analysis','Read a bounded and approved target','Existing capability · demo only']],
  Skills: [['Frontend review','Versioned review guidance','Existing registry · demo only'],['Accessibility check','Keyboard and contrast review','Synthetic skill']],
  MCP: [['External connectors','Provider-specific connectivity','Deferred in this demo']]
};
export function reply(mode, scope) {
  return mode === 'knowledge'
    ? 'Mock knowledge reply: the '+projects[scope].name+' brief points to Evidence E1. Open the report to inspect the synthetic capture.'
    : 'Mock general reply: I can help outline your next step. This response is scripted and uses no model or workspace evidence.';
}
export function galaxy(scope) {
  const p=projects[scope];
  const hubs=[
    {id:'root',label:scope,kind:'Workspace',x:450,y:295},
    {id:'project',label:p.name,kind:'Project',x:302,y:205,parent:'root',route:'Overview'},
    {id:'session',label:'Research session',kind:'Session',x:555,y:187,parent:'root',route:'Session'},
    {id:'report',label:'Website report',kind:'Evidence',x:599,y:374,parent:'session',route:'Report'},
    {id:'task',label:p.tasks[0],kind:'Task',x:268,y:365,parent:'project',route:'Task'},
    {id:'memory',label:'Approved notes',kind:'Memory',x:455,y:448,parent:'root',route:'Knowledge'},
  ];
  return hubs.concat(hubs.slice(1).flatMap((hub,i)=>Array.from({length:11},(_,j)=>{
    const angle=j*2.399+i*.8, radius=25+j*7;
    return {id:hub.id+j,label:hub.kind+' reference '+(j+1),kind:'Reference',x:hub.x+Math.cos(angle)*radius,y:hub.y+Math.sin(angle)*radius,parent:hub.id};
  })));
}
