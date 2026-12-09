import type {Course, Platform} from "./types";

export const platformNames: Record<Platform, string> = {xuexitong: "学习通"};

export type CoursePresentation = {
  status: "cached" | "verified" | "unverified";
  label: string;
  detail: string;
  percent: number | null;
};

export type PlatformProgressOverview = {
  percent:number|null; label:string; detail:string;
  verifiedCount:number; totalCount:number;
};

export function presentCourse(course: Course): CoursePresentation {
  if (course.stale) {
    return {status: "cached", label: "历史缓存待核验", detail: "历史记录仅供参考，请重新同步核验", percent: null};
  }
  const value = course.progress_percent;
  // A numeric progress value alone is not evidence of platform verification.
  if (course.progress_evidence === "server_verified" && typeof value === "number" &&
      Number.isFinite(value) && value >= 0 && value <= 100 && Boolean(course.verified_at)) {
    const detail = course.course_type === "shared"
      ? "已完成视频占比，不代表观看时长"
      : "平台返回的上次核验记录";
    return {status: "verified", label: "服务器已核验", detail, percent: value};
  }
  return {status: "unverified", label: "未核验", detail: "暂无可确认的服务器学习进度", percent: null};
}

export function courseKey(course: Course): string {
  return course.platform + ":" + course.course_id;
}

export function selectedSessionCourse(courses: Course[], selected: Course | null): Course | null {
  return selected ? courses.find(course => courseKey(course) === courseKey(selected)) ?? null : null;
}

/** Describe the actual server-derived measure, not a fictional official total. */
export function courseMetric(course:Course){
 const evidence=presentCourse(course);
 return {...evidence,label:course.course_type==='shared'?'已完成视频占比':'平台记录进度',
   evidenceLabel:evidence.label,
   verifiedAt:course.verified_at??null};
}

/** Incomplete verification never produces an invented platform-wide percentage.
 * Verified courses contribute their own labeled metric; unverified courses are excluded. */
export function platformProgressOverview(courses:Course[]):PlatformProgressOverview{
  const current=courses.filter(course=>!course.stale);
  const metrics=current.map(course=>courseMetric(course));
  const verifiedCount=metrics.filter(metric=>metric.percent!==null).length;
  const totalCount=current.length;
  const complete=totalCount>0&&verifiedCount===totalCount;
  const percent=complete
    ?metrics.reduce((sum,metric)=>sum+(metric.percent??0),0)/totalCount
    :null;
  const label="平台课程进度概览";
  const detail=totalCount===0?"暂无已同步课程":
    percent!==null?`已核验 ${verifiedCount}/${totalCount} 门 · 课程进度均值，非官方总进度`:
    `已核验 ${verifiedCount}/${totalCount} 门 · 总体进度待核验`;
  return {percent,label,detail,verifiedCount,totalCount};
}
