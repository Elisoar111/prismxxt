import type {Platform,PlatformState} from "../types";

export interface PlatformDefinition {
  id:Platform;
  name:string;
  mark:string;
  summary:string;
  color:string;
  capabilities:{legacyLogin:boolean;videoList:boolean;sessionConfiguration:boolean};
}

/**
 * UI extension point. Only register an adapter after the local Python backend
 * supports its operations. An entry in this registry never implies login works.
 * prismxxt 只支持学习通；其它平台不再出现在界面中。
 */
export const platformRegistry:readonly PlatformDefinition[] = [
  {id:"xuexitong",name:"学习通",mark:"学",summary:"课程、章节任务与浏览器自动化",color:"violet",
   capabilities:{legacyLogin:false,videoList:false,sessionConfiguration:true}},
];

export function platformInfo(id:Platform):PlatformDefinition|undefined {
  return platformRegistry.find(entry=>entry.id===id);
}

export function createInitialPlatformStates():Record<Platform,PlatformState> {
  const states={} as Record<Platform,PlatformState>;
  for (const item of platformRegistry) {
    states[item.id]={platform:item.id,status:"not_connected",
      message:"等待检测真实登录状态",courses:[]};
  }
  return states;
}
