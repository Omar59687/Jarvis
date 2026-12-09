import ForceGraph3D from '3d-force-graph';
import {AmbientLight, DirectionalLight, SphereGeometry, Mesh, MeshLambertMaterial} from 'three';
import {fixture,colors} from './fixture.mjs';

const $=id=>document.getElementById(id);
const fields={
  size:[.6,1.7,1,.05], edges:[.03,.4,.15,.01], light:[.25,1.4,.8,.05],
  spacing:[.7,1.6,1,.05], framing:[.75,1.6,1,.05]
};
const params=Object.fromEntries(Object.entries(fields).map(([k,v])=>[k,v[2]]));
const reduced=matchMedia('(prefers-reduced-motion: reduce)');
$('reduce').checked=reduced.matches;
reduced.addEventListener('change',e=>{$('reduce').checked=e.matches;});
let data=fixture(), selected=null, neighborhood=new Set(), positions;
const geometry=new SphereGeometry(1,12,8);
const view=$('view');
const edgeColor=link=>{
   const a=link.source.id??link.source,b=link.target.id??link.target;
   const tint=data.nodes[a]?.g===4&&data.nodes[b]?.g===4?'110,153,130':'96,110,132';
   const opacity=selected===null?params.edges:neighborhood.has(a)&&neighborhood.has(b)?Math.min(.55,params.edges*2):params.edges*.19;
   return 'rgba('+tint+','+opacity+')';
 };
const graph=new ForceGraph3D(view,{controlType:'orbit'})
 .backgroundColor('#0b0d10')
 .enableNodeDrag(false).showNavInfo(false).cooldownTicks(0)
 .nodeLabel(node=>node.name)
 .nodeThreeObject(node=>{
   const mesh=new Mesh(geometry,new MeshLambertMaterial({color:colors[node.kind]}));
   mesh.scale.setScalar(node.r*params.size);
   return mesh;
 })
 .linkWidth(0)
 .linkOpacity(1).linkColor(edgeColor)
 .onNodeClick(node=>focus(node.id))
 .onBackgroundClick(()=>{select(null);});
const ambient=new AmbientLight(0xffffff,.85);
const directional=new DirectionalLight(0xffffff,params.light);
directional.position.set(-180,230,300);
graph.lights([ambient,directional]);
graph.renderer().setPixelRatio(Math.min(devicePixelRatio,1.5));
const labels=document.createElement('div');
labels.className='labels';labels.setAttribute('aria-hidden','true');view.append(labels);
let labelsById=new Map();
function renderLabels(){
  const bounds=[];
  for(const [id,el] of labelsById){
    const node=data.nodes[id], p=graph.graph2ScreenCoords(node.x,node.y,node.z);
    const width=el.offsetWidth||el.textContent.length*6, y=p.y+8;
    const valid=Number.isFinite(p.x)&&Number.isFinite(y)&&p.x>0&&p.x<innerWidth&&y>0&&y<innerHeight;
    const b=[p.x-width/2,y,p.x+width/2,y+14];
    const clash=bounds.some(a=>a[0]<b[2]&&a[2]>b[0]&&a[1]<b[3]&&a[3]>b[1]);
    el.hidden=!valid||clash;
    if(!el.hidden){bounds.push(b);el.style.transform='translate('+p.x+'px,'+y+'px) translateX(-50%)';}
  }
}
function recolor(){
  for(const node of data.nodes){
    const mesh=node.__threeObj;
    if(mesh?.material){
      mesh.material.color.setHex(colors[node.kind]).multiplyScalar(selected===null||neighborhood.has(node.id)?1:.16);
      mesh.scale.setScalar(node.r*params.size);
    }
  }
}
function select(id){
  selected=id;
  neighborhood=new Set(id===null?[]:[id]);
  if(id!==null)for(const l of data.links){
    const a=l.source.id??l.source,b=l.target.id??l.target;
    if(a===id)neighborhood.add(b);
    if(b===id)neighborhood.add(a);
  }
  graph.linkColor(link=>edgeColor(link));
  recolor();
  labels.replaceChildren();labelsById=new Map();
  const ids=id===null?data.nodes.filter(n=>n.label).map(n=>n.id):
    [id,...[...neighborhood].filter(n=>n!==id).sort((a,b)=>data.nodes[b].r-data.nodes[a].r).slice(0,24)];
  for(const n of ids){
    const el=document.createElement('span');el.textContent=data.nodes[n].name;
    if(n===id)el.className='chosen';
    labels.append(el);labelsById.set(n,el);
  }
  $('status').textContent=id===null?'545 nodes · 1,954 connections':data.nodes[id].name+' · '+(neighborhood.size-1)+' linked nodes';
}
function remember(){
  const p=graph.camera().position,t=graph.controls().target;
  positions=[{x:p.x,y:p.y,z:p.z},{x:t.x,y:t.y,z:t.z},selected];
}
function wide(){
  select(null);graph.cameraPosition({x:0,y:10,z:850*params.framing},{x:0,y:13,z:0},0);
}
function focus(id, preset=false){
  remember();select(id);
  const {x,y,z}=data.nodes[id], source=graph.camera().position.clone().sub(graph.controls().target).normalize();
  const distance=295*params.framing;
  if(preset)source.set(.08,.03,1).normalize();
  graph.cameraPosition({x:x+source.x*distance,y:y+source.y*distance,z:z+source.z*distance},
    {x,y,z},$('reduce').checked||preset?0:650);
}
function regenerate(){
  for(const node of data.nodes)node.__threeObj?.material?.dispose();
  data=fixture(params.spacing);graph.graphData({nodes:data.nodes,links:data.links});positions=null;wide();
}
$('wide').onclick=()=>{remember();wide();};
$('focused').onclick=()=>focus(data.focus,true);
$('restore').onclick=()=>{
  if(!positions)return;
  const [camera,target,id]=positions;positions=null;
  select(id);graph.cameraPosition(camera,target,0);
};
function list(){
  const q=$('search').value.trim().toLowerCase();
  $('nodes').replaceChildren(...data.nodes.filter(n=>n.name.toLowerCase().includes(q)).map(n=>{
    const button=document.createElement('button');button.textContent=n.name;
    button.onclick=()=>focus(n.id);return button;
  }));
}
$('search').oninput=list;
for(const [k,[min,max,initial,step]] of Object.entries(fields)){
  const label=document.createElement('label'), input=document.createElement('input'), value=document.createElement('span');
  input.type='range';Object.assign(input,{min,max,value:initial,step});
  value.textContent=initial;label.append(k,input,value);$('fields').append(label);
  input.oninput=()=>{params[k]=Number(input.value);value.textContent=input.value;};
  input.onchange=()=>{
    if(k==='spacing')regenerate();
    if(k==='size')recolor();
    if(k==='edges')graph.linkColor(link=>edgeColor(link));
    if(k==='light')directional.intensity=params.light;
    if(k==='framing')selected===null?wide():focus(selected,true);
  };
}
let labelFrame;
function paint(){
  renderLabels();
  labelFrame=requestAnimationFrame(paint);
}
document.addEventListener('visibilitychange',()=>{
 if(document.hidden){graph.pauseAnimation();cancelAnimationFrame(labelFrame);}
 else{graph.resumeAnimation();labelFrame=requestAnimationFrame(paint);}
});
window.addEventListener('resize',()=>graph.width(innerWidth).height(innerHeight));
regenerate();list();paint();
window.addEventListener("keydown",event=>{
 if(event.key.toLowerCase()==="h"&&!event.target.matches("input,textarea,select"))$("controls").hidden=!$("controls").hidden;
});
