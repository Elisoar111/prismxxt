const GLASS_LIGHT_SELECTOR=[
  ".sf-window-titlebar",".sf-workspace-header",".sf-floating-nav",
  ".main",
  ".sf-metric-card",".metric",".platform-card",".settings-card",".course-card",".legacy-playback-panel",
  ".sf-global-settings-modal",".sf-settings-modal",".sf-account-dialog",".sf-dialog",
  ".qr-dialog",".sf-consent-dialog",
  ".primary",".secondary",".theme-button",".nav",".sf-theme-choice",".sf-skin-choice"
].join(",");

function clearLight(element:HTMLElement|null){
  if(!element)return;
  element.classList.remove("sf-light-on");
  for(const property of [
    "--sf-light-x","--sf-light-y","--sf-tilt-x","--sf-tilt-y",
    "--sf-light-angle","--sf-edge-top","--sf-edge-right","--sf-edge-bottom","--sf-edge-left"
  ])element.style.removeProperty(property);
}

/** Tracks the pointer so each glass surface can carry a local specular highlight. */
export function installGlassLighting(){
  const shell=document.querySelector<HTMLElement>(".app.sf-shell");
  let active:HTMLElement|null=null;
  let frame=0;
  let latest:{x:number;y:number;vx:number;vy:number;target:EventTarget|null}|null=null;
  let previous={x:0,y:0,t:0};
  let pressed:HTMLElement|null=null;
  let pressTimer=0;

  const trackAmbient=(x:number,y:number)=>{
    if(!shell)return;
    const width=Math.max(1,window.innerWidth);
    const height=Math.max(1,window.innerHeight);
    shell.style.setProperty("--sf-pointer-x",`${((x/width)*100).toFixed(2)}%`);
    shell.style.setProperty("--sf-pointer-y",`${((y/height)*100).toFixed(2)}%`);
  };
  const apply=()=>{
    frame=0;
    const point=latest;
    if(!point)return;
    trackAmbient(point.x,point.y);
    const found=point.target instanceof Element?point.target.closest(GLASS_LIGHT_SELECTOR):null;
    const target=found instanceof HTMLElement?found:null;
    if(!target){clearLight(active);active=null;return;}
    if(active&&active!==target)clearLight(active);
    active=target;
    const rect=target.getBoundingClientRect();
    if(!rect.width||!rect.height)return;
    const x=Math.max(0,Math.min(100,((point.x-rect.left)/rect.width)*100));
    const y=Math.max(0,Math.min(100,((point.y-rect.top)/rect.height)*100));
    target.style.setProperty("--sf-light-x",`${x.toFixed(2)}%`);
    target.style.setProperty("--sf-light-y",`${y.toFixed(2)}%`);
    const tiltX=Math.max(-4.5,Math.min(4.5,-point.vx*.012));
    const tiltY=Math.max(-4.5,Math.min(4.5,-point.vy*.012));
    target.style.setProperty("--sf-tilt-x",`${tiltX.toFixed(2)}px`);
    target.style.setProperty("--sf-tilt-y",`${tiltY.toFixed(2)}px`);
    const nx=x/100,ny=y/100;
    const proximity=(value:number)=>Math.pow(Math.max(0,Math.min(1,value)),4).toFixed(3);
    target.style.setProperty("--sf-edge-top",proximity(1-ny));
    target.style.setProperty("--sf-edge-right",proximity(nx));
    target.style.setProperty("--sf-edge-bottom",proximity(ny));
    target.style.setProperty("--sf-edge-left",proximity(1-nx));
    const angle=(Math.atan2(y-50,x-50)*180/Math.PI+90+360)%360;
    target.style.setProperty("--sf-light-angle",`${angle.toFixed(1)}deg`);
    target.classList.add("sf-light-on");
  };
  const move=(event:Event)=>{
    const source=event as MouseEvent;
    const now=performance.now();
    const dt=previous.t?Math.max(8,now-previous.t):16;
    const vx=previous.t?((source.clientX-previous.x)/dt)*1000:0;
    const vy=previous.t?((source.clientY-previous.y)/dt)*1000:0;
    latest={x:source.clientX,y:source.clientY,vx,vy,target:event.target};
    previous={x:source.clientX,y:source.clientY,t:now};
    if(!frame)frame=window.requestAnimationFrame(apply);
  };
  const press=(event:Event)=>{
    const source=event as PointerEvent;
    const found=source.target instanceof Element?source.target.closest(GLASS_LIGHT_SELECTOR):null;
    const target=found instanceof HTMLElement?found:null;
    if(!target)return;
    if(pressTimer){window.clearTimeout(pressTimer);pressTimer=0;}
    if(pressed&&pressed!==target)pressed.classList.remove("sf-glass-press");
    pressed=target;
    target.classList.remove("sf-glass-press");
    void target.offsetWidth;
    target.classList.add("sf-glass-press");
    pressTimer=window.setTimeout(()=>{
      target.classList.remove("sf-glass-press");
      if(pressed===target)pressed=null;
      pressTimer=0;
    },560);
  };
  const leave=()=>{
    latest=null;
    previous={x:0,y:0,t:0};
    if(frame){window.cancelAnimationFrame(frame);frame=0;}
    shell?.style.removeProperty("--sf-pointer-x");
    shell?.style.removeProperty("--sf-pointer-y");
    clearLight(active);
    active=null;
  };

  document.addEventListener("pointermove",move,{passive:true});
  document.addEventListener("pointerover",move,{passive:true});
  document.addEventListener("pointerdown",move,{passive:true});
  document.addEventListener("pointerdown",press,{passive:true});
  document.addEventListener("mousemove",move,{passive:true});
  document.addEventListener("pointerleave",leave);
  window.addEventListener("blur",leave);
  return ()=>{
    document.removeEventListener("pointermove",move);
    document.removeEventListener("pointerover",move);
    document.removeEventListener("pointerdown",move);
    document.removeEventListener("pointerdown",press);
    document.removeEventListener("mousemove",move);
    document.removeEventListener("pointerleave",leave);
    window.removeEventListener("blur",leave);
    if(pressTimer){window.clearTimeout(pressTimer);pressTimer=0;}
    pressed?.classList.remove("sf-glass-press");
    pressed=null;
    leave();
  };
}
