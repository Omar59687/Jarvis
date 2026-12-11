import {test} from 'node:test';
import assert from 'node:assert/strict';
import {sessions,mentions,replyFor,freshSession,readState} from './fixtures.mjs';
test('restoration accepts known active session and carries isolated saved drafts',()=>{
 const state={active:'index',threads:{index:{...freshSession(),draft:'continue',scroll:42}}};
 assert.deepEqual(readState(JSON.stringify(state)),state);
 assert.equal(readState('{"active":"unknown","threads":{}}').active,'atlas');
 assert.notEqual(freshSession().messages,freshSession().messages);
});
test('references and evidence replies follow selected session and mode',()=>{
 for(const s of sessions){
   assert.ok(mentions(s)['@'].includes(s.file));
   assert.ok(mentions(s)['$'].includes(s.skill));
   assert.match(replyFor(1,s),new RegExp(s.commit));
   assert.ok(!replyFor(0,s).includes(s.commit));
 }
});
