import "./themeAccentPicker.css";

const presets=[
  {name:"薄荷",value:"#3aeeb2"},
  {name:"海蓝",value:"#4c9dff"},
  {name:"靛紫",value:"#8b7bff"},
  {name:"玫瑰",value:"#ff7eb6"},
  {name:"琥珀",value:"#f4b95f"}
];

export function ThemeAccentPicker({value,onChange}:{value:string;onChange:(next:string)=>void}){
  return <div className="sf-accent-picker">
    <div className="sf-accent-swatches" role="radiogroup" aria-label="主题色">
      {presets.map(preset=><button key={preset.value} type="button" role="radio"
        aria-checked={value===preset.value}
        aria-label={`${preset.name} ${preset.value}`}
        className={value===preset.value?"sf-accent-swatch active":"sf-accent-swatch"}
        onClick={()=>onChange(preset.value)}>
        <span className="sf-accent-swatch-dot" style={{background:preset.value}} aria-hidden="true"/>
        <span>{preset.name}</span>
      </button>)}
      <label className="sf-accent-custom" title="自定义主题色">
        <input type="color" value={value||"#3aeeb2"} aria-label="自定义主题色"
          onChange={event=>onChange(event.target.value)}/>
        <span className={"sf-accent-custom-ring"+(value?" has-value":"")}
          style={value?{background:value}:undefined} aria-hidden="true"/>
        <span>自定义</span>
      </label>
    </div>
    <div className="sf-accent-meta">
      <span>{value?value.toUpperCase():"默认绿色"}</span>
      {value
        ?<button type="button" className="sf-accent-reset" onClick={()=>onChange("")}>恢复默认</button>
        :<span className="sf-accent-hint">点击色块或自定义取色</span>}
    </div>
  </div>;
}
