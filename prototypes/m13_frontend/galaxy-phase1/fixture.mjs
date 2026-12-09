const groups = [
  [-150, 30, 0, 150, 115, 75, 165, 'skill'],
  [-38, 182, -60, 90, 122, 72, 80, 'skill'],
  [-210, -135, 48, 116, 65, 85, 65, 'skill'],
  [-50, -140, -75, 82, 83, 104, 67, 'skill'],
  [165, -15, 12, 103, 91, 75, 136, 'note'],
  [212, -164, -27, 32, 103, 59, 32, 'note']
];
export const colors = {skill:0x617ba9,note:0x57947b,hub:0xb9953d,suite:0x7464a6,file:0x41444e,wiki:0xa6aaac,tool:0x8f576e,world:0x9a643e};

export function fixture(spacing=1) {
  let seed=246813579;
  const rand=()=>((seed=(Math.imul(seed,1664525)+1013904223)>>>0)/4294967296);
  const nodes=[], links=[], keys=new Set(), ranges=[];
  const hubNames=['Skill Suites','Recruiting Suite','Trading Suite','Crypto Suite','AI Workshop','Wiki'];
  function link(a,b) {
    if(a===b)return false;
    const key=a<b?a+':'+b:b+':'+a;
    if(keys.has(key))return false;
    keys.add(key); links.push({source:a,target:b}); return true;
  }
  groups.forEach(([cx,cy,cz,sx,sy,sz,count,primary],g)=>{
    const start=nodes.length;
    for(let i=0;i<count;i++){
      const id=nodes.length, anchor=i%4, extent=i===0?0:.24+.78*rand()**1.5;
      const angle=rand()*Math.PI*2, z=rand()*2-1, ring=Math.sqrt(1-z*z);
      const primaryType=i===0?([1,2,3].includes(g)?'suite':'hub'):i<5?(i%2?'hub':'suite'):rand()<.34?'file':primary;
      const kind=i>5&&g>=4&&rand()<.18?['wiki','tool','world'][Math.floor(rand()*3)]:primaryType;
      const x=cx*spacing+sx*(Math.cos(angle)*ring*extent+(i?(.18*anchor-.27):0));
      const y=cy*spacing+sy*(Math.sin(angle)*ring*extent+(i?(.13*anchor-.19):0));
      const depth=cz*spacing+sz*z*extent;
      nodes.push({id,g,kind,name:i===0?hubNames[g]:i<5?hubNames[g]+' · '+i:kind+' '+(id+1),
        x,y,z:depth,fx:x,fy:y,fz:depth,r:i===0?6.8:i<5?4.9:kind==='file'?2+rand():2.8+rand()*1.8,
        label:i===0});
      if(i)link(id,i<5||rand()<.27?start:start+1+Math.floor(rand()*Math.min(4,i-1)));
    }
    ranges.push([start,count]);
  });
  for(const [a,b] of [[0,1],[0,2],[0,3],[0,4],[1,4],[3,4],[4,5]]){
    const [s]=ranges[a], [t]=ranges[b]; link(s,t);
    for(let k=0;k<7;k++)link(s+Math.floor(rand()*16),t+Math.floor(rand()*16));
  }
  while(links.length<1954){
    const [start,count]=ranges[Math.floor(rand()*ranges.length)];
    const a=start+Math.floor(rand()*count);
    const b=rand()<.42?start+Math.floor(rand()*5):start+Math.floor(rand()*count);
    link(a,b);
  }
  return {nodes,links,focus:ranges[4][0]};
}
