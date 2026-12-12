import assert from 'node:assert/strict';
import {test} from 'node:test';
import {resolveThreadDetailsCardLayout} from './details-layout.mjs';
import {renderFixtureMarkdown} from './conversation-fixture.mjs';

test('upstream card fit uses the narrower width and rejects insufficient height',()=>{
 const base={container:{width:1000,height:700},width:280,lane:{padding:24,minChatWidth:440},frame:null};
 assert.deepEqual(resolveThreadDetailsCardLayout(base),{x:708,right:12,width:280,y:12,height:676});
 assert.equal(resolveThreadDetailsCardLayout({...base,narrowestWidth:600}),null);
 assert.equal(resolveThreadDetailsCardLayout({...base,container:{width:1000,height:175}}),null);
});

test('fixture markup supports headings, emphasis, lists and escaped code and text',()=>{
 const html=renderFixtureMarkdown('## Review\n- **Ready**\n- `<fixture>`\n```\n<script>\n```',s=>s.replaceAll('<','&lt;').replaceAll('>','&gt;'));
 assert.equal(html,'<h2>Review</h2><ul><li><strong>Ready</strong></li><li><code>&lt;fixture&gt;</code></li></ul><pre>&lt;script&gt;</pre>');
});
