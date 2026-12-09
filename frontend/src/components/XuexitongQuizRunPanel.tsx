import {useCallback,useEffect,useRef,useState} from "react";
import {
  friendlyBridgeError,xuexitongAutomationControl,xuexitongAutomationLogs,
  xuexitongAutomationStart,xuexitongAutomationStatus,xuexitongBrowserLaunch,
  xuexitongBrowserLoginCheck,xuexitongBrowserStatus,type XuexitongBrowserStatus,
  type XuexitongAutomationLogEntry,type XuexitongAutomationStatus,
} from "../bridge";

const active=(state?:string)=>state==="running"||state==="paused"||state==="stopping";
const labels={idle:"空闲",running:"运行中",paused:"已暂停",stopping:"正在停止",done:"已结束",error:"运行失败"};
const sleep=(ms:number)=>new Promise<void>(resolve=>{setTimeout(resolve,ms);});

/** Quiz uses the browser engine, not the media task queue. Mounted for one course only. */
export function XuexitongQuizRunPanel({courseId,desktop,pollAttempts=30,pollMs=3000}:{courseId:string;desktop:boolean;pollAttempts?:number;pollMs?:number}){
  const [status,setStatus]=useState<XuexitongAutomationStatus|null>(null);
  const [browser,setBrowser]=useState<XuexitongBrowserStatus|null>(null);
  const [loginHint,setLoginHint]=useState("");
  const [error,setError]=useState("");
  const [actionError,setActionError]=useState("");
  const [logState,setLogState]=useState<{id:string;entries:XuexitongAutomationLogEntry[];failed?:boolean}|null>(null);
  const [busy,setBusy]=useState(false);
  const generation=useRef(0);
  const statusRead=useRef<number|null>(null);
  const logReads=useRef(new Set<string>());
  const activeRun=useRef("");
  const acting=useRef(false);
  const loadBrowser=useCallback(async()=>{
    if(!desktop)return;
    try{const next=await xuexitongBrowserStatus();setBrowser(next);}
    catch{/* browser status is informative only */}
  },[]);
  const refresh=useCallback(async()=>{
    const stamp=generation.current;
    if(!desktop||acting.current||statusRead.current===stamp)return;
    statusRead.current=stamp;
    try{
      const [next,nextBrowser]=await Promise.all([
        xuexitongAutomationStatus(),
        xuexitongBrowserStatus().catch(()=>null),
      ]);
      if(stamp!==generation.current)return;
      setStatus(next);setBrowser(nextBrowser);setError("");
      const id=next.course_id===courseId&&next.task_mode==="quiz"?next.run_id||"":"";
      activeRun.current=id;
      if(!id){setLogState(null);return;}
      const readKey=stamp+":"+id;
      if(logReads.current.has(readKey))return;
      logReads.current.add(readKey);
      void xuexitongAutomationLogs(30).then(reply=>{
        if(stamp===generation.current&&activeRun.current===id){
          setLogState({id,entries:reply.run_id===id&&Array.isArray(reply.entries)?reply.entries:[]});
        }
      }).catch(()=>{
        if(stamp===generation.current&&activeRun.current===id)setLogState({id,entries:[],failed:true});
      }).finally(()=>{logReads.current.delete(readKey);});
    }catch(cause){
      if(stamp===generation.current){
        activeRun.current="";setStatus(null);setLogState(null);setError(friendlyBridgeError(cause));
      }
    }finally{if(statusRead.current===stamp)statusRead.current=null;}
  },[courseId,desktop]);

  useEffect(()=>{
    ++generation.current;
    if(desktop)void refresh();
    const timer=desktop&&typeof window!=="undefined"?window.setInterval(()=>void refresh(),2000):undefined;
    return()=>{
      ++generation.current;
      if(timer!==undefined)window.clearInterval(timer);
    };
  },[desktop,refresh]);

  const own=status?.course_id===courseId&&status.task_mode==="quiz"?status:null;
  const otherRun=active(status?.state)&&!own;
  const running=active(own?.state);
  const ready=desktop&&!busy&&status!==null&&!error;
  const canStart=ready&&!running&&!otherRun;
  const canPause=ready&&Boolean(own?.run_id)&&own?.state==="running";
  const canResume=ready&&Boolean(own?.run_id)&&own?.state==="paused";
  const canStop=canPause||canResume;
  const control=async(action:"start"|"pause"|"resume"|"stop")=>{
    const allowed={start:canStart,pause:canPause,resume:canResume,stop:canStop};
    if(acting.current||!allowed[action])return;
    const stamp=++generation.current;
    acting.current=true;setBusy(true);setActionError("");setLoginHint("");
    try{
      if(action==="start"){
        // The quiz engine drives the app-owned automation browser, which is a separate
        // isolated profile. Open it first so the user can sign in there, and only start
        // the run once that browser really shows a signed-in Chaoxing page. Without this
        // the engine would just open the course and bounce to the login page.
        const current=await xuexitongBrowserStatus().catch(()=>null);
        if(!current||!current.running){await xuexitongBrowserLaunch("");}
        setLoginHint("正在检查prismxxt 浏览器的登录状态…");
        let loggedIn=false;
        for(let i=0;i<pollAttempts;i++){
          if(stamp!==generation.current)return;
          const state=await xuexitongBrowserLoginCheck().catch(()=>null);
          if(state&&state.logged_in===true){loggedIn=true;break;}
          setLoginHint(i<2?"正在打开prismxxt 浏览器…":"请在prismxxt 浏览器窗口里登录某平台（扫码或手机号），登录后会自动继续…");
          await sleep(pollMs);
        }
        if(!loggedIn){
          if(stamp===generation.current){
            setActionError("prismxxt 浏览器还没有登录某平台。请在弹出的浏览器窗口里完成登录，然后再次点「开始」。");
            setLoginHint("");
          }
          return;
        }
        setLoginHint("已登录，正在进入课程…");
        await xuexitongAutomationStart({course_id:courseId,
          options:{task_mode:"quiz",auto_video:false,auto_document:false,quiz_mode:"assist",
            concurrency:2,skip_completed:true,verify_after_run:true}});
        setLoginHint("");
      }else if(own?.run_id){
        await xuexitongAutomationControl(action,own.run_id);
      }
    }catch(cause){
      if(stamp===generation.current){setActionError(friendlyBridgeError(cause));setLoginHint("");}
    }finally{
      acting.current=false;
      if(stamp===generation.current){
        await refresh();
        if(stamp===generation.current)setBusy(false);
      }
    }
  };

  const logs=own?.run_id&&logState?.id===own.run_id?logState:null;
  const state=error?"状态待核实":!desktop?"仅桌面版可用":!status?"正在读取":otherRun?"自动化已被占用":own?labels[own.state]:"空闲";
  const browserLine=!desktop?"":browser?(browser.running?"浏览器已启动，可在浏览器窗口登录某平台":"浏览器未启动，点「开始」会自动打开"):"";
  return <div className="sf-xxt-quiz-run" aria-label="习题运行">
    <p className="sf-hint">习题使用浏览器自动化，只填答案并点击「暂时保存」、不提交。请先登录某平台，并在「设置 → AI 答题」启用已配置的模型。</p>
    {browserLine?<p className="sf-hint" role="status">{browserLine}</p>:null}
    <div className="sf-actions actions">
      <button type="button" className="primary" disabled={!canStart} onClick={()=>void control("start")}>开始</button>
      <button type="button" className="secondary" disabled={!canPause} onClick={()=>void control("pause")}>暂停</button>
      <button type="button" className="secondary" disabled={!canResume} onClick={()=>void control("resume")}>继续</button>
      <button type="button" className="secondary" disabled={!canStop} onClick={()=>void control("stop")}>停止</button>
      <button type="button" className="secondary" disabled={busy||!desktop} onClick={()=>{void loadBrowser();void refresh();}}>刷新</button>
    </div>
    {loginHint?<p className="sf-message" role="status">{loginHint}</p>:null}
    {actionError?<p className="sf-message" role="alert">{actionError}</p>:null}
    {error?<p className="sf-message" role="alert">无法读取习题状态。{error}</p>:null}
    {otherRun?<p className="sf-message" role="status">已有其他浏览器自动化任务，请到对应课程的自动化面板查看或停止。</p>:null}
    {own?.message&&!own.error?<p className="sf-message" role="status">{own.message}</p>:null}
    {own?.error?<p className="sf-message" role="alert">{friendlyBridgeError(own.error)}</p>:null}
    <p className="sf-hint" role="status">状态：{state}{own?.chapter_title?" · "+own.chapter_title:""} · 已处理 {own?.stats.quizzes_done??0} 个习题任务点</p>
    {logs&&logs.entries.length>0?<details className="sf-xxt-log">
      <summary>习题日志（最近 {logs.entries.length} 条）{logs.failed?" · 日志暂不可用":""}</summary>
      <ul className="sf-log-list">{logs.entries.map((entry,i)=><li key={entry.at+":"+i}>{entry.message}</li>)}</ul>
    </details>:null}
  </div>;
}
