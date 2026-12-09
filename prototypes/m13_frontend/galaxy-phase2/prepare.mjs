// Run from galaxy-phase1 after npm ci. Reuse its locked toolchain and renderer.
import {readFile,mkdir,copyFile} from 'node:fs/promises';
import {build} from '../galaxy-phase1/node_modules/esbuild/lib/main.js';
const prefix='../galaxy-phase2/';
const options={bundle:true,format:'esm',platform:'browser',minify:true,legalComments:'inline'};
await mkdir(prefix+'vendor',{recursive:true});
await build({...options,outfile:prefix+'vendor/home.mjs',stdin:{
  contents:(await readFile('lab.mjs','utf8'))+'\n'+(await readFile(prefix+'overlay.mjs','utf8')),
  resolveDir:process.cwd(),sourcefile:'phase1-with-home-adapter.mjs',loader:'js'
}});
await copyFile('THIRD_PARTY_NOTICES.txt',prefix+'vendor/THIRD_PARTY_NOTICES.txt');
