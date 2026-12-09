const test=require('node:test');
const assert=require('node:assert/strict');
const React=require('react');
const {act,create}=require('react-test-renderer');
const load=require('./helpers/load.cjs');

const courseA='10:20:30';
const courseB='40:50:60';
const course=id=>({platform:'xuexitong',course_id:id,title:'课程 '+id,progress_percent:null});
const counter=pending=>({source:'course_counter',pending,errors:0,truncated:false});
const chapters=(pending,checked_chapters,pending_chapters,errors=0)=>({
  source:'chapter_scan',pending,checked_chapters,pending_chapters,errors,truncated:true,
});
const deferred=()=>{
  let resolve;
  const promise=new Promise(next=>{resolve=next;});
  return {promise,resolve};
};
const text=node=>typeof node==='string'||typeof node==='number'?String(node):node.children.map(text).join('');

async function panel(t,pendingHandler,{desktop=true,courseId=courseA,setInterval=()=>1}={}){
  const oldWindow=global.window;
  global.window={setInterval,clearInterval:()=>{}};
  const calls=[];
  const {XuexitongHeartbeatPanel}=load('components/XuexitongHeartbeatPanel.tsx',{
    '../bridge':{
      friendlyBridgeError:error=>error.message,
      request:async message=>{
        calls.push(message);
        const {operation,course_id}=message;
        if(operation==='xuexitong.course.pending')return pendingHandler(course_id);
        if(operation==='xuexitong.heartbeat.status')return {
          ok:true,running:false,paused:false,run_id:'',course_key:course_id,task_count:0,tasks:[],
          config:{speed:1,jobs:2,instant_complete:false,randomize_interval:false},
          queue:{total_chapters:3,active_chapters:0,paused_chapters:0,queued_chapters:3,pending_tasks:7,running_tasks:0},
          heartbeats:{sent:0,server_confirmed:0},queue_controls:{pause:false,resume:false,stop:false}
        };
        if(operation==='xuexitong.heartbeat.logs')return {ok:true,events:[]};
        if(operation==='xuexitong.settings.get')return {playback_speed:1,concurrency:2};
        throw Error('Unexpected operation '+operation);
      }
    }
  });
  const element=id=>React.createElement(XuexitongHeartbeatPanel,{course:course(id),desktop});
  let view;
  await act(async()=>{view=create(element(courseId));});
  t.after(async()=>{
    await act(async()=>view.unmount());
    if(oldWindow===undefined)delete global.window;else global.window=oldWindow;
  });
  const card=()=>view.root.findByProps({className:'sf-xxt-pending-overview'});
  const cardCount=()=>text(card().findByProps({className:'sf-xxt-pending-count'}));
  const cardButton=()=>card().findByType('button');
  return {calls,view,card,cardCount,cardButton,
    pendingCalls:()=>calls.filter(call=>call.operation==='xuexitong.course.pending').map(call=>call.course_id),
    refresh:()=>act(async()=>cardButton().props.onClick()),
    switchTo:id=>act(async()=>view.update(element(id))),
  };
}

test('automatically reads the official count for the current desktop course, independently of local polling',async t=>{
  let tick;
  const initial=deferred();
  const p=await panel(t,()=>initial.promise,{setInterval:fn=>{tick=fn;return 1;}});
  assert.deepEqual(p.pendingCalls(),[courseA]);
  assert.equal(p.cardCount(),'—');
  assert.match(text(p.card()),/正在读取/);
  assert.equal(p.cardButton().props.disabled,true);
  const grid=p.view.root.findByProps({className:'sf-stat-grid'});
  assert.equal(grid.findAllByType('dd').length,3);
  assert.match(text(grid),/排队任务7/);
  await act(async()=>{tick();});
  assert.equal(p.calls.filter(call=>call.operation==='xuexitong.heartbeat.status').length,2);
  assert.deepEqual(p.pendingCalls(),[courseA]);
  await act(async()=>initial.resolve(counter(20)));
  assert.equal(p.cardCount(),'20 个');
  assert.match(text(p.card()),/平台统计/);
  assert.doesNotMatch(text(p.card()),/已检查|待核实/);
  assert.ok(p.card().findByType('time').props.dateTime);
  assert.deepEqual(new Set(p.calls.map(call=>call.operation)),new Set([
    'xuexitong.heartbeat.status','xuexitong.heartbeat.logs','xuexitong.settings.get','xuexitong.course.pending',
  ]));
});

test('renders official zero, then guards against failed refresh and malformed zero before retry succeeds',async t=>{
  const next=deferred();
  let response=counter(0);
  const p=await panel(t,()=>response);
  assert.equal(p.cardCount(),'0 个');
  response={pending:0};
  await p.refresh();
  assert.equal(p.cardCount(),'—');
  assert.match(text(p.card()),/暂未核实/);
  response=next.promise;
  await p.refresh();
  assert.equal(p.cardCount(),'—');
  await p.refresh();
  assert.equal(p.pendingCalls().length,3,'an outstanding scan must not be duplicated');
  await act(async()=>next.resolve(null));
  assert.equal(p.cardCount(),'—');
  assert.equal(p.cardButton().props.disabled,false);
  response={...counter(19),truncated:true};
  await p.refresh();
  assert.equal(p.cardCount(),'—','contradictory counter must not be used as a total or lower bound');
  response=counter(5);
  await p.refresh();
  assert.equal(p.cardCount(),'5 个');
});

test('chapter probes are lower bounds; incomplete zero and failed reads stay unknown',async t=>{
  let response=chapters(23,2,4,1);
  const p=await panel(t,()=>{
    if(response instanceof Error)throw response;
    return response;
  });
  assert.equal(p.cardCount(),'至少 23 个');
  assert.ok(text(p.card()).includes("2 / 4 个待学习章节"));
  assert.match(text(p.card()),/1 个章节读取失败/);
  response=chapters(0,0,2,2);
  await p.refresh();
  assert.equal(p.cardCount(),'—');
  assert.match(text(p.card()),/无法确认剩余任务点总数/);
  response={pending:0,checked_chapters:1,pending_chapters:1,errors:0,truncated:false};
  await p.refresh();
  assert.equal(p.cardCount(),'—','legacy chapter scan cannot establish official zero');
  response=new Error('连接失败');
  await p.refresh();
  assert.equal(p.cardCount(),'—');
  assert.match(text(p.card()),/连接失败，可刷新重试/);
  assert.equal(p.card().findAllByType('time').length,0,'failed refresh must not display an old snapshot');
});

test("A to B to A ignores old results and only shows the new visit’s count",async t=>{
  const firstA=deferred();
  const visitB=deferred();
  let seenA=false;
  const p=await panel(t,id=>{
    if(id===courseB)return visitB.promise;
    if(!seenA){seenA=true;return firstA.promise;}
    return counter(4);
  });
  await p.switchTo(courseB);
  assert.equal(p.cardCount(),'—');
  await p.switchTo(courseA);
  assert.deepEqual(p.pendingCalls(),[courseA,courseB,courseA]);
  assert.equal(p.cardCount(),'4 个');
  await act(async()=>{visitB.resolve(counter(22));firstA.resolve(counter(33));});
  assert.equal(p.cardCount(),'4 个');
});

test('an aged snapshot is labeled stale without starting another platform scan',async t=>{
  const oldSetTimeout=global.setTimeout;
  const oldClearTimeout=global.clearTimeout;
  const handle=Symbol();
  let markStale;
  global.setTimeout=(callback,ms,...args)=>{
    if(ms>=290000&&ms<=300000){markStale=callback;return handle;}
    return oldSetTimeout(callback,ms,...args);
  };
  global.clearTimeout=id=>{if(id!==handle)oldClearTimeout(id);};
  t.after(()=>{global.setTimeout=oldSetTimeout;global.clearTimeout=oldClearTimeout;});
  const p=await panel(t,()=>counter(8));
  assert.equal(typeof markStale,'function');
  await act(async()=>markStale());
  assert.match(text(p.card()),/结果可能已过期/);
  assert.equal(p.cardCount(),'8 个');
  assert.deepEqual(p.pendingCalls(),[courseA]);
});

test('manual chapter probe uses the same exact, lower-bound and unknown semantics',async t=>{
  let response={...counter(0),checked_chapters:0,pending_chapters:null,tasks:[]};
  const {XuexitongCourseDetailPanel}=load('components/XuexitongPanels.tsx',{
    '../bridge':{
      request:async message=>{
        if(message.operation==='xuexitong.chapters.list')return [];
        assert.equal(message.operation,'xuexitong.course.pending');
        assert.equal(message.course_id,courseA);
        if(response instanceof Error)throw response;
        return response;
      },
      friendlyBridgeError:error=>error.message
    }
  });
  let view;
  await act(async()=>{view=create(React.createElement(XuexitongCourseDetailPanel,{course:course(courseA),desktop:true}));});
  t.after(async()=>{await act(async()=>view.unmount());});
  const probe=()=>act(async()=>view.root.findAllByType('button')
    .find(button=>button.props['aria-label']==='探测未完成任务点').props.onClick());
  const card=()=>view.root.findByProps({className:'sf-xxt-pending'});
  await probe();
  assert.match(text(card()),/平台剩余 0 个任务点/);
  assert.doesNotMatch(text(card()),/已检查/);
  response={...chapters(23,1,1),tasks:[null,{id:'a',type:'document',title:'安全阅读'}]};
  await probe();
  assert.match(text(card()),/已确认至少 23 个未完成任务点/);
  assert.match(text(card()),/安全阅读/);
  response=chapters(0,0,0);
  await probe();
  assert.match(text(card()),/剩余任务点总数未知/);
  response=new Error('连接失败');
  await probe();
  assert.equal(view.root.findAllByProps({className:'sf-xxt-pending'}).length,0);
  assert.match(text(view.root.findByProps({role:'alert'})),/连接失败/);
});

test('browser preview neither fetches nor exposes enabled pending refresh',async t=>{
  const p=await panel(t,()=>{throw Error('must not read');},{desktop:false});
  assert.deepEqual(p.calls,[]);
  assert.equal(p.cardCount(),'—');
  assert.match(text(p.card()),/仅桌面端可读取/);
  assert.equal(p.cardButton().props.disabled,true);
});
