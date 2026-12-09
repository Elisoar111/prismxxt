import {useState} from "react";
import {User} from "lucide-react";
import type {XuexitongSessionAccount} from "../bridge";
import "./AccountDialog.css";

/** Header entry beside the theme toggle: portrait, name, and a way into sign-in. */
export function AccountEntry({account,onOpen}:{
  account:XuexitongSessionAccount|null;onOpen:()=>void;
}){
  const [failedAvatar,setFailedAvatar]=useState("");
  const name=(account?.connected?account.display_name||"":"").trim();
  const source=account?.connected?account.avatar_url||"":"";
  const avatarKey=source?JSON.stringify([account?.uid,source]):"";
  const avatar=avatarKey===failedAvatar?"":source;
  const initials=name?name.slice(-2):"";
  const label=name?`学习通账号：${name}`:account?.connected?"学习通已登录":"登录学习通";
  return <button type="button" className="sf-account-entry" onClick={onOpen}
    title={label} aria-label={label}>
    <span className="sf-account-avatar" aria-hidden="true">
      {avatar?<img src={avatar} alt="" referrerPolicy="no-referrer" onError={()=>setFailedAvatar(avatarKey)}/>
        :initials?<span className="sf-account-initials">{initials}</span>
        :<User size={15}/>}
    </span>
    <span className="sf-account-name">{name||(account?.connected?"已登录":"登录")}</span>
  </button>;
}
