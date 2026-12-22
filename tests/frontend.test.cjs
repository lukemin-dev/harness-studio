const test=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const html=fs.readFileSync(path.join(__dirname,'../harness/static/index.html'),'utf8');
function boot(run){
 const timers=[];
 const elements=new Map([...html.matchAll(/id="([^"]+)"/g)].map(m=>[m[1],{
  value:'',textContent:'',innerHTML:'',dataset:{},classList:{add(){},remove(){},toggle(){}},
  addEventListener(){},showModal(){this.open=true},reset(){},querySelector(){return {textContent:''}},
 }]));
 const fields={};for(const k of ['title','prompt','acceptance'])fields[k]={value:''};
 elements.get('task-form').elements=fields;
 const project={id:'p',name:'Example',config:{allowed:['a.xml'],commands:[],retries:1,timeout:600}};
 const state={projects:[project],tasks:[{id:'t',project_id:'p',title:'Find me',prompt:'hello',acceptance:'test',status:'todo'}],runs:[],system:{codex:true,claude:false,python:'3.12'},active:null,csrf:'test'};
 const context=vm.createContext({document:{hidden:false,getElementById(id){assert.ok(elements.has(id),`missing HTML id ${id}`);return elements.get(id)},querySelectorAll(){return []},addEventListener(){}},
  fetch:async url=>({ok:true,json:async()=>url.startsWith('/api/runs/')?run:state}),setTimeout(fn,ms){timers.push(ms);return timers.length},clearTimeout(){},setInterval(){},confirm:()=>true,console,Date});
 vm.runInContext(fs.readFileSync(path.join(__dirname,'../harness/static/app.js'),'utf8'),context);
 return {elements,context,state,timers};
}
test('task search and status filters affect the rendered board',async()=>{
 const {elements:e,context:c}=boot();await vm.runInContext('refresh()',c);
 assert.match(e.get('task-board').innerHTML,/Find me/);
 e.get('task-search').value='missing';vm.runInContext('render()',c);
 assert.doesNotMatch(e.get('task-board').innerHTML,/Find me/);
 e.get('task-search').value='';e.get('status-filter').value='failed';vm.runInContext('render()',c);
 assert.doesNotMatch(e.get('task-board').innerHTML,/Find me/);
 e.get('reset-filters').onclick();assert.match(e.get('task-board').innerHTML,/Find me/);
});
test('templates preserve scope restrictions and update counters',()=>{
 const {elements:e}=boot();e.get('task-template').value='audit';e.get('task-target').value='a.xml';
 e.get('apply-template').onclick();
 assert.match(e.get('task-form').elements.prompt.value,/다른 DB용 SQL은 바꾸지 마세요/);
 assert.match(e.get('task-form').elements.prompt.value,/소스는 수정하지/);
 assert.match(e.get('task-lengths').textContent,/12000/);
});
test('HTML escapes task content and displays acceptance',async()=>{
 const {elements:e,context:c,state}=boot();state.tasks[0].title='<script>bad</script>';
 await vm.runInContext('refresh()',c);
 assert.doesNotMatch(e.get('task-board').innerHTML,/<script>/);
 assert.match(e.get('task-board').innerHTML,/&lt;script&gt;/);
 assert.match(e.get('task-board').innerHTML,/test/);
});
test('an open run shows every step and refreshes faster than the board',async()=>{
 const run={id:'r',task_id:'t',mode:'demo',attempt:0,status:'running',stage:'tests',summary:'',events:[{seq:1,kind:'worker',message:'edit',created:'2026-01-01T00:00:00Z'}]};
 const {elements:e,context:c,timers}=boot(run);await vm.runInContext('refresh()',c);await vm.runInContext("showRun('r')",c);
 const step=name=>e.get('run-stages').innerHTML.match(new RegExp(`class="stage ([a-z]*)">${name}<`))[1];
 assert.deepEqual(['경로 확인','Codex 수정','자동 검사','독립 검수'].map(step),['done','done','current','']);
 assert.match(e.get('run-output').textContent,/Codex 수정\nedit/);
 assert.doesNotMatch(e.get('run-meta').innerHTML,/시도 0/);
 assert.ok(timers.at(-1)<=500);
 const count=timers.length;Object.assign(run,{status:'demo_done',stage:'demo_done',events:[]});await vm.runInContext('updateRun()',c);
 assert.deepEqual(['경로 확인','Codex 수정','자동 검사','독립 검수'].map(step),['done','done','done','done']);
 assert.equal(timers.length,count);
 Object.assign(run,{status:'reviewed',stage:'reviewed'});await vm.runInContext('updateRun()',c);
 assert.equal(step('자동 검사'),'');
});
test('the sample button comes before the empty numbers and board',()=>{
 assert.ok(html.indexOf('id="demo-create"')<html.indexOf('class="stats"'));
});
test('cards and runs name the AI that edits and the AI that reviews',async()=>{
 const run={id:'r',task_id:'t',mode:'claude/codex',attempt:1,status:'running',stage:'worker',summary:'',events:[{seq:1,kind:'worker',message:'edit',created:'2026-01-01T00:00:00Z'}]};
 const {elements:e,context:c,state}=boot(run);
 const button=()=>e.get('task-board').innerHTML.match(/data-start="t" (disabled)? ?title="([^"]*)">([^<]*)</).slice(1);
 await vm.runInContext('refresh()',c);assert.deepEqual(button(),[undefined,'Codex','Codex 실행']);
 Object.assign(state.projects[0].config,{editor:'codex',reviewer:'claude'});vm.runInContext('render()',c);
 assert.deepEqual(button(),['disabled','Claude 설치 필요','Codex·Claude 실행']);
 state.system.claude=true;vm.runInContext('render()',c);
 assert.deepEqual(button(),[undefined,'Codex 수정 · Claude 검수','Codex·Claude 실행']);
 await vm.runInContext("showRun('r')",c); // the run keeps its own roles, not the project's
 assert.match(e.get('run-meta').innerHTML,/Claude 수정 · Codex 검수 · 시도 1/);
 assert.match(e.get('run-stages').innerHTML,/Claude 수정/);assert.match(e.get('run-output').textContent,/Claude 수정\nedit/);
 run.mode='codex';await vm.runInContext('updateRun()',c);assert.match(e.get('run-stages').innerHTML,/Codex 수정/);
});
