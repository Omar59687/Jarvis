import {test} from 'node:test';
import assert from 'node:assert/strict';
import {tasks,fresh,filterTasks,move,invalidate,verifiedCount,statusOf} from './model.mjs';
const task=id=>tasks.find(t=>t.id===id);
test('verified completion requires current evidence and remains independent of approval',()=>{
 const state=fresh();
 state.approved=true;
 assert.equal(move(task('105'),'verified',state),false);
 assert.equal(move(task('102'),'verified',state),false);
 assert.equal(move(task('103'),'verified',state),true);
 assert.equal(verifiedCount(tasks,state),3);
 invalidate(task('103'),state);
 assert.equal(statusOf(task('103'),state),'review');
 assert.equal(verifiedCount(tasks,state),2);
 assert.equal(state.approved,true);
});
test('milestone, blocker and localized search compose',()=>{
 const state=fresh();
 state.milestone='pilot';
 assert.equal(filterTasks(state).length,4);
 state.blocked=true;
 assert.deepEqual(filterTasks(state).map(t=>t.id),['102']);
 state.search='نشر';
 assert.deepEqual(filterTasks(state).map(t=>t.id),['102']);
});
