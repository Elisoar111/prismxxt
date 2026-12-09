import {Check} from "lucide-react";
import type {ThemeSkin} from "./useAppearance";
import "./skinModeSelector.css";

const options:{id:ThemeSkin;name:string;hint:string}[]=[
  {id:"classic",name:"石墨绿意",hint:"第一套 · 紧凑工作台"},
  {id:"liquid-glass",name:"液态玻璃",hint:"第二套 · 通透浮层"}
];

/** Visual picker for prismxxt's two interface skins. */
export function SkinModeSelector({skin,onChange}:{skin:ThemeSkin;onChange:(next:ThemeSkin)=>void}){
  return <div role="radiogroup" aria-label="界面风格" className="sf-skin-options">
    {options.map(option=><button key={option.id} type="button" role="radio"
      aria-checked={skin===option.id}
      className={skin===option.id?"sf-skin-choice active":"sf-skin-choice"}
      onClick={()=>onChange(option.id)}>
      <span className={`sf-skin-preview sf-skin-preview--${option.id}`} aria-hidden="true">
        <span className="sf-skin-preview__rail"/>
        <span className="sf-skin-preview__bar"/>
        <span className="sf-skin-preview__card"/>
        <span className="sf-skin-preview__card sf-skin-preview__card--b"/>
      </span>
      <span className="sf-skin-copy">
        <strong>{option.name}</strong>
        <small>{option.hint}</small>
      </span>
      <span className="sf-skin-check" aria-hidden="true">{skin===option.id?<Check size={14}/>:null}</span>
    </button>)}
  </div>;
}
