const MAX_DATA_LENGTH=3_500_000;
const MAX_SIDE=1920;
export type WallpaperTone="light"|"dark";

function loadImage(source:string):Promise<HTMLImageElement>{
  return new Promise((resolve,reject)=>{
    const image=new Image();
    image.onload=()=>resolve(image);
    image.onerror=()=>reject(new Error("无法读取这张图片，请换一张试试。"));
    image.src=source;
  });
}

/** Downscales and compresses a local image so it fits comfortably in localStorage. */
export async function prepareWallpaper(file:File):Promise<string>{
  if(!file.type.startsWith("image/"))throw new Error("请选择图片文件。");
  const objectUrl=URL.createObjectURL(file);
  try{
    const image=await loadImage(objectUrl);
    if(!image.naturalWidth||!image.naturalHeight)throw new Error("图片尺寸无效。");
    let maxSide=MAX_SIDE;
    for(let attempt=0;attempt<3;attempt++){
      const scale=Math.min(1,maxSide/Math.max(image.naturalWidth,image.naturalHeight));
      const canvas=document.createElement("canvas");
      canvas.width=Math.max(1,Math.round(image.naturalWidth*scale));
      canvas.height=Math.max(1,Math.round(image.naturalHeight*scale));
      const context=canvas.getContext("2d");
      if(!context)throw new Error("当前环境无法处理图片。");
      context.imageSmoothingEnabled=true;
      context.imageSmoothingQuality="high";
      context.drawImage(image,0,0,canvas.width,canvas.height);
      const supportsWebp=canvas.toDataURL("image/webp",0.7).startsWith("data:image/webp");
      for(const quality of [0.84,0.72,0.6]){
        const data=canvas.toDataURL(supportsWebp?"image/webp":"image/jpeg",quality);
        if(data.startsWith("data:image/")&&data.length<=MAX_DATA_LENGTH)return data;
      }
      maxSide=Math.round(maxSide*0.72);
    }
    throw new Error("图片仍然过大，请选择尺寸更小的图片。");
  }finally{
    URL.revokeObjectURL(objectUrl);
  }
}

/** Samples a tiny copy so glass can adapt its tint to a bright or dark photo. */
export async function wallpaperTone(source:string):Promise<WallpaperTone>{
  const image=await loadImage(source);
  const canvas=document.createElement("canvas");
  canvas.width=36;
  canvas.height=36;
  const context=canvas.getContext("2d",{willReadFrequently:true});
  if(!context)return "dark";
  context.drawImage(image,0,0,canvas.width,canvas.height);
  const pixels=context.getImageData(0,0,canvas.width,canvas.height).data;
  let weighted=0,alpha=0;
  for(let index=0;index<pixels.length;index+=4){
    const coverage=pixels[index+3]/255;
    if(!coverage)continue;
    weighted+=(0.2126*pixels[index]+0.7152*pixels[index+1]+0.0722*pixels[index+2])*coverage;
    alpha+=coverage;
  }
  return (alpha?weighted/alpha:0)>150?"light":"dark";
}
