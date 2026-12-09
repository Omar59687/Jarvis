import test from 'node:test';
import assert from 'node:assert/strict';
import {fixture} from './fixture.mjs';

test('fixed seed, exact counts, unique valid links and reachable nodes',()=>{
 const g=fixture();
 assert.deepEqual(g,fixture());
 assert.equal(g.nodes.length,545);
 assert.equal(g.links.length,1954);
 assert.ok(g.nodes.every(n=>[n.x,n.y,n.z,n.r].every(Number.isFinite)));
 assert.ok(new Set(g.nodes.map(n=>n.z)).size>500);
 assert.equal(g.nodes[g.focus].name,'AI Workshop');
 const pairs=new Set(), adj=g.nodes.map(()=>[]);
 for(const {source:a,target:b} of g.links){
   assert.ok(g.nodes[a]&&g.nodes[b]&&a!==b);
   pairs.add([a,b].sort((x,y)=>x-y).join(':'));
   adj[a].push(b);adj[b].push(a);
 }
 assert.equal(pairs.size,1954);
 const visited=new Set([0]);
 for(const id of visited) for(const neighbor of adj[id]) visited.add(neighbor);
 assert.equal(visited.size,545);
});
