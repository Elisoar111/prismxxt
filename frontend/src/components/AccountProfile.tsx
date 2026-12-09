import {useCallback,useEffect,useRef,useState} from "react";
import {xuexitongSessionProfile,type XuexitongSessionAccount} from "../bridge";

/** A cache-first preview followed by a refresh of the persisted session. */
export function useAccountProfile(active:boolean){
  const [account,setAccount]=useState<XuexitongSessionAccount|null>(null);
  const revision=useRef(0);
  const load=useCallback(async()=>{
    if(!active)return;
    const request=++revision.current;
    try{
      const cached=await xuexitongSessionProfile();
      if(request!==revision.current)return;
      setAccount(cached);
      if(!cached.connected)return;
    }catch{
      if(request===revision.current)setAccount(null);
      return;
    }
    try{
      const current=await xuexitongSessionProfile(true);
      if(request===revision.current)setAccount(current);
    }catch{/* Keep valid cached identity if the live request is unavailable. */}
  },[active]);
  useEffect(()=>{
    if(active)void load();
    else setAccount(null);
    return ()=>{revision.current++;};
  },[active,load]);

  // For a QR confirmation the service already retrieved the new profile. Other
  // credential changes invalidate old display data before reading from storage.
  const replace=useCallback((next:XuexitongSessionAccount|null)=>{
    revision.current++;
    setAccount(next);
    if(!next)void load();
  },[load]);
  return {account,replace};
}
