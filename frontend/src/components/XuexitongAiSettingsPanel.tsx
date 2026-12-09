// 某平台 AI 答题设置：提供商列表、模型目录与密钥集中放在「设置 → AI 答题」。
// 密钥只上行不回显；面板只显示「密钥已保存 / 未设置」，草稿里的 api_key 只在本次输入时存在。
import {useCallback,useEffect,useRef,useState,type CSSProperties,type KeyboardEvent,type MouseEvent} from "react";
import type {TaskRecorder} from "../activity";
import {
  friendlyBridgeError,
  xuexitongAiModelsList,xuexitongAiSettingsGet,xuexitongAiSettingsSave,xuexitongAiTest,
  type XuexitongAiPreset,type XuexitongAiProvider,type XuexitongAiProviderInput,
  type XuexitongAiProtocol,type XuexitongAiSettings,type XuexitongAiSettingsInput,
} from "../bridge";
import {acquireModalScrollLock,trapDialogTab} from "../ui/modalInteraction";
import "./XuexitongAutomationPanel.css";

/** 后端错误统一转成一行人话；UNKNOWN_OPERATION 说明 Python 侧还没上线。 */
const describeError = (error: unknown): string => {
  const code = error instanceof Error ? error.message : String(error ?? "");
  if (code === "UNKNOWN_OPERATION") return "当前安装的 AI 服务不支持该操作，请更新到完整新版。";
  if (code === "BRIDGE_NOT_READY") return "请在 Windows 桌面版中使用浏览器自动化。";
  if (code === "AI_KEY_REQUIRED" || code === "XUEXITONG_AI_KEY_REQUIRED") return "启用 AI 辅助前需要先保存 API Key。";
  if (code === "AI_SETTINGS_UNAVAILABLE") return "AI 设置服务当前不可用。";
  try {
    const friendly = friendlyBridgeError(error);
    if (friendly) return friendly;
  } catch {
    /* friendlyBridgeError 也失败时退回到原始错误码 */
  }
  return code || "未知错误";
};
const AI_PROVIDER_ID_PATTERN = /^[a-z][a-z0-9_-]{0,31}$/;
const AI_PROTOCOL_LABELS: Record<string, string> = {openai: "OpenAI Chat Completions"};
const AI_EDITOR_TABS = [
  {id: "presets" as const, label: "预置提供商"},
  {id: "form" as const, label: "自定义模型 API"},
];

/** 编辑中的提供商草稿：api_key 只装本次输入的明文，留空表示沿用后端已存密钥。 */
type AiProviderDraft = {
  id: string; label: string; base_url: string; protocol: XuexitongAiProtocol;
  models: string[]; has_api_key: boolean; api_key: string;
};
type AiEditorField = "id" | "label" | "base_url" | "api_key" | "models";
const MAX_PROVIDER_MODELS=20;
const MAX_MODEL_CHARS=120;
type AiEditorState = {
  tab: "presets" | "form"; editing: boolean;
  id: string; label: string; base_url: string; protocol: XuexitongAiProtocol;
  models: string[]; modelInput: string; api_key: string;
  errors: Partial<Record<AiEditorField, string>>;
};

const AI_OVERLAY_STYLE: CSSProperties = {
  position: "fixed", inset: 0, zIndex: 10050, display: "flex", alignItems: "center",
  justifyContent: "center", padding: 18, background: "rgba(7,12,14,.62)",
};
const AI_DIALOG_STYLE: CSSProperties = {
  display: "flex", flexDirection: "column", width: "min(540px,100%)",
  maxHeight: "calc(100dvh - 36px)", overflow: "auto", borderRadius: 14,
  border: "1px solid var(--line)", background: "var(--panel-raised)", color: "var(--text)",
  boxShadow: "0 24px 64px rgba(0,0,0,.42)",
};
const AI_INPUT_STYLE: CSSProperties = {
  width: "100%", minWidth: 0, minHeight: 34, padding: "6px 10px", borderRadius: 9,
  border: "1px solid var(--line)", background: "var(--panel)", color: "var(--text)",
  font: "inherit", fontSize: 13,
};
const AI_FIELD_STYLE: CSSProperties = {
  display: "grid", gap: 6, minWidth: 0, color: "var(--muted)", fontSize: 12, lineHeight: 1.5,
};
const AI_HINT_STYLE: CSSProperties = {margin: 0, color: "var(--muted)", fontSize: 11, lineHeight: 1.5};
const AI_FIELD_ERROR_STYLE: CSSProperties = {margin: 0, color: "#c0392b", fontSize: 11, lineHeight: 1.5};
const AI_DIALOG_HEAD_STYLE: CSSProperties = {
  display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10,
  padding: "14px 16px", borderBottom: "1px solid var(--line)", fontSize: 13,
};
const AI_TABS_STYLE: CSSProperties = {
  display: "flex", gap: 6, padding: "10px 16px 0", borderBottom: "1px solid var(--line)",
};
const AI_TAB_STYLE: CSSProperties = {
  padding: "6px 10px", border: "1px solid transparent", borderBottom: "none",
  borderRadius: "8px 8px 0 0", background: "transparent", color: "var(--muted)",
  font: "inherit", fontSize: 12, cursor: "pointer",
};
const AI_TAB_ACTIVE_STYLE: CSSProperties = {
  ...AI_TAB_STYLE, borderColor: "var(--line)", background: "var(--panel)", color: "var(--text)",
};
const AI_BODY_STYLE: CSSProperties = {display: "grid", gap: 12, padding: 16};
const AI_LIST_STYLE: CSSProperties = {listStyle: "none", margin: 0, padding: 0, display: "grid", gap: 8};
const AI_ROW_STYLE: CSSProperties = {
  display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 10,
  padding: "8px 10px", borderRadius: 10, border: "1px solid var(--line)", background: "var(--panel)",
};
const AI_ROW_ACTIVE_STYLE: CSSProperties = {...AI_ROW_STYLE, borderColor: "var(--accent)"};
const AI_ROW_MAIN_STYLE: CSSProperties = {
  display: "grid", gap: 2, minWidth: 0, fontSize: 12, lineHeight: 1.5, wordBreak: "break-word",
};
const AI_FOOT_STYLE: CSSProperties = {
  display: "flex", alignItems: "center", justifyContent: "flex-end", gap: 8,
  padding: "12px 16px", borderTop: "1px solid var(--line)",
};
const AI_MODEL_ROW_STYLE: CSSProperties = {display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap"};
const AI_CHIPS_STYLE: CSSProperties = {display: "flex", flexWrap: "wrap", gap: 6};
const AI_CHIP_STYLE: CSSProperties = {
  display: "inline-flex", alignItems: "center", gap: 4, padding: "2px 8px", borderRadius: 999,
  border: "1px solid var(--line)", background: "var(--soft-accent)", color: "var(--text)", fontSize: 11,
};
const AI_CHIP_BUTTON_STYLE: CSSProperties = {
  border: "none", background: "transparent", color: "var(--muted)", cursor: "pointer",
  font: "inherit", fontSize: 12, lineHeight: 1, padding: 0,
};
const AI_QUICK_STYLE: CSSProperties = {
  display: "grid", gap: 9, padding: "11px 12px", borderRadius: 12,
  border: "1px solid color-mix(in srgb, var(--accent) 34%, var(--line))",
  background: "color-mix(in srgb, var(--accent) 7%, var(--panel))",
};
const AI_QUICK_HEAD_STYLE: CSSProperties = {
  display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap",
  fontSize: 13, lineHeight: 1.4,
};
const AI_QUICK_BADGE_STYLE: CSSProperties = {
  padding: "1px 7px", borderRadius: 999, background: "var(--soft-accent)",
  color: "var(--muted)", fontSize: 10, fontWeight: 500,
};
const AI_QUICK_ROW_STYLE: CSSProperties = {
  display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap",
};
const AI_READY_STYLE: CSSProperties = {
  display: "flex", alignItems: "center", gap: 7, margin: 0, padding: "7px 10px",
  borderRadius: 9, background: "var(--soft-accent)", color: "var(--muted)",
  fontSize: 12, lineHeight: 1.5,
};
const AI_DETAILS_STYLE: CSSProperties = {
  border: "1px solid var(--line)", borderRadius: 10, background: "var(--panel)",
};
const AI_SUMMARY_STYLE: CSSProperties = {
  padding: "8px 10px", color: "var(--muted)", fontSize: 12, cursor: "pointer",
};
const isHttpsUrl = (value: string): boolean => {
  try {
    return new URL(value).protocol === "https:";
  } catch {
    return false;
  }
};
const sameHost = (left: string, right: string): boolean => {
  try {
    return new URL(left).host === new URL(right).host;
  } catch {
    return left === right;
  }
};

const draftFromProvider = (provider: XuexitongAiProvider): AiProviderDraft => ({
  id: provider.id, label: provider.label, base_url: provider.base_url,
  protocol: provider.protocol ?? "openai",
  models: Array.isArray(provider.models) ? [...provider.models] : [],
  has_api_key: provider.has_api_key, api_key: "",
});

/** 只有本次真的输入了密钥才上行；空串等于「保留已存密钥」。 */
const inputFromDraft = (draft: AiProviderDraft): XuexitongAiProviderInput => {
  const key = draft.api_key.trim();
  return {
    id: draft.id, label: draft.label.trim(), base_url: draft.base_url.trim(),
    protocol: draft.protocol, models: [...draft.models], ...(key ? {api_key: key} : {}),
  };
};

/** 列表只露出主机名，路径与查询串打码，避免整条地址铺满面板。 */
const maskBaseUrl = (value: string): string => {
  if (!value) return "—";
  try {
    const parsed = new URL(value);
    return parsed.protocol + "//" + parsed.host + (parsed.pathname && parsed.pathname !== "/" ? "/…" : "");
  } catch {
    const host = value.replace(/^[a-z]+:\/\//i, "").split("/")[0];
    return host ? host + "…" : value;
  }
};

/** A provider id is an internal key; derive one when the user leaves it blank. */
const suggestProviderId = (label: string, baseUrl: string, taken: Iterable<string>): string => {
  const slug = (value: string): string => value.trim().toLocaleLowerCase()
    .replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "");
  let base = slug(label);
  if (!/^[a-z]/.test(base)) {
    try {
      base = slug(new URL(baseUrl).hostname.replace(/\./g, "-"));
    } catch {
      base = "";
    }
  }
  if (!/^[a-z]/.test(base)) base = "provider";
  base = base.slice(0, 28);
  const used = new Set(taken);
  let id = base;
  let suffix = 2;
  while (used.has(id)) {
    id = (base.slice(0, 26) + "-" + suffix).slice(0, 32);
    suffix += 1;
  }
  return id;
};

const createEditorState = (): AiEditorState => ({
  tab: "presets", editing: false, id: "", label: "", base_url: "", protocol: "openai",
  models: [], modelInput: "", api_key: "", errors: {},
});

export function XuexitongAiSettingsPanel({desktop,onEvent}:{
  desktop:boolean;onEvent:TaskRecorder;
}){
  const [ai,setAi]=useState<XuexitongAiSettings|null>(null);
  const [aiEnabled,setAiEnabled]=useState(false);
  const [aiProviderId,setAiProviderId]=useState("");
  const [aiModel,setAiModel]=useState("");
  const [aiProviders,setAiProviders]=useState<AiProviderDraft[]>([]);
  const [aiEditor,setAiEditor]=useState<AiEditorState|null>(null);
  const [aiNotice,setAiNotice]=useState("");
  const [busy,setBusy]=useState("");
  const [aiError,setAiError]=useState("");
  const [editorError,setEditorError]=useState("");
  const [catalogStatus,setCatalogStatus]=useState("");
  const [gettingModels,setGettingModels]=useState(false);
  const [quickKey,setQuickKey]=useState("");
  const [quickError,setQuickError]=useState("");
  const [aiTest,setAiTest]=useState<{tone:"idle"|"busy"|"ok"|"error";text:string}>({tone:"idle",text:""});
  const [editorTest,setEditorTest]=useState<{tone:"idle"|"busy"|"ok"|"error";text:string}>({tone:"idle",text:""});
  const catalogRequest=useRef(0);
  const saving=useRef(false);
  const mounted=useRef(true);
  // 用户手改过的 AI 表单不被后台刷新覆盖。
  const aiEdited=useRef(false);
  const aiDialogRef=useRef<HTMLDivElement|null>(null);
  const aiLabelInput=useRef<HTMLInputElement|null>(null);
  const applyAiSettings=useCallback((next:XuexitongAiSettings)=>{
    setAi(next);
    setAiEnabled(next.enabled);
    setAiProviderId(next.provider_id??"");
    setAiModel(next.model??"");
    setAiProviders((next.providers??[]).map(draftFromProvider));
  },[]);
  const loadAi=useCallback(async()=>{
    if(!desktop) return;
    try{
      const next=await xuexitongAiSettingsGet();
      if(!mounted.current) return;
      setAi(next); setAiError("");
      // 用户正在编辑时只更新密钥/presets 等只读信息，不回灌表单。
      if(!aiEdited.current) applyAiSettings(next);
    }catch(error){
      if(mounted.current) setAiError(describeError(error));
    }
  },[desktop,applyAiSettings]);
  useEffect(()=>{
    mounted.current=true;
    return()=>{ mounted.current=false; catalogRequest.current+=1; };
  },[]);

  useEffect(()=>{
    void loadAi();
  },[loadAi]);

  const aiEditorOpen=aiEditor!==null;
  const aiEditorTab=aiEditor?aiEditor.tab:null;
  useEffect(()=>{
    if(!aiEditorOpen) return;
    const release=acquireModalScrollLock();
    const frame=window.requestAnimationFrame(()=>{
      if(aiEditorTab==="form") aiLabelInput.current?.focus();
    });
    return()=>{ window.cancelAnimationFrame(frame); release(); };
  },[aiEditorOpen,aiEditorTab]);

  const saveAi=async(providers=aiProviders,providerId=aiProviderId,model=aiModel,
    options:{enabled?:boolean;closeEditor?:boolean;notice?:string}={})=>{
    if(!desktop||!ai||saving.current) return false;
    saving.current=true;
    setBusy("ai"); setAiError(""); setAiNotice(""); setEditorError("");
    try{
      const payload:XuexitongAiSettingsInput={
        enabled:options.enabled??aiEnabled,
        provider_id:providerId,
        model:model.trim(),
        providers:providers.map(inputFromDraft),
      };
      const next=await xuexitongAiSettingsSave(payload);
      if(!mounted.current) return false;
      aiEdited.current=false;
      applyAiSettings(next);
      if(options.closeEditor){setAiEditor(null);resetCatalog();}
      setAiNotice(options.notice??(options.closeEditor?"提供商已保存。":"AI 设置已保存。"));
      onEvent("保存 AI 设置","success",options.notice??"AI 设置已保存");
      return true;
    }catch(error){
      const text=describeError(error);
      if(mounted.current){if(options.closeEditor)setEditorError(text);else setAiError(text);}
      onEvent("保存 AI 设置","warning",text);
      return false;
    }finally{
      saving.current=false;
      if(mounted.current) setBusy("");
    }
  };

  const aiQuickPreset=ai?.presets.find(preset=>preset.id==="deepseek")??ai?.presets[0]??null;
  const aiQuickProvider=aiQuickPreset
    ?aiProviders.find(provider=>provider.id===aiQuickPreset.id)
      ??aiProviders.find(provider=>sameHost(provider.base_url,aiQuickPreset.base_url))
      ??null
    :null;
  const aiQuickModels=aiQuickProvider&&aiQuickProvider.models.length>0
    ?aiQuickProvider.models
    :aiQuickPreset?.models??[];
  const aiQuickReady=Boolean(aiQuickPreset&&aiQuickProvider?.has_api_key&&aiEnabled
    &&aiProviderId===aiQuickProvider.id);
  const aiQuickVisible=Boolean(desktop&&ai&&aiQuickPreset&&!aiQuickReady);

  /** 主流程：只让用户粘贴 Key，模型直接用预置目录，不因 /models 失败卡住。 */
  const quickSave=async()=>{
    const preset=aiQuickPreset;
    if(!preset||saving.current)return;
    const key=quickKey.trim();
    if(!key&&!aiQuickProvider?.has_api_key){setQuickError("请先粘贴 API Key。");return;}
    if(key.length>400||/[^\x20-\x7e]/.test(key)){setQuickError("API Key 不能包含换行或中文，最多 400 位。");return;}
    const models=aiQuickModels.length>0?[...aiQuickModels]:[...preset.models];
    if(models.length===0){setQuickError("该预置提供商没有可用模型，请改用高级配置。");return;}
    setQuickError("");
    const providerId=aiQuickProvider?.id??preset.id;
    const draft:AiProviderDraft={
      id:providerId,label:aiQuickProvider?.label||preset.label,
      base_url:aiQuickProvider?.base_url||preset.base_url,
      protocol:aiQuickProvider?.protocol??preset.protocol??"openai",
      models,has_api_key:aiQuickProvider?.has_api_key??false,api_key:key,
    };
    const providers=aiQuickProvider
      ?aiProviders.map(item=>item.id===providerId?draft:item)
      :[...aiProviders,draft];
    const ok=await saveAi(providers,providerId,models[0]??"",{
      enabled:true,notice:preset.label+" 已配置并启用。",
    });
    if(ok){setQuickKey("");setQuickError("");}
  };

  const toggleAiEnabled=(next:boolean)=>{
    aiEdited.current=true;
    setAiEnabled(next);
    if(aiProviders.length===0){
      setAiNotice(next?"请先粘贴 DeepSeek API Key，再启用 AI 答题。":"");
      return;
    }
    void saveAi(aiProviders,aiProviderId,aiModel,{
      enabled:next,notice:next?"AI 辅助已启用。":"AI 辅助已关闭。",
    });
  };

  const selectAiProvider=(id:string)=>{
    aiEdited.current=true;
    setAiTest({tone:"idle",text:""});
    setAiProviderId(id);
    const provider=aiProviders.find(item=>item.id===id);
    const nextModel=provider?.models[0]??"";
    setAiModel(nextModel);
    void saveAi(aiProviders,id,nextModel,{notice:"已切换到 "+(provider?.label||id)+"。",});
  };

  const selectAiModel=(model:string)=>{
    aiEdited.current=true;
    setAiTest({tone:"idle",text:""});
    setAiModel(model);
    void saveAi(aiProviders,aiProviderId,model,{
      notice:model?"已使用模型 "+model+"。":"已改用默认模型。",
    });
  };

  const removeAiProvider=(id:string)=>{
    aiEdited.current=true;
    const remaining=aiProviders.filter(item=>item.id!==id);
    const nextProvider=aiProviderId===id?remaining[0]??null:aiProviders.find(item=>item.id===aiProviderId)??null;
    const nextProviderId=nextProvider?.id??"";
    const nextModel=nextProvider?.models[0]??"";
    setAiProviders(remaining);
    setAiProviderId(nextProviderId);
    setAiModel(nextModel);
    void saveAi(remaining,nextProviderId,nextModel,{
      enabled:aiEnabled&&remaining.length>0,notice:"提供商已删除。",
    });
  };

  const resetCatalog=()=>{
    catalogRequest.current+=1;
    setGettingModels(false);setCatalogStatus("");
  };
  const openAiEditor=()=>{resetCatalog();setEditorError("");setEditorTest({tone:"idle",text:""});setAiEditor(createEditorState());};

  const openAiProviderEditor=(draft:AiProviderDraft)=>{
    resetCatalog();setEditorError("");setEditorTest({tone:"idle",text:""});
    setAiEditor({
      tab:"form",editing:true,id:draft.id,label:draft.label,base_url:draft.base_url,
      protocol:draft.protocol,models:[...draft.models],modelInput:"",api_key:"",errors:{},
    });
  };

  const closeAiEditor=()=>{if(!saving.current){resetCatalog();setEditorError("");setAiEditor(null);}};

  /** 改字段时顺手清掉该字段的报错，避免旧红字滞留。 */
  const updateAiEditor=(patch:Partial<Pick<AiEditorState,"id"|"label"|"base_url"|"protocol"|"modelInput"|"api_key"|"tab">>)=>{
    if(saving.current)return;
    if("id" in patch||"base_url" in patch||"api_key" in patch||"protocol" in patch||"tab" in patch)resetCatalog();
    setEditorError("");
    setEditorTest({tone:"idle",text:""});
    setAiEditor(current=>{
      if(!current) return current;
      const next:AiEditorState={...current,...patch};
      const errors={...current.errors};
      for(const key of Object.keys(patch)) delete errors[key as AiEditorField];
      next.errors=errors;
      return next;
    });
  };

  const useAiPreset=(preset:XuexitongAiPreset)=>{
    resetCatalog();setEditorError("");
    setAiEditor(current=>{
      const base=current??createEditorState();
      return {
        ...base,tab:"form",editing:false,
        id:preset.id,label:preset.label,base_url:preset.base_url,
        protocol:preset.protocol??"openai",
        models:Array.isArray(preset.models)?[...preset.models]:[],
        modelInput:"",api_key:"",errors:{},
      };
    });
  };

  const appendAiModel=(picked?:string)=>{
    if(saving.current)return;
    setAiEditor(current=>{
      if(!current) return current;
      const value=(picked??current.modelInput).trim();
      const errors={...current.errors};
      delete errors.models;
      if(!value) return {...current,modelInput:"",errors};
      if(current.models.includes(value)) return {...current,modelInput:"",errors};
      if(value.length>MAX_MODEL_CHARS||/\s/.test(value))return {...current,errors:{...errors,models:"模型 ID 不能包含空白，最多 120 个字符。"}};
      if(current.models.length>=MAX_PROVIDER_MODELS)return {...current,errors:{...errors,models:"每个提供商最多保存 20 个模型。"}};
      return {...current,models:[...current.models,value],modelInput:"",errors};
    });
  };

  const removeAiModel=(value:string)=>{
    setAiEditor(current=>current?{...current,models:current.models.filter(model=>model!==value)}:null);
  };

  const appendPresetModels=(preset:XuexitongAiPreset)=>{
    setAiEditor(current=>{
      if(!current)return current;
      const models=[...current.models];
      for(const model of preset.models){
        if(models.length>=MAX_PROVIDER_MODELS)break;
        if(!models.includes(model))models.push(model);
      }
      return {...current,models};
    });
    setCatalogStatus(preset.label+" 的预置模型已填入，可直接保存。");
  };

  const fetchAiModels=async()=>{
    if(!aiEditor||gettingModels||saving.current||!desktop)return;
    const baseUrl=aiEditor.base_url.trim(),key=aiEditor.api_key.trim();
    const id=aiEditor.id.trim()||suggestProviderId(aiEditor.label,baseUrl,aiProviders.map(provider=>provider.id));
    const errors:AiEditorState["errors"]={};
    if(!isHttpsUrl(baseUrl))errors.base_url="请填写合法的 HTTPS API 地址。";
    if(!key&&!aiEditingKeySaved)errors.api_key="请输入 API 密钥后再获取模型。";
    if(Object.keys(errors).length){setAiEditor({...aiEditor,errors:{...aiEditor.errors,...errors}});return;}
    const matchingPreset=(ai?.presets??[]).find(preset=>sameHost(preset.base_url,baseUrl))??null;
    const fallbackModels=matchingPreset?.models??[];
    const mergeModels=(models:string[])=>{
      if(models.length===0)return;
      setAiEditor(current=>{
        if(!current)return current;
        const merged=[...current.models];
        for(const model of models){
          if(merged.length>=MAX_PROVIDER_MODELS)break;
          if(!merged.includes(model))merged.push(model);
        }
        return {...current,models:merged};
      });
    };
    const seq=++catalogRequest.current;
    setGettingModels(true);setCatalogStatus("");
    try{
      const {models}=await xuexitongAiModelsList({id,base_url:baseUrl,protocol:aiEditor.protocol,...(key?{api_key:key}:{})});
      if(!mounted.current||catalogRequest.current!==seq)return;
      if(!models.length){
        mergeModels(fallbackModels);
        setCatalogStatus(fallbackModels.length>0
          ?"未返回模型列表，已填入 "+(matchingPreset?.label??"预置")+" 的 "+fallbackModels.length+" 个内置模型，可直接保存。"
          :"提供商未返回可用模型，可手动填写模型 ID。");
        return;
      }
      mergeModels(models);
      setCatalogStatus("已获取 "+models.length+" 个模型，已合并到模型目录（最多 "+MAX_PROVIDER_MODELS+" 个）。");
    }catch(error){
      if(mounted.current&&catalogRequest.current===seq){
        mergeModels(fallbackModels);
        const fallback=matchingPreset&&fallbackModels.length>0
          ?" 已填入 "+matchingPreset.label+" 的 "+fallbackModels.length+" 个内置模型，可直接保存；若答题仍失败，请检查密钥。"
          :(aiEditor.models.length>0?" 已保留 "+aiEditor.models.length+" 个现有模型，可直接保存。":" 可手动填写模型 ID。");
        setCatalogStatus(describeError(error)+fallback);
      }
    }finally{
      if(mounted.current&&catalogRequest.current===seq)setGettingModels(false);
    }
  };

  /** 真正发一次最小对话请求，验证地址、密钥和模型三者是否可用。 */
  const testConnectivity=async(mode:"main"|"editor")=>{
    if(!desktop||busy==="ai")return;
    const report=mode==="editor"?setEditorTest:setAiTest;
    let provider:{id:string;label:string;base_url:string;protocol:XuexitongAiProtocol;models:string[];api_key?:string};
    let model="";
    if(mode==="editor"){
      if(!aiEditor)return;
      const baseUrl=aiEditor.base_url.trim();
      if(!isHttpsUrl(baseUrl)){report({tone:"error",text:"请填写合法的 HTTPS API 地址。"});return;}
      const key=aiEditor.api_key.trim();
      const stored=aiProviders.find(item=>item.id===aiEditor.id)?.has_api_key??false;
      if(!key&&!stored){report({tone:"error",text:"请输入 API 密钥后再测试。"});return;}
      const id=/^[a-z][a-z0-9_-]{0,31}$/.test(aiEditor.id.trim())?aiEditor.id.trim():"probe";
      model=aiEditor.modelInput.trim()||aiEditor.models[0]||"";
      provider={id,label:aiEditor.label.trim()||id,base_url:baseUrl,
        protocol:aiEditor.protocol,models:[...aiEditor.models],...(key?{api_key:key}:{})};
    }else{
      const item=aiProviders.find(entry=>entry.id===aiProviderId)??aiProviders[0];
      if(!item){report({tone:"error",text:"请先添加一个提供商。"});return;}
      if(!item.has_api_key&&!item.api_key){report({tone:"error",text:"该提供商还没有保存 API 密钥。"});return;}
      model=aiModel.trim()||item.models[0]||"";
      provider={id:item.id,label:item.label,base_url:item.base_url,protocol:item.protocol,
        models:[...item.models],...(item.api_key?{api_key:item.api_key}:{})};
    }
    report({tone:"busy",text:"正在发起一次最小请求…"});
    try{
      const result=await xuexitongAiTest({...provider,...(model?{model}:{})});
      if(!mounted.current)return;
      report({tone:"ok",text:"连接成功 · "+result.model+" · "+result.latency_ms+" ms"+(result.reply?" · 回复 "+result.reply:"")});
      onEvent("测试 AI 连通性","success","连接成功");
    }catch(error){
      if(!mounted.current)return;
      const text=describeError(error);
      report({tone:"error",text});
      onEvent("测试 AI 连通性","warning",text);
    }
  };

  /** 提供商弹窗里的保存直接写入后端，失败时保留输入。 */
  const submitAiEditor=()=>{
    if(!aiEditor||saving.current) return;
    const errors:Partial<Record<AiEditorField,string>>={};
    const label=aiEditor.label.trim();
    if(!label) errors.label="请填写显示名称";
    else if(label.length>40) errors.label="显示名称最多 40 个字符";
    let id=aiEditor.id.trim();
    if(!id&&!aiEditor.editing)
      id=suggestProviderId(label,aiEditor.base_url,aiProviders.map(provider=>provider.id));
    if(!id) errors.id="无法自动生成标识，请手动填写";
    else if(!AI_PROVIDER_ID_PATTERN.test(id)) errors.id="以小写字母开头的标识，仅限小写字母、数字、_ 与 -，最长 32 位";
    else if(!aiEditor.editing&&aiProviders.some(item=>item.id===id)) errors.id="该提供商标识已存在";
    const baseUrl=aiEditor.base_url.trim();
    if(!aiEditor.editing){
      if(!/^https:\/\//i.test(baseUrl)) errors.base_url="API 地址必须以 https:// 开头";
      else if(!isHttpsUrl(baseUrl)) errors.base_url="请填写合法的 https 地址";
    }
    const models=[...new Set([...aiEditor.models,aiEditor.modelInput].map(model=>model.trim()).filter(Boolean))];
    const providerId=aiProviderId||id;
    if(models.length>MAX_PROVIDER_MODELS)errors.models="每个提供商最多保存 20 个模型。";
    else if(models.some(model=>model.length>MAX_MODEL_CHARS||/\s/.test(model)))errors.models="模型 ID 不能包含空白，最多 120 个字符。";
    else if(aiEnabled&&providerId===id&&!aiModel&&!models.length)errors.models="AI 已启用，请至少添加一个模型。";
    const key=aiEditor.api_key.trim();
    if(key.length>400||/[^\x20-\x7e]/.test(key))errors.api_key="API 密钥须为不含换行的有效字符，最多 400 位。";
    if(Object.keys(errors).length>0){ setAiEditor({...aiEditor,errors}); return; }
    const existing=aiProviders.find(item=>item.id===id)??null;
    const draft:AiProviderDraft={
      id,
      label,
      // 编辑时地址与协议不可改，永远沿用原值。
      base_url:aiEditor.editing&&existing?existing.base_url:baseUrl,
      protocol:aiEditor.editing&&existing?existing.protocol:aiEditor.protocol,
      models,
      has_api_key:existing?existing.has_api_key:false,
      api_key:aiEditor.api_key.trim(),
    };
    const providers=existing?aiProviders.map(item=>item.id===id?draft:item):[...aiProviders,draft];
    const chosenModel=providerId===id&&models.length>0&&!models.includes(aiModel)?models[0]:aiModel;
    void saveAi(providers,providerId,chosenModel,{closeEditor:true});
  };

  const onAiEditorKeyDown=(event:KeyboardEvent<HTMLDivElement>)=>{
    if(event.key==="Escape"){ event.stopPropagation(); closeAiEditor(); return; }
    if(aiDialogRef.current) trapDialogTab(event,aiDialogRef.current);
  };

  const onAiEditorBackdrop=(event:MouseEvent<HTMLDivElement>)=>{
    if(event.target===event.currentTarget) closeAiEditor();
  };

  const aiSelectedProvider=aiProviders.find(item=>item.id===aiProviderId)??null;
  const aiSelectedModels=aiSelectedProvider?aiSelectedProvider.models:[];
  const aiEditingKeySaved=aiEditor&&aiEditor.editing
    ?(aiProviders.find(item=>item.id===aiEditor.id)?.has_api_key??false)
    :false;
  const aiKeyPlaceholderText=aiEditor&&aiEditor.editing
    ?(aiEditingKeySaved?"已保存（留空表示不修改）":"尚未设置")
    :"输入 API 密钥";
  const aiEditorPreset=aiEditor
    ?(ai?.presets??[]).find(preset=>preset.id===aiEditor.id||sameHost(preset.base_url,aiEditor.base_url))??null
    :null;


  return (<>
    <div className="sf-xxt-auto-block">
      <div className="sf-xxt-auto-block-head">
        <span>AI 答题</span>
        <label className="sf-xxt-auto-check">
          <input type="checkbox" checked={aiEnabled}
            onChange={event=>toggleAiEnabled(event.target.checked)}
            disabled={!desktop||!ai||busy==="ai"||aiProviders.length===0}/>启用 AI 辅助
        </label>
      </div>
      <p className="sf-muted">密钥只保存在本机，不会回显。日常使用只需粘贴 Key。</p>
      {aiQuickVisible&&aiQuickPreset&&<div style={AI_QUICK_STYLE}>
        <div style={AI_QUICK_HEAD_STYLE}>
          <strong>一键使用 {aiQuickPreset.label}</strong>
          <span style={AI_QUICK_BADGE_STYLE}>推荐 · 免获取模型</span>
        </div>
        <p style={AI_HINT_STYLE}>
          {aiQuickModels.length>0
            ?"已内置 "+aiQuickModels.length+" 个模型，默认 "+aiQuickModels[0]+"，无需联网获取。"
            :"使用服务默认模型，无需联网获取。"}
        </p>
        <div style={AI_QUICK_ROW_STYLE}>
          <input type="password" autoComplete="new-password" maxLength={400}
            aria-label={aiQuickPreset.label+" API Key"}
            style={{...AI_INPUT_STYLE,flex:"1 1 190px"}} value={quickKey}
            onChange={event=>{setQuickKey(event.target.value);if(quickError)setQuickError("");}}
            onKeyDown={event=>{
              if(event.key==="Enter"){event.preventDefault();void quickSave();}
            }}
            placeholder={aiQuickProvider?.has_api_key?"已保存（留空可直接启用）":"粘贴 sk-... API Key"}/>
          <button type="button" disabled={!desktop||busy==="ai"
            ||(!quickKey.trim()&&!aiQuickProvider?.has_api_key)}
            onClick={()=>void quickSave()}>
            {busy==="ai"?"正在保存…":aiQuickProvider?.has_api_key?"启用":"保存并启用"}
          </button>
        </div>
        {aiQuickProvider?.has_api_key&&<p style={AI_HINT_STYLE}>密钥已保存，留空可直接启用；输入新 Key 会覆盖旧密钥。</p>}
        {quickError&&<p style={AI_FIELD_ERROR_STYLE} role="alert">{quickError}</p>}
      </div>}
      {aiQuickReady&&aiQuickPreset&&<p style={AI_READY_STYLE}>
        <strong>{aiQuickPreset.label} 已启用</strong>
        <span>当前模型：{aiModel||aiQuickModels[0]||"—"}</span>
      </p>}
      {aiProviders.length===0
        ? <p className="sf-muted">需要其他 OpenAI 兼容服务？使用下方「添加其他提供商」。</p>
        : <details style={AI_DETAILS_STYLE}>
            <summary style={AI_SUMMARY_STYLE}>
              已配置 {aiProviders.length} 个提供商
              {aiSelectedProvider?" · "+(aiSelectedProvider.label||aiSelectedProvider.id):""}
            </summary>
            <ul style={{...AI_LIST_STYLE,padding:"0 9px 9px"}}>
              {aiProviders.map(provider=>{
                const selected=provider.id===aiProviderId;
                return <li key={provider.id} style={selected?AI_ROW_ACTIVE_STYLE:AI_ROW_STYLE}>
                  <label style={AI_ROW_MAIN_STYLE}>
                    <span style={{display:"flex",alignItems:"center",gap:6}}>
                      <input type="radio" name="xxt-ai-provider" checked={selected}
                        disabled={!desktop||busy==="ai"}
                        onChange={()=>selectAiProvider(provider.id)}/>
                      <strong>{provider.label||provider.id}</strong>
                    </span>
                    <span className="sf-muted">
                      {maskBaseUrl(provider.base_url)} · {provider.models.length>0?provider.models.length+" 个模型":"暂无模型"}
                      {provider.has_api_key?" · 密钥已保存":" · 密钥未设置"}
                    </span>
                  </label>
                  <span className="actions">
                    <button type="button" className="secondary" disabled={!desktop||busy==="ai"}
                      onClick={()=>openAiProviderEditor(provider)}>编辑</button>
                    <button type="button" className="secondary" disabled={!desktop||busy==="ai"}
                      onClick={()=>removeAiProvider(provider.id)}>删除</button>
                  </span>
                </li>;
              })}
            </ul>
          </details>}
      {aiSelectedProvider&&<div className="sf-settings-row">
        <label htmlFor="xxt-ai-model" style={{gridColumn:"1 / -1"}}>模型
          {aiSelectedModels.length===0
            ? <span className="sf-muted">该提供商还没有模型，请编辑配置</span>
            : <select id="xxt-ai-model" value={aiModel} disabled={!desktop||busy==="ai"}
                onChange={event=>selectAiModel(event.target.value)}>
                <option value="">默认（{aiSelectedModels[0]}）</option>
                {aiModel&&!aiSelectedModels.includes(aiModel)&&<option value={aiModel}>{aiModel}</option>}
                {aiSelectedModels.map((model,index)=>(aiModel||index>0)
                  &&<option key={model} value={model}>{model}</option>)}
              </select>}
        </label>
      </div>}
      <div className="actions">
        {!ai&&aiError&&desktop&&<button type="button" className="secondary" onClick={()=>void loadAi()}>重新读取设置</button>}
        <button type="button" className="secondary"
          disabled={!desktop||!aiSelectedProvider||busy==="ai"||aiTest.tone==="busy"}
          onClick={()=>void testConnectivity("main")}>
          {aiTest.tone==="busy"?"正在测试…":"测试连通性"}
        </button>
        <button type="button" className="secondary" disabled={!desktop||!ai||busy==="ai"}
          onClick={openAiEditor}>添加其他提供商</button>
      </div>
      {aiTest.tone!=="idle"&&<p className={aiTest.tone==="error"?"sf-xxt-auto-error":"sf-muted"}
        role="status" aria-live="polite">{aiTest.text}</p>}
      {aiNotice&&<p className="sf-muted" role="status">{aiNotice}</p>}
      {aiError&&<p className="sf-xxt-auto-error" role="status">{aiError}</p>}
    </div>
    {aiEditor&&<div style={AI_OVERLAY_STYLE} onClick={onAiEditorBackdrop}>
      <div ref={aiDialogRef} role="dialog" aria-modal="true" aria-label={aiEditor.editing?"编辑提供商":"添加提供商"}
        style={AI_DIALOG_STYLE} onKeyDown={onAiEditorKeyDown}>
        <div style={AI_DIALOG_HEAD_STYLE}>
          <strong>{aiEditor.editing?"编辑提供商":"添加提供商"}</strong>
          <button type="button" className="secondary" onClick={closeAiEditor}>关闭</button>
        </div>
        {!aiEditor.editing&&<div style={AI_TABS_STYLE} role="tablist">
          {AI_EDITOR_TABS.map(tab=><button key={tab.id} type="button" role="tab"
            aria-selected={aiEditor.tab===tab.id}
            style={aiEditor.tab===tab.id?AI_TAB_ACTIVE_STYLE:AI_TAB_STYLE}
            onClick={()=>updateAiEditor({tab:tab.id})}>
            {tab.label}
          </button>)}
        </div>}
        {!aiEditor.editing&&aiEditor.tab==="presets"
          ? <div style={AI_BODY_STYLE}>
              {(ai?.presets??[]).length===0
                ? <p className="sf-muted">没有可用的预置提供商，请切到「自定义模型 API」手动填写。</p>
                : <ul style={AI_LIST_STYLE}>
                    {(ai?.presets??[]).map(preset=><li key={preset.id} style={AI_ROW_STYLE}>
                      <div style={AI_ROW_MAIN_STYLE}>
                        <strong>{preset.label}</strong>
                        <span className="sf-muted">
                          {maskBaseUrl(preset.base_url)} · {AI_PROTOCOL_LABELS[preset.protocol]??preset.protocol}
                        </span>
                        <span className="sf-muted">
                          模型：{preset.models.length>0?preset.models.join(" / "):"待填写"}
                        </span>
                      </div>
                      <button type="button" className="secondary"
                        onClick={()=>useAiPreset(preset)}>添加</button>
                    </li>)}
                  </ul>}
            </div>
          : <div style={AI_BODY_STYLE}>
              <label style={AI_FIELD_STYLE} htmlFor="xxt-ai-provider-label">显示名称
                <input id="xxt-ai-provider-label" ref={aiLabelInput} style={AI_INPUT_STYLE} value={aiEditor.label}
                  onChange={event=>updateAiEditor({label:event.target.value})}
                  placeholder="例如 我的网关"/>
                {aiEditor.errors.label&&<span style={AI_FIELD_ERROR_STYLE}>{aiEditor.errors.label}</span>}
              </label>
              <label style={AI_FIELD_STYLE} htmlFor="xxt-ai-provider-id">内部标识（可选）
                <input id="xxt-ai-provider-id" style={AI_INPUT_STYLE}
                  value={aiEditor.id} disabled={aiEditor.editing}
                  onChange={event=>updateAiEditor({id:event.target.value})}
                  placeholder="留空自动生成"/>
                <span style={AI_HINT_STYLE}>仅用于本机区分提供商；留空会根据显示名称或地址自动生成。</span>
                {aiEditor.errors.id&&<span style={AI_FIELD_ERROR_STYLE}>{aiEditor.errors.id}</span>}
              </label>
              <label style={AI_FIELD_STYLE} htmlFor="xxt-ai-provider-base">API 地址
                <input id="xxt-ai-provider-base" style={AI_INPUT_STYLE} value={aiEditor.base_url}
                  disabled={aiEditor.editing}
                  onChange={event=>updateAiEditor({base_url:event.target.value})}
                  placeholder="https://gateway.example/v1"/>
                {aiEditor.errors.base_url&&<span style={AI_FIELD_ERROR_STYLE}>{aiEditor.errors.base_url}</span>}
              </label>
              <label style={AI_FIELD_STYLE} htmlFor="xxt-ai-provider-protocol">API 协议
                <select id="xxt-ai-provider-protocol" style={AI_INPUT_STYLE} value={aiEditor.protocol}
                  disabled={aiEditor.editing}
                  onChange={()=>updateAiEditor({protocol:"openai"})}>
                  <option value="openai">OpenAI Chat Completions</option>
                </select>
              </label>
              <label style={AI_FIELD_STYLE} htmlFor="xxt-ai-provider-key">API 密钥
                <input id="xxt-ai-provider-key" type="password" autoComplete="new-password" maxLength={400}
                  style={AI_INPUT_STYLE} value={aiEditor.api_key}
                  onChange={event=>updateAiEditor({api_key:event.target.value})}
                  placeholder={aiKeyPlaceholderText}/>
                {aiEditor.errors.api_key&&<span style={AI_FIELD_ERROR_STYLE}>{aiEditor.errors.api_key}</span>}
              </label>
              <div style={AI_FIELD_STYLE}>
                <span>模型目录</span>
                <div style={AI_MODEL_ROW_STYLE}>
                  <input style={{...AI_INPUT_STYLE,flex:"1 1 160px"}} value={aiEditor.modelInput}
                    onChange={event=>updateAiEditor({modelInput:event.target.value})}
                    onKeyDown={event=>{
                      if(event.key==="Enter"){ event.preventDefault(); appendAiModel(); }
                    }}
                    placeholder="例如 deepseek-chat"/>
                  <button type="button" className="secondary" disabled={gettingModels||busy==="ai"}
                    onClick={()=>void fetchAiModels()}>{gettingModels?"正在获取…":"自动获取"}</button>
                  <button type="button" className="secondary" disabled={busy==="ai"} onClick={()=>appendAiModel()}>添加</button>
                </div>
                <div style={AI_MODEL_ROW_STYLE}>
                  <span style={AI_HINT_STYLE}>模型目录可留空；DeepSeek 等预置服务可直接使用内置模型。</span>
                  {aiEditorPreset&&aiEditorPreset.models.length>0&&
                    <button type="button" className="secondary" disabled={busy==="ai"}
                      onClick={()=>appendPresetModels(aiEditorPreset)}>填入预置模型</button>}
                </div>
                {catalogStatus&&<span style={AI_HINT_STYLE} role="status">{catalogStatus}</span>}
                {aiEditor.models.length>0
                  ? <div style={AI_CHIPS_STYLE}>
                      {aiEditor.models.map(model=><span key={model} style={AI_CHIP_STYLE}>
                        {model}
                        <button type="button" style={AI_CHIP_BUTTON_STYLE}
                          aria-label={"移除模型 "+model}
                          onClick={()=>removeAiModel(model)}>×</button>
                      </span>)}
                    </div>
                  : <span className="sf-muted">还没有模型，可自动获取、填入预置模型或手动添加。</span>}
                {aiEditor.errors.models&&<span style={AI_FIELD_ERROR_STYLE}>{aiEditor.errors.models}</span>}
              </div>
            </div>}
        {editorError&&<p style={AI_FIELD_ERROR_STYLE} role="alert">{editorError}</p>}
        {editorTest.tone!=="idle"&&<p style={editorTest.tone==="error"?AI_FIELD_ERROR_STYLE:AI_HINT_STYLE}
          role="status" aria-live="polite">{editorTest.text}</p>}
        <div style={AI_FOOT_STYLE}>
          <button type="button" className="secondary"
            style={{marginRight:"auto"}}
            disabled={busy==="ai"||editorTest.tone==="busy"}
            onClick={()=>void testConnectivity("editor")}>
            {editorTest.tone==="busy"?"正在测试…":"测试连通性"}
          </button>
          <button type="button" className="secondary" disabled={busy==="ai"} onClick={closeAiEditor}>取消</button>
          {(aiEditor.editing||aiEditor.tab==="form")
            ? <button type="button" disabled={busy==="ai"} onClick={submitAiEditor}>{busy==="ai"?"正在保存…":"保存提供商"}</button>
            : null}
        </div>
      </div>
    </div>}
  </>);
}
