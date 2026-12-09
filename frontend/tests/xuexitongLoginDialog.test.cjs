const test=require("node:test");
const assert=require("node:assert/strict");
const React=require("react");
const {create,act}=require("react-test-renderer");
const load=require("./helpers/load.cjs");

const open="studyflow_official_login_open";
const poll="studyflow_official_login_poll";
const cancel="studyflow_official_login_cancel";
const bridge="bridge_request";
const accountRead="xuexitong.session.account";
const configure="xuexitong.session.configure";
const clear="xuexitong.session.clear";
const a="native-attempt-a",b="native-attempt-b";
const account={connected:false,remembered:false,uid:"",phone:"",display_name:"",avatar_url:""};
const signedIn=uid=>({...account,connected:true,uid,display_name:uid});
const opened=attempt_id=>({attempt_id});
const pending={state:"pending"};
const confirmed=account=>({state:"confirmed",account});
const defer=()=>{let resolve;const promise=new Promise(done=>{resolve=done;});return {promise,resolve};};
const text=node=>(node.children??[]).map(item=>typeof item==="string"?item:text(item)).join("");

async function withLogin(route,run,{desktop=true,panel=false}={}){
  const previous=[global.window,global.document,global.HTMLElement];
  const timers=new Map(),changes=[],requests=[];
  let serial=0,view;
  global.HTMLElement=class HTMLElement{};
  global.document={activeElement:null,body:{style:{overflow:""}}};
  global.window={
    ...(desktop?{__TAURI_INTERNALS__:{}}:{}),
    requestAnimationFrame:()=>0,cancelAnimationFrame:()=>{},
    addEventListener:()=>{},removeEventListener:()=>{},
    setTimeout:(fn,delay)=>{assert.equal(delay,2000);timers.set(++serial,fn);return serial;},
    clearTimeout:id=>timers.delete(id)
  };
  const mocks={
    "react-dom":{createPortal:node=>node},
    "@tauri-apps/api/core":{invoke:async(command,args)=>{
      if(command===bridge){
        const {id,version,...body}=args.request;
        assert.equal(version,1);
        requests.push([bridge,body]);
        return {id,ok:true,data:await route(command,body)};
      }
      requests.push([command,args]);
      if(command===cancel)return;
      return route(command,args);
    }}
  };
  const Component=panel?load("components/XuexitongPanels.tsx",mocks).XuexitongLoginPanel
    :load("components/AccountDialog.tsx",mocks).AccountDialog;
  let props={open:true,dark:false,desktop,account,onClose:()=>{},onChanged:next=>changes.push(next),
    onConnected:()=>changes.push("connected")};
  const render=()=>React.createElement(Component,props);
  const update=patch=>act(async()=>{props={...props,...patch};view.update(render());});
  const button=label=>view.root.findAllByType("button").find(item=>text(item)===label||item.props["aria-label"]===label);
  const click=label=>act(async()=>{
    const node=button(label);assert.ok(node,label);assert.ok(!node.props.disabled,label);node.props.onClick();
  });
  const tick=()=>act(async()=>{
    assert.equal(timers.size,1);
    const [[id,callback]]=timers;
    timers.delete(id);
    callback();
  });
  const unmount=()=>act(async()=>{view.unmount();view=null;});
  try{
    await act(async()=>{view=create(render());});
    await run({requests,changes,timers,update,view,button,click,tick,unmount});
  }finally{
    if(view)await unmount();
    [global.window,global.document,global.HTMLElement]=previous;
  }
}

const hasStatus=(view,message)=>view.root.findAllByProps({role:"status"}).some(item=>text(item).includes(message));
const unexpected=(command,args)=>assert.fail("Unexpected invocation "+command+" "+JSON.stringify(args));

test("official login is click-only, polls at two seconds and cancels the live native attempt",async()=>{
  await withLogin((command,args)=>{
    if(command===open)return opened(a);
    if(command===poll)return pending;
    return unexpected(command,args);
  },async({requests,view,button,click,tick,timers})=>{
    assert.deepEqual(requests,[]);
    assert.ok(button("打开官方登录"));
    assert.equal(view.root.findAllByType("input").length,0);
    assert.equal(view.root.findAllByType("img").length,0);
    assert.ok(hasStatus(view,"使用扫码或手机号登录"));
    await click("打开官方登录");
    assert.deepEqual(requests,[[open,undefined]]);
    assert.equal(button("打开官方登录").props.disabled,true);
    assert.ok(hasStatus(view,"请在官方窗口内完成登录"));
    await tick();
    await tick();
    await click("取消登录");
    assert.deepEqual(requests,[[open,undefined],[poll,{attemptId:a}],[poll,{attemptId:a}],[cancel,{attemptId:a}]]);
    assert.equal(timers.size,0);
    assert.equal(button("打开官方登录").props.disabled,false);
  });
});

test("a late open is canceled after a tab switch without affecting a newer native attempt",async()=>{
  const older=defer();
  let opens=0;
  await withLogin((command,args)=>{
    if(command===open)return ++opens===1?older.promise:opened(b);
    if(command===poll)return {state:"closed"};
    return unexpected(command,args);
  },async({requests,view,button,click,tick,timers})=>{
    await click("打开官方登录");
    await click("导入 Cookie");
    await click("官方登录");
    assert.equal(opens,1);
    await click("打开官方登录");
    await act(async()=>older.resolve(opened(a)));
    await tick();
    assert.deepEqual(requests,[[open,undefined],[open,undefined],[cancel,{attemptId:a}],[poll,{attemptId:b}]]);
    assert.ok(hasStatus(view,"本次登录已结束"));
    assert.equal(button("打开官方登录").props.disabled,false);
    assert.equal(timers.size,0);
  });
});

test("closing, switching, ownership changes and unmount all suppress an in-flight poll result",async()=>{
  for(const leave of [h=>h.click("关闭账号窗口"),h=>h.update({open:false}),h=>h.click("导入 Cookie"),
    h=>h.update({account:signedIn("new-owner")}),h=>h.unmount()]){
    const inFlight=defer();
    await withLogin((command,args)=>{
      if(command===open)return opened(a);
      if(command===poll)return inFlight.promise;
      return unexpected(command,args);
    },async h=>{
      await h.click("打开官方登录");
      await h.tick();
      assert.equal(h.timers.size,0,"no timer while the IPC poll is in flight");
      await leave(h);
      await act(async()=>inFlight.resolve(confirmed(signedIn("stale"))));
      assert.deepEqual(h.changes,[]);
      assert.equal(h.timers.size,0);
      assert.deepEqual(h.requests,[[open,undefined],[poll,{attemptId:a}],[cancel,{attemptId:a}]]);
    });
  }
});

test("confirming publishes only to the latest account callback and does not cancel a completed attempt",async()=>{
  for(const returned of [signedIn("current"),undefined]){
    const inFlight=defer(),current=[];
    await withLogin((command,args)=>{
      if(command===open)return opened(a);
      if(command===poll)return inFlight.promise;
      return unexpected(command,args);
    },async({requests,changes,timers,click,tick,update,view})=>{
      await click("打开官方登录");
      await tick();
      await update({onChanged:next=>current.push(next)});
      await act(async()=>inFlight.resolve(confirmed(returned)));
      assert.deepEqual(changes,[]);
      assert.deepEqual(current,[returned??null]);
      assert.ok(hasStatus(view,"学习通登录成功"));
      assert.equal(timers.size,0);
      assert.deepEqual(requests,[[open,undefined],[poll,{attemptId:a}]]);
    });
  }
});

test("native open and poll failures are actionable without exposing raw invoke errors",async()=>{
  for(const [code,message] of [["XUEXITONG_NATIVE_WINDOW_FAILED","请检查 WebView2"],
    ["XUEXITONG_NATIVE_ALREADY_OPEN","已有官方登录窗口"]]){
    await withLogin((command,args)=>{
      if(command===open)throw code;
      return unexpected(command,args);
    },async({requests,view,button,click,timers})=>{
      await click("打开官方登录");
      assert.ok(hasStatus(view,message));
      assert.ok(!hasStatus(view,code));
      assert.equal(button("打开官方登录").props.disabled,false);
      assert.equal(timers.size,0);
      assert.deepEqual(requests,[[open,undefined]]);
    });
  }
  await withLogin((command,args)=>{
    if(command===open)return opened(a);
    if(command===poll)throw "XUEXITONG_NATIVE_VERIFY_FAILED";
    return unexpected(command,args);
  },async({requests,changes,view,click,tick,timers})=>{
    await click("打开官方登录");
    await tick();
    assert.ok(hasStatus(view,"官方个人空间未能核实账号"));
    assert.equal(timers.size,0);
    assert.deepEqual(changes,[]);
    assert.deepEqual(requests,[[open,undefined],[poll,{attemptId:a}],[cancel,{attemptId:a}]]);
  });
});

test("the Cookie tab still supports masked manual import and session clearing",async()=>{
  await withLogin((command,body)=>{
    if(command===bridge&&body.operation===configure)return {saved:true};
    if(command===bridge&&body.operation===clear)return {cleared:true};
    return unexpected(command,body);
  },async({requests,changes,view,button,click})=>{
    await click("导入 Cookie");
    assert.deepEqual(requests,[]);
    const field=view.root.findByType("input");
    assert.equal(field.props.type,"password");
    assert.equal(button("保存登录会话").props.disabled,true);
    await act(async()=>field.props.onChange({target:{value:"  session=mock  "}}));
    assert.equal(button("保存登录会话").props.disabled,false);
    await act(async()=>view.root.findByType("form").props.onSubmit({preventDefault(){}}));
    assert.equal(field.props.value,"");
    await click("退出并清除");
    assert.deepEqual(requests,[[bridge,{operation:configure,cookie:"session=mock"}],[bridge,{operation:clear}]]);
    assert.deepEqual(changes,[null,null]);
  });
});

test("browser preview cannot open native login or submit a manual Cookie",async()=>{
  await withLogin(unexpected,async({requests,view,button,click})=>{
    assert.equal(button("打开官方登录").props.disabled,true);
    await click("导入 Cookie");
    assert.equal(view.root.findByType("input").props.disabled,true);
    assert.equal(button("保存登录会话").props.disabled,true);
    assert.deepEqual(requests,[]);
  },{desktop:false});
});

test("the platform detail panel also defaults to official login and exposes no credential form",async()=>{
  await withLogin((command,args)=>{
    if(command===bridge&&args.operation===accountRead)return account;
    if(command===open)return opened(a);
    if(command===poll)return confirmed(signedIn("official-account"));
    return unexpected(command,args);
  },async({requests,changes,view,click,tick})=>{
    assert.deepEqual(requests,[[bridge,{operation:accountRead}]]);
    assert.equal(view.root.findAllByType("input").length,0);
    await click("打开官方登录");
    await tick();
    assert.deepEqual(changes,["connected"]);
    assert.deepEqual(requests,[[bridge,{operation:accountRead}],[open,undefined],
      [poll,{attemptId:a}],[bridge,{operation:accountRead}]]);
  },{panel:true});
});
