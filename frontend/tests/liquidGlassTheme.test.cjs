const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const path=require("node:path");
const read=name=>fs.readFileSync(path.join(__dirname,"../src",name),"utf8");
const readPublic=name=>fs.readFileSync(path.join(__dirname,"../public",name),"utf8");

test("the liquid-glass skin is opt-in and the classic skin stays intact",()=>{
  const appearance=read("ui/useAppearance.ts");
  const foundation=read("ui/foundation.css");
  const glass=read("ui/liquidGlass.css");

  assert.match(appearance,/export type ThemeSkin="classic"\|"liquid-glass"/);
  assert.match(appearance,/SKIN_STORAGE_KEY=STORAGE_KEY\+"-skin"/);
  assert.match(appearance,/document\.documentElement\.dataset\.sfSkin=skin/);
  assert.match(foundation,/\.app\.sf-shell,\.app\.sf-shell\.dark\{/);
  assert.match(foundation,/\.app\.sf-shell:not\(\.dark\)\{/);

  assert.match(glass,/html\[data-sf-skin="liquid-glass"\]/);
  assert.match(glass,/backdrop-filter:blur\(/);
  assert.match(glass,/prefers-reduced-transparency:reduce/);
  assert.match(glass,/prefers-reduced-motion:reduce/);
  assert.match(glass,/\.app\.sf-shell:not\(\.dark\)::before/);
  assert.doesNotMatch(glass,/^\.app\.sf-shell\{/m);
});

test("both skins are selectable and the shell exposes a quick switch",()=>{
  const selector=read("ui/SkinModeSelector.tsx");
  const shell=read("ui/AppShell.tsx");
  const app=read("App.tsx");

  assert.match(selector,/role="radiogroup" aria-label="界面风格"/);
  assert.match(selector,/\{id:"classic",name:"石墨绿意"/);
  assert.match(selector,/\{id:"liquid-glass",name:"液态玻璃"/);
  assert.match(selector,/aria-checked=\{skin===option\.id\}/);

  assert.match(shell,/import "\.\/liquidGlass\.css"/);
  assert.match(shell,/data-skin=\{skin\}/);
  assert.match(shell,/aria-pressed=\{skin==="liquid-glass"\} onClick=\{onSkinToggle\}/);
  assert.match(app,/<SkinModeSelector skin=\{skin\} onChange=\{setSkin\}\/>/);
});

test("liquid glass carries pointer-following light and spring motion",()=>{
  const glass=read("ui/liquidGlass.css");
  const lighting=read("ui/glassLighting.ts");
  const shell=read("ui/AppShell.tsx");

  assert.match(glass,/--sf-light-core:/);
  assert.match(glass,/radial-gradient\(440px 300px at calc\(var\(--sf-light-x/);
  assert.match(glass,/mix-blend-mode:screen/);
  assert.match(glass,/box-shadow:[\s\S]*0 0 34px var\(--sf-light-halo\)/);
  assert.match(glass,/--sf-glass-sheen:/);
  assert.match(glass,/var\(--sf-pointer-x,64%\)/);
  assert.match(glass,/@property --sf-jelly-angle/);
  assert.match(glass,/conic-gradient\(\s*from var\(--sf-jelly-angle/);
  assert.match(glass,/@keyframes sf-lg-rim-orbit/);
  assert.match(glass,/@keyframes sf-lg-rim-press/);
  assert.match(glass,/var\(--sf-edge-top,0\)/);
  assert.match(glass,/var\(--sf-light-angle,118deg\)/);
  assert.match(glass,/@keyframes sf-lg-jelly-lift/);
  assert.match(glass,/@keyframes sf-lg-jelly-press/);
  assert.match(glass,/@keyframes sf-lg-jelly-card/);
  assert.match(glass,/@keyframes sf-lg-aurora-drift/);
  assert.match(glass,/cubic-bezier\(\.18,1\.52,\.32,1\)/);
  assert.match(glass,/@keyframes sf-lg-surface-in/);
  assert.match(glass,/prefers-reduced-motion:reduce/);

  assert.match(lighting,/document\.addEventListener\("pointermove",move/);
  assert.match(lighting,/GLASS_LIGHT_SELECTOR=[\s\S]*"\.main"/);
  assert.match(lighting,/--sf-pointer-x/);
  assert.match(lighting,/--sf-pointer-y/);
  assert.match(lighting,/"--sf-light-x"/);
  assert.match(lighting,/"--sf-light-y"/);
  assert.match(lighting,/"--sf-tilt-x"/);
  assert.match(lighting,/"--sf-tilt-y"/);
  assert.match(lighting,/"--sf-edge-top"/);
  assert.match(lighting,/"--sf-light-angle"/);
  assert.match(lighting,/sf-glass-press/);
  assert.match(shell,/return installGlassLighting\(\)/);
});

test("custom wallpaper is compressed, persisted and restart-safe",()=>{
  const appearance=read("ui/useAppearance.ts");
  const picker=read("ui/WallpaperPicker.tsx");
  const wallpaper=read("ui/wallpaper.ts");
  const app=read("App.tsx");
  const startup=readPublic("studyflow-startup.js");
  const tauriConfig=fs.readFileSync(path.join(__dirname,"../../src-tauri/tauri.conf.json"),"utf8");

  assert.match(appearance,/WALLPAPER_STORAGE_KEY=STORAGE_KEY\+"-wallpaper"/);
  assert.match(appearance,/MAX_WALLPAPER_CHARS=3_600_000/);
  assert.match(appearance,/root\.dataset\.sfWallpaper=image\?"custom":"aurora"/);
  assert.match(appearance,/document\.documentElement\.dataset\.studyflowStartupTheme=dark\?"dark":"light"/);
  assert.match(appearance,/--sf-wallpaper-image/);

  assert.match(wallpaper,/MAX_SIDE=1920/);
  assert.match(wallpaper,/canvas\.toDataURL/);
  assert.match(wallpaper,/image\/webp/);
  assert.match(wallpaper,/export async function wallpaperTone/);
  assert.match(wallpaper,/willReadFrequently/);
  assert.match(wallpaper,/URL\.createObjectURL\(file\)/);
  assert.match(tauriConfig,/img-src 'self' data: blob: https:"/);
  assert.match(appearance,/dataset\.sfWallpaperTone/);
  assert.match(appearance,/wallpaperTone\(wallpaper\)/);
  assert.match(picker,/prepareWallpaper/);
  assert.match(picker,/恢复极光/);
  assert.match(app,/<WallpaperPicker value=\{wallpaper\} stored=\{wallpaperStored\}/);
  assert.match(app,/onUseGlass=\{\(\)=>setSkin\("liquid-glass"\)\}/);
  assert.match(startup,/sfWallpaper/);
  assert.match(startup,/sf-wallpaper-image/);
});

test("custom accent colour is persisted and applied to both skins",()=>{
  const appearance=read("ui/useAppearance.ts");
  const picker=read("ui/ThemeAccentPicker.tsx");
  const accentCss=read("ui/accent.css");
  const app=read("App.tsx");
  const startup=readPublic("studyflow-startup.js");

  assert.match(appearance,/ACCENT_STORAGE_KEY=STORAGE_KEY\+"-accent"/);
  assert.match(appearance,/function applyAccent/);
  assert.match(appearance,/root\.dataset\.sfAccent/);
  assert.match(appearance,/--sf-user-accent-rgb/);
  assert.match(appearance,/function accentInk/);
  assert.match(app,/ThemeAccentPicker/);
  assert.match(app,/value=\{accent\} onChange=\{setAccent\}/);
  assert.match(picker,/type="color"/);
  assert.match(picker,/role="radiogroup" aria-label="主题色"/);
  assert.match(picker,/恢复默认/);
  assert.match(accentCss,/data-sf-accent="custom"/);
  assert.match(accentCss,/color-mix\(in srgb,var\(--sf-user-accent\)/);
  assert.match(startup,/storedAccent/);
});
