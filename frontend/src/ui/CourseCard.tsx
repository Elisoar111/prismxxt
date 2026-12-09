import {BookOpen,ChevronRight} from "lucide-react";
import {useState} from "react";
import type {Course} from "../types";
import {presentCourse} from "../presentation";
import {platformInfo} from "./registry";

/** Cover, title and entry only: raw platform numbers are not shown as progress. */
export function CourseCard({course,onInspect}:{course:Course;onInspect:(item:Course)=>void}){
  const definition=platformInfo(course.platform);
  const progress=presentCourse(course);
  const cover=course.cover_url?.startsWith("https://")?course.cover_url:"";
  const kind=course.course_type==="shared"?"共享课程":course.course_type==="ai"?"AI 课程":"";
  return <article className={"course-card sf-course-card sf-course-card--"+progress.status}>
    <CourseArtwork key={cover} cover={cover} color={definition?.color??"neutral"}/>
    <div className="sf-course-body">
      <strong title={course.title}>{course.title}</strong>
      {kind?<span className="sf-course-kind">{kind}</span>:null}
    </div>
    <button className="sf-course-open sf-course-details" type="button" onClick={()=>onInspect(course)}>
      进入课程 <ChevronRight size={15}/>
    </button>
  </article>;
}

/** A failed image falls back to the platform icon until the cover URL changes. */
function CourseArtwork({cover,color}:{cover:string;color:string}){
  const [broken,setBroken]=useState(false);
  return cover&&!broken
    ? <div className="sf-course-cover">
        <img src={cover} alt="" loading="lazy" referrerPolicy="no-referrer"
          onError={()=>setBroken(true)}/>
      </div>
    : <div className="sf-course-head">
        <div className={"sf-course-icon sf-provider-"+color}><BookOpen size={19}/></div>
      </div>;
}
