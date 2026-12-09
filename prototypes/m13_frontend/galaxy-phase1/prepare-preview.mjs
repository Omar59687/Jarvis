import {build} from 'esbuild';
import {mkdir, readFile, writeFile, readdir} from 'node:fs/promises';

await mkdir('vendor',{recursive:true});
const result=await build({entryPoints:['lab.mjs'],outfile:'vendor/preview.mjs',
  bundle:true,format:'esm',platform:'browser',minify:true,metafile:true,legalComments:'inline'});
const packages=new Set();
for(const input of Object.keys(result.metafile.inputs)){
  const part=input.split('node_modules/').at(-1);
  if(part!==input) packages.add(part.startsWith('@')?part.split('/').slice(0,2).join('/'):part.split('/')[0]);
}
let notices='Jarvis Galaxy preview · bundled dependency notices\n';
for(const name of [...packages].sort()){
  const path='node_modules/'+name;
  const meta=JSON.parse(await readFile(path+'/package.json','utf8'));
  const files=(await readdir(path)).filter(f=>/^(licen[cs]e|copying|notice)(\.|$)/i.test(f));
  if(!files.length) throw new Error('Missing license text for '+name);
  notices+='\n--- '+name+'@'+meta.version+' ('+JSON.stringify(meta.license)+') ---\n';
  for(const file of files)notices+=await readFile(path+'/'+file,'utf8')+'\n';
}
await writeFile('vendor/THIRD_PARTY_NOTICES.txt',notices);
