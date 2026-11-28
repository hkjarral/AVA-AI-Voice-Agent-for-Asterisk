const fs=require('node:fs');
const path=require('node:path');
const {execFileSync}=require('node:child_process');
const {auditTooltips}=require('./tooltip-audit.cjs');
const root=path.resolve(__dirname,'..');
function files(dir){return fs.readdirSync(dir,{withFileTypes:true}).flatMap(e=>e.isDirectory()?files(path.join(dir,e.name)):e.name.endsWith('.tsx')&&!/\.(test|spec)\.tsx$/.test(e.name)?[path.join(dir,e.name)]:[]);}
const baselinePath=path.join(root,'tooltip-baseline.json');
const write=process.argv.includes('--baseline-from-head');
const entries={};const missing=[];
const baseline=write?{}:JSON.parse(fs.readFileSync(baselinePath,'utf8')).entries;
for(const file of files(path.join(root,'src'))){
 const relative=path.relative(root,file);let source;
 if(write){try{source=execFileSync('git',['show',`HEAD:admin_ui/frontend/${relative}`],{cwd:root,encoding:'utf8',stdio:['ignore','pipe','ignore']});}catch{continue;}}
 else source=fs.readFileSync(file,'utf8');
 const counts={};for(const failure of auditTooltips(source,relative)){
  const key=`${relative}:${failure.key}`;counts[key]=(counts[key]||0)+1;
  if(!write && counts[key]>(baseline[key]||0))missing.push(`${relative}:${failure.line}: ${failure.kind} requires HelpTooltip text`);
 }
 Object.assign(entries,counts);
}
if(write){fs.writeFileSync(baselinePath,JSON.stringify({source:'Existing fields before shell alignment; remove entries as each page gains help.',entries},null,2)+'\n');}
else if(missing.length){process.stderr.write(missing.join('\n')+'\n');process.exitCode=1;}
