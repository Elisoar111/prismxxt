import {BookOpen} from "lucide-react";
import {useState} from "react";
import type {Course} from "../types";

/** Compact course artwork for list rows; falls back to the platform icon. */
export function CourseThumb({course,size=27}:{course:Course;size?:number}){
  const cover=course.cover_url?.startsWith("https://")?course.cover_url:"";
  const [broken,setBroken]=useState(false);
  return <div className={"sf-recent-thumb sf-recent-cover "+course.platform}>
    {cover&&!broken
      ? <img src={cover} alt="" loading="lazy" referrerPolicy="no-referrer"
          onError={()=>setBroken(true)}/>
      : <BookOpen size={size}/>}
  </div>;
}
