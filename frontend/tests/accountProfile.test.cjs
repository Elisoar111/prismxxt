const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const React=require("react");
const ts=require("typescript");
const {act,create}=require("react-test-renderer");

function load(file,bridge={}){
  const code=ts.transpileModule(fs.readFileSync(path.join(__dirname,"../src/components",file),"utf8"),{
    fileName:file,compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX,target:ts.ScriptTarget.ES2020}
  }).outputText;
  const mod={exports:{}};
  const requireMock=specifier=>specifier==="../bridge"?bridge:specifier.endsWith(".css")?{}:require(specifier);
  new Function("module","exports","require",code)(mod,mod.exports,requireMock);
  return mod.exports;
}

function deferred(){
  let resolve,reject;
  const promise=new Promise((yes,no)=>{resolve=yes;reject=no;});
  return {promise,resolve,reject};
}
const a={uid:"12",connected:true,display_name:"当前昵称",avatar_url:"https://photo.chaoxing.com/p/12_50"};
const b={uid:"13",connected:true,display_name:"新昵称",avatar_url:"https://photo.chaoxing.com/p/13_50"};
const signedOut={uid:"",connected:false,display_name:"",avatar_url:""};

async function mountProfile(read,{active=true}={}){
  const {useAccountProfile}=load("AccountProfile.tsx",{xuexitongSessionProfile:read});
  let value,view;
  function Host({active:enabled}){value=useAccountProfile(enabled);return null;}
  await act(async()=>{view=create(React.createElement(Host,{active}));});
  return {
    get value(){return value;},
    toggle(next){view.update(React.createElement(Host,{active:next}));},
    unmount(){act(()=>view.unmount());}
  };
}

test("automatically updates the cached profile from the persistent authenticated session",async()=>{
  const args=[];const live=deferred();
  const host=await mountProfile(refresh=>{
    args.push(refresh??false);
    return refresh?live.promise:Promise.resolve({...a,display_name:"",avatar_url:""});
  },{active:false});
  assert.deepEqual(args,[]);
  await act(async()=>host.toggle(true));
  assert.deepEqual(args,[false,true]);
  assert.equal(host.value.account.display_name,"");
  await act(async()=>live.resolve(a));
  assert.deepEqual(host.value.account,a);
  host.unmount();
});

test("a late startup refresh cannot overwrite newer QR identity or sign-out",async()=>{
  const live=deferred();const calls=[];
  const host=await mountProfile(refresh=>{
    calls.push(refresh??false);
    return refresh?live.promise:Promise.resolve(calls.length===1?a:signedOut);
  });
  await act(async()=>host.value.replace(b));
  await act(async()=>live.resolve({...a,display_name:"旧请求"}));
  assert.deepEqual(host.value.account,b);
  await act(async()=>host.value.replace(null));
  assert.deepEqual(host.value.account,signedOut);
  assert.deepEqual(calls,[false,true,false]);
  host.unmount();
});

test("keeps a same-session cached profile when refreshing fails",async()=>{
  const host=await mountProfile(refresh=>refresh?Promise.reject(new Error("offline")):Promise.resolve(a));
  assert.deepEqual(host.value.account,a);
  host.unmount();
});

test("header renders nickname and portrait, falls back after an image error, and hides on sign-out",()=>{
  const {AccountEntry}=load("AccountEntry.tsx");
  const entry=account=>React.createElement(AccountEntry,{account,onOpen:()=>{}});
  let view;
  act(()=>{view=create(entry(a));});
  assert.equal(view.root.findByType("img").props.src,a.avatar_url);
  assert.equal(view.root.findByType("button").props["aria-label"],"学习通账号：当前昵称");
  const priorError=view.root.findByType("img").props.onError;
  act(()=>priorError());
  assert.equal(view.root.findAllByType("img").length,0);
  assert.deepEqual(view.root.findByProps({className:"sf-account-initials"}).children,["昵称"]);
  act(()=>view.update(entry(b)));
  act(()=>priorError());
  assert.equal(view.root.findByType("img").props.src,b.avatar_url);
  act(()=>view.update(entry({...b,connected:false})));
  assert.equal(view.root.findAllByType("img").length,0);
  assert.equal(view.root.findByType("button").props["aria-label"],"登录学习通");
  act(()=>view.unmount());
});
