const test=require('node:test');
const assert=require('node:assert/strict');
const React=require('react');
const {act,create}=require('react-test-renderer');
const load=require('./helpers/load.cjs');
const course={platform:'xuexitong',course_id:'11:22:33',title:'测试课',progress_percent:null};
const courseId=course.course_id;
const state=(value,extra={})=>({state:value,run_id:value==='idle'?null:'run-1',course_id:courseId,
 task_mode:'quiz',chapter_title:'第一章',stats:{quizzes_done:2},message:'',...extra});
const btn=(view,text)=>view.root.findAllByType('button').find(button=>button.props.children===text);
const output=view=>JSON.stringify(view.toJSON());
const click=async(view,text)=>{await act(async()=>{btn(view,text).props.onClick();});};

async function withPanel(mocks,run,props={}){
 const {XuexitongQuizRunPanel:Panel}=load('components/XuexitongQuizRunPanel.tsx',{'../bridge':{
  friendlyBridgeError:e=>e.message||e,xuexitongAutomationLogs:async()=>({entries:[],run_id:'run-1'}),
  xuexitongBrowserStatus:async()=>({running:true,port:9333,browser:'Edge'}),
  xuexitongBrowserLaunch:async()=>({running:true,port:9333,browser:'Edge'}),
  xuexitongBrowserLoginCheck:async()=>({logged_in:true}),...mocks,
 }});
 let view;
 try{
  await act(async()=>{view=create(React.createElement(Panel,{courseId,desktop:true,...props}));});
  await run(view);
 }finally{if(view)await act(async()=>view.unmount());}
}

test('quiz mode skips media presets, and start and controls address the browser engine',async()=>{
 let current=state('idle'); const operations=[]; const controls=[];
 const {XuexitongQuizRunPanel:Panel}=load('components/XuexitongQuizRunPanel.tsx',{'../bridge':{
  request:async args=>{
   operations.push(args.operation);
   if(args.operation==='xuexitong.settings.get')return {playback_speed:1,concurrency:2};
   if(args.operation==='xuexitong.heartbeat.status')return {course_key:courseId,running:false,run_id:'',tasks:[],heartbeats:{sent:0,server_confirmed:0}};
   if(args.operation==='xuexitong.heartbeat.logs')return {events:[]};
   throw Error('Unexpected '+args.operation);
  },
  friendlyBridgeError:e=>e.message||e,
  xuexitongAutomationStatus:async()=>current,
  xuexitongAutomationLogs:async()=>({run_id:'run-1',entries:[{at:'now',message:'浏览器已连接'}]}),
  xuexitongAutomationStart:async args=>{
   assert.deepEqual(args,{course_id:courseId,options:{task_mode:'quiz',quiz_mode:'assist',auto_video:false,auto_document:false,
     concurrency:2,skip_completed:true,verify_after_run:true}});
   current=state('running');return {run_id:'run-1'};
  },
  xuexitongAutomationControl:async (action,id)=>{
   controls.push([action,id]);current=state({pause:'paused',resume:'running',stop:'done'}[action]);
  },
  xuexitongBrowserStatus:async()=>({running:true,port:9333,browser:'Edge'}),
  xuexitongBrowserLaunch:async()=>({running:true,port:9333,browser:'Edge'}),
  xuexitongBrowserLoginCheck:async()=>({logged_in:true}),
 }});
 let view;
 try{
  await act(async()=>{view=create(React.createElement(Panel,{courseId,desktop:true}));});
  assert.doesNotMatch(output(view),/首包申报|本地已申报/);
  const before=operations.filter(x=>x.startsWith('xuexitong.settings.')).length;
  await click(view,'开始');
  assert.equal(operations.filter(x=>x.startsWith('xuexitong.settings.')).length,before);
  assert.ok(!operations.includes('xuexitong.heartbeat.start'));
  assert.match(output(view),/运行中/);assert.match(output(view),/浏览器已连接/);
  await click(view,'暂停');assert.match(output(view),/已暂停/);
  await click(view,'继续');await click(view,'停止');assert.match(output(view),/已结束/);
  assert.deepEqual(controls,[['pause','run-1'],['resume','run-1'],['stop','run-1']]);
 }finally{if(view)await act(async()=>view.unmount());}
});

test('a different course or mode cannot be controlled by quiz buttons',async()=>{
 let current=state('running',{course_id:'1:2:3'});let commands=0;
 await withPanel({xuexitongAutomationStatus:async()=>current,
  xuexitongAutomationControl:async()=>{commands++;},xuexitongAutomationStart:async()=>{commands++;}},async view=>{
   assert.match(output(view),/自动化已被占用/);assert.doesNotMatch(output(view),/第一章/);
   for(const label of ['开始','暂停','继续','停止']){
    assert.equal(btn(view,label).props.disabled,true);await click(view,label);
   }
   current=state('running',{task_mode:'document'});
   await click(view,'刷新');assert.equal(btn(view,'停止').props.disabled,true);
   assert.equal(commands,0);
 });
});


test('quiz start refuses to run until the app browser is logged in',async()=>{
 let started=0;
 await withPanel({xuexitongAutomationStatus:async()=>state('idle'),
  xuexitongBrowserStatus:async()=>({running:false,port:9333,browser:'Edge'}),
  xuexitongBrowserLaunch:async()=>({running:true,port:9333,browser:'Edge'}),
  xuexitongBrowserLoginCheck:async()=>({logged_in:false}),
  xuexitongAutomationStart:async()=>{started++;return {run_id:'run-1'};},
 },async view=>{
  await click(view,'开始');
  for(let i=0;i<10&&started===0;i++){await act(async()=>{await new Promise(r=>setTimeout(r,5));});}
  assert.equal(started,0);
  assert.match(output(view),/还没有登录某平台/);
 },{pollAttempts:2,pollMs:0});
});

test('failed startup remains visible and unrelated logs are not shown',async()=>{
 let current=state('idle');let code='XUEXITONG_AI_DISABLED';
 await withPanel({xuexitongAutomationStatus:async()=>current,
  xuexitongBrowserStatus:async()=>({running:true,port:9333,browser:'Edge'}),
  xuexitongBrowserLoginCheck:async()=>({logged_in:true}),
  xuexitongAutomationStart:async()=>{throw Error(code);},
  xuexitongAutomationLogs:async()=>({run_id:'wrong-run',entries:[{at:'now',message:'另一个运行的日志'}]}),
 },async view=>{
  await click(view,'开始');assert.match(output(view),/XUEXITONG_AI_DISABLED/);
  current=state('error',{error:'XUEXITONG_NOT_LOGGED_IN'});
  await click(view,'刷新');assert.match(output(view),/运行失败/);assert.match(output(view),/XUEXITONG_NOT_LOGGED_IN/);
  assert.doesNotMatch(output(view),/另一个运行的日志/);
 });
});

test('automation panel offers assist save and explicit submit modes',()=>{
 const fs=require('node:fs');
 const path=require('node:path');
 const panel=fs.readFileSync(path.join(__dirname,'../src/components/XuexitongAutomationPanel.tsx'),'utf8');
 assert.match(panel,/<option value="assist">仅填答案（暂时保存）<\/option>/);
 assert.match(panel,/<option value="auto">填写并提交<\/option>/);
 assert.match(panel,/quiz_mode:quizMode/);
 assert.doesNotMatch(panel,/taskMode==="quiz"&&quizMode==="off"\?"assist"/,
   '关闭答题模式 must not silently become assist');
});
