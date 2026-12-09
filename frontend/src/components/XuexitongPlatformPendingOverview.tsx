import {useCallback,useEffect,useId,useRef,useState} from "react";
import {friendlyBridgeError,request} from "../bridge";
import {isXuexitongPendingScan,type XuexitongPendingScan} from "../xuexitongPending";

type PendingView=
  | {kind:"loading"}
  | {kind:"failed";error:string}
  | {kind:"ready";scan:XuexitongPendingScan;readAt:number;stale:boolean};

const PENDING_FRESHNESS_MS=5*60*1000;

// The parent keys this card by course and desktop availability; each visit owns its own snapshot.
export function XuexitongPlatformPendingOverview({courseId,desktop}:{courseId:string;desktop:boolean}){
  const headingId=useId();
  const [pending,setPending]=useState<PendingView>({kind:"loading"});
  const activeRead=useRef<symbol|null>(null);
  const refresh=useCallback(async()=>{
    if(!desktop||activeRead.current!==null)return;
    const read=Symbol();
    activeRead.current=read;
    setPending({kind:"loading"});
    // Skip an effect React has already torn down (e.g. StrictMode's dev replay).
    await Promise.resolve();
    if(activeRead.current!==read)return;
    try{
      const scan=await request<unknown>({operation:"xuexitong.course.pending",course_id:courseId});
      if(activeRead.current!==read)return;
      if(!isXuexitongPendingScan(scan))throw new Error("INVALID_IPC_RESPONSE");
      setPending({kind:"ready",scan,readAt:Date.now(),stale:false});
    }catch(error){
      if(activeRead.current===read)setPending({kind:"failed",error:friendlyBridgeError(error)});
    }finally{
      if(activeRead.current===read)activeRead.current=null;
    }
  },[courseId,desktop]);

  useEffect(()=>{
    void refresh();
    return ()=>{activeRead.current=null;};
  },[refresh]);

  // A result is a snapshot, not a live counter. Expire freshness without polling the platform.
  useEffect(()=>{
    if(pending.kind!=="ready"||pending.stale)return;
    const timer=setTimeout(()=>setPending(current=>current===pending?{...pending,stale:true}:current),
      Math.max(0,pending.readAt+PENDING_FRESHNESS_MS-Date.now()));
    return ()=>clearTimeout(timer);
  },[pending]);

  const result=desktop&&pending.kind==="ready"?pending:null;
  const scan=result?.scan;
  const chapters=scan&&scan.source!=="course_counter"?scan:null;
  const partial=!!chapters;
  const querying=desktop&&pending.kind==="loading";
  const count=scan&&(!partial||scan.pending>0)?scan.pending:null;
  const stateLabel=!desktop?"仅桌面端可读取":querying?"正在读取…":pending.kind==="failed"?"暂未核实":
    result?.stale?"结果可能已过期":partial?"课程总数待核实":"平台统计";
  const readAt=result?new Date(result.readAt):null;

  return <section className="sf-xxt-pending-overview" aria-labelledby={headingId}>
    <div className="sf-xxt-pending-main">
      <h4 id={headingId}>平台待完成任务点</h4>
      <div role="status" className="sf-xxt-pending-status">
        <div className="sf-xxt-pending-summary">
          <strong className="sf-xxt-pending-count">
            {count===null?<span aria-label="数量未知">—</span>:<>{partial&&<small>至少 </small>}{count}<small> 个</small></>}
          </strong>
          <span className="sf-xxt-pending-badge">{stateLabel}</span>
        </div>
        {scan&&readAt?<p>
          {chapters?<>已检查 {chapters.checked_chapters} / {chapters.pending_chapters} 个待学习章节</>
            :"来源：学习通课程统计"}
          {scan.errors>0?" · "+scan.errors+" 个章节读取失败":""}
          {partial&&count===null?" · 无法确认剩余任务点总数":""}
          {" · 读取于 "}<time dateTime={readAt.toISOString()}>{readAt.toLocaleTimeString()}</time>
        </p>:desktop&&pending.kind==="failed"?<p>{pending.error}，可刷新重试。</p>:
          <p>{desktop?"从学习通读取，不计入本地运行任务。":"请在桌面端连接学习通后读取。"}</p>}
      </div>
    </div>
    <button type="button" className="secondary" disabled={!desktop||querying} onClick={()=>void refresh()}>
      刷新任务点
    </button>
  </section>;
}
