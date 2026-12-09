/**
 * Windows 系统通知（任务完成提示）。
 *
 * 通知插件只能在 Tauri 运行时加载：Web 预览或旧安装包缺少插件时动态导入
 * 会失败，这里静默降级，绝不影响主流程。
 */
export async function notifyTaskFinished(title:string,body:string):Promise<boolean>{
  try{
    const plugin=await import("@tauri-apps/plugin-notification");
    let granted=await plugin.isPermissionGranted();
    if(!granted) granted=(await plugin.requestPermission())==="granted";
    if(!granted) return false;
    plugin.sendNotification({title,body});
    return true;
  }catch{
    return false;
  }
}
