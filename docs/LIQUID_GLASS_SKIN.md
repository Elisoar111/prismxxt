# 第二套界面：液态玻璃（Liquid Glass）

经典「石墨绿意」保留为第一套界面，不做破坏性修改。第二套界面通过 `html[data-sf-skin="liquid-glass"]` 按需启用；未选择时始终回到经典主题。

## 本机可用的液态玻璃 Skill

检索范围：`C:\Users\44516\.codex`、`C:\Users\44516\.agents`、`C:\Users\44516\.claude`。

| Skill | 位置 | 用途 |
| --- | --- | --- |
| `glisse` | `C:\Users\44516\.agents\skills\glisse` | Web/React 的 Liquid Glass 组件与材质规则，本次主要规范来源 |
| `apple-design`（`references/hig/liquid-glass.md`） | `C:\Users\44516\.agents\skills\apple-design` | Apple HIG 的玻璃分层、变体、颜色预算与跨平台近似参数 |
| `swiftui-liquid-glass` | `C:\Users\44516\.codex\.tmp\marketplaces\openai-curated-zh\plugins\build-ios-apps\skills\swiftui-liquid-glass` | SwiftUI 原生实现参考，不适用于本项目 WebView |
| `liquid-glass`（build-macos-apps） | `C:\Users\44516\.codex\.tmp\marketplaces\openai-curated-zh\plugins\build-macos-apps\skills\liquid-glass` | AppKit/SwiftUI 原生实现参考，不适用于本项目 WebView |
| `building-native-ui`（expo） | `C:\Users\44516\.codex\.tmp\marketplaces\openai-curated-zh\plugins\expo\skills\building-native-ui` | 移动端玻璃/模糊参考，仅作对照 |

本项目是 React + Tauri WebView，采用 `glisse` 的材质原则与 `apple-design` 的分层规范，以 CSS 皮肤实现，不引入 `glisse` 运行时依赖，避免改动现有组件树、状态和交互。

## 实现结构

- `frontend/src/ui/useAppearance.ts`：`ThemeSkin = "classic" | "liquid-glass"`，与明暗模式一起持久化；同时写入 `<html data-sf-skin>`。
- `frontend/src/ui/SkinModeSelector.tsx`：设置 → 通用设置中的两套界面选择器，带实时预览。
- `frontend/src/ui/liquidGlass.css`：第二套皮肤全部作用域在 `html[data-sf-skin="liquid-glass"]` 下。
- `frontend/src/ui/glassLighting.ts`：跟踪指针位置，为标题栏、侧栏、卡片、按钮和对话框写入局部高光坐标。
- `frontend/src/ui/AppShell.tsx`：标题栏提供快速切换按钮；外壳带 `data-skin` 便于调试。
- `frontend/src/ui/wallpaper.ts` + `WallpaperPicker.tsx` + `wallpaper.css`：本机图片校验、缩放压缩、预览、应用与恢复极光。
- `frontend/public/studyflow-startup.js` + `frontend/index.html`：启动页在任何 React 渲染前读取皮肤和壁纸，避免先闪经典主题或默认背景。

## 动态效果

- **指针光线**：指针在玻璃表面移动时，`glassLighting.ts` 通过 `pointermove` / `pointerover` / `pointerdown` 更新 `--sf-light-x`、`--sf-light-y`，由局部径向高光、边缘亮线和柔光晕组成可见的镜面反射。
- **液体拖尾**：同一套指针采样还会计算移动速度，写入 `--sf-tilt-x` / `--sf-tilt-y`；高光中心会略微滞后于指针，像光在液体表面被拖动，而不会带着边框一起偏移。
- **方向性镜面光**：指针相对玻璃中心的角度会写入 `--sf-light-angle`，让斜向高光跟着光源方向旋转，而不是始终固定在同一角度。
- **边缘近光**：根据指针到四条边的距离计算 `--sf-edge-top/right/bottom/left`，越靠近某条边，该边的青色或粉色费涅尔光越亮；光在内容文字下方，不压字。
- **环境光**：同一指针位置还会写入外壳的 `--sf-pointer-x` / `--sf-pointer-y`，在玻璃层下方形成随指针移动的柔光，让主画布和空白区域也能透出背景光。
- **果冻反馈**：按钮、导航和卡片在悬停/按下时依次经历压缩、过冲和回稳，形成类似果冻的形变；统计卡片的图标会在悬停时弹跳并轻微旋转。
- **流动边缘**：标题栏、状态栏、对话框、主按钮和分段控件增加 1px 的彩色边缘环，通过 `@property --sf-jelly-angle` 让青色、白色和粉色高光沿边界缓慢流动；边缘环使用遮罩只保留描边，不会盖住文字。
- **按下闪光**：按下玻璃表面时，`glassLighting.ts` 会短暂添加 `.sf-glass-press`，边缘环在约半秒内提亮再回落，形成“按到玻璃边缘”的反馈。
- **弹簧入场**：对话框、页面切换和主题选择仍使用带过冲的 `cubic-bezier`；导航选中点会周期性呼吸发光，进度条填充带有缓慢流动的高光。
- **极光与壁纸漂移**：默认极光以 28 秒周期漂移；自定义壁纸以 38 秒更慢的呼吸缩放和位移，避免照片快速晃动。
- **降低动态**：`prefers-reduced-motion: reduce` 会关闭边缘环、果冻形变、图标弹跳、进度高光、页面入场和对话框动画；`prefers-reduced-transparency: reduce` 会改为不透明材质并关闭实时模糊。

## 自定义壁纸

- 设置 → 通用设置 → 背景壁纸支持选择本地图片；选择后自动切换到第二套液态玻璃界面。
- 图片在浏览器内按最长边 `1920px` 缩放，优先压缩为 WebP，并控制在本机 `localStorage` 容量内；不会上传到网络。
- 应用后会额外把图片缩到 `36×36` 采样平均亮度：亮图写入 `data-sf-wallpaper-tone="light"`，暗图写入 `dark`。深色主题遇到亮图会自动加深遮罩和玻璃填充，浅色主题遇到暗图会提高乳白度，保证文字对比度。
- 壁纸同时作用于启动页和主界面；极光背景会作为回退，“恢复极光”会清除本机图片并恢复默认背景。
- 自定义壁纸位于玻璃内容层之下，标题栏、侧栏、卡片和对话框仍保留模糊、饱和度和边缘高光。

## 主题色

- 设置 → 通用设置 → 主题色提供薄荷、海蓝、靛紫、玫瑰、琥珀五组预设，也可以用系统取色器选择任意颜色。
- 主题色会同步影响导航高亮、图标、主按钮、开关、进度条、边缘光和指针光，并持久化到本机。
- 深色主题会自动把强调文字向白色提亮，浅色主题则向深色压暗；按钮文字颜色按所选颜色的对比度自动选择。
- 自定义主题色同时作用于两套界面；不选择时完全沿用原来的石墨绿/液态玻璃默认色。

## 设计取舍

- 默认背景改成低饱和的深色极光：深墨蓝底、斜向光带和少量冷色晕染，避免大块高饱和色斑造成光污染。
- 暗色材质现在以中性烟熏玻璃为主：炭黑底、低饱和冷光、白色棱线，移除了大面积青色/粉色边缘叠加和绿色外发光；强调色只保留在选中态、主按钮和进度条上。
- 极光渐变是内容层，玻璃只用于标题栏、状态栏、侧栏、对话框、按钮和主题选择器等功能层。
- 阅读区（主画布、卡片、折叠区）使用较静的半透明标准材质，避免大面积的叠加玻璃和整页实时模糊。
- 常规玻璃约 `20–40px` 模糊、`1.4–1.7` 饱和度提升、`1px` 高光边缘；标题栏与弹窗额外叠加顶部棱光、左右青/粉色散和底部暗边，避免只剩深色半透明块。
- 不使用 `corner-shape: squircle`：内部高光伪元素无法自动继承该形状，会在圆角处产生错位的第二道边线。普通圆角在各引擎下更稳定。
- 壁纸明暗采样只读取缩略图像素，不保存第二份图片；亮度阈值采用 `150/255`，只调整遮罩和玻璃填充，不改变文字色板。
- 指针高光放在内容文字下方，保证亮斑扫过时仍然可读；主画布不启用全页实时模糊，只通过透明填充和预计算渐变保留性能。
- 明暗模式切换时会同步根节点的启动主题标记，避免浅色玻璃弹窗下方仍残留深色页面底色。
- 极光漂移只使用合成层 `transform`，不触发布局或重绘整页模糊；减少透明度时改为不透明填充并关闭模糊，高对比度时增强边框。
- 经典主题的 `foundation.css` 调色板和选择器保持不变。

## 验证

```bash
cd frontend
npm run build
npm test
```

`tests/liquidGlassTheme.test.cjs` 检查第二套皮肤为按需启用、两套界面都可选择、指针光线、液体拖尾、边缘近光、按下闪光与果冻规则存在，以及壁纸压缩、明暗采样和持久化链路；`tests/startupSplash.test.cjs` 检查启动页预读皮肤和壁纸。
