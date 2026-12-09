import {useRef,useState} from "react";
import {ImagePlus,RotateCcw} from "lucide-react";
import {prepareWallpaper} from "./wallpaper";
import "./wallpaperPicker.css";

export function WallpaperPicker({value,stored,onChange,onUseGlass}:{
  value:string;stored:boolean;onChange:(next:string)=>void;onUseGlass?:()=>void;
}){
  const input=useRef<HTMLInputElement>(null);
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");

  async function choose(file:File|undefined){
    if(!file)return;
    setBusy(true);
    setMessage("正在压缩并应用图片…");
    try{
      const image=await prepareWallpaper(file);
      onChange(image);
      onUseGlass?.();
      setMessage("壁纸已应用，仅保存在本机。");
    }catch(error){
      setMessage(error instanceof Error?error.message:"无法读取这张图片。");
    }finally{
      setBusy(false);
      if(input.current)input.current.value="";
    }
  }

  return <div className="sf-wallpaper-picker">
    <div className={"sf-wallpaper-preview"+(value?" has-image":"")}
      style={value?{backgroundImage:`url(${value})`}:undefined} aria-hidden="true"/>
    <div className="sf-wallpaper-body">
      <div className="sf-wallpaper-actions">
        <button className="secondary" type="button" disabled={busy}
          onClick={()=>input.current?.click()}>
          <ImagePlus size={15}/>{busy?"处理中…":"选择图片"}
        </button>
        {value&&<button className="secondary" type="button" disabled={busy}
          onClick={()=>{onChange("");setMessage("已恢复默认极光背景。");}}>
          <RotateCcw size={15}/>恢复极光
        </button>}
        <input ref={input} type="file" accept="image/*" hidden
          onChange={event=>void choose(event.target.files?.[0])}/>
      </div>
      <p className="sf-wallpaper-note" role="status" aria-live="polite">
        {value&&!stored
          ?"图片已应用，但本机存储空间不足，重启后会恢复默认。"
          :message||"建议使用横图；图片会压缩后仅保存在本机。"}
      </p>
    </div>
  </div>;
}
