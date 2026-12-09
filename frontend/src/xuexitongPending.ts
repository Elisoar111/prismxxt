type PendingSummary={pending:number;truncated:boolean;errors:number};
type ChapterCoverage={checked_chapters:number;pending_chapters:number};
export type XuexitongPendingScan=PendingSummary&(
  {source:"course_counter"}|({source?:"chapter_scan"}&ChapterCoverage)
);

const isCount=(value:unknown):value is number=>typeof value==="number"&&Number.isSafeInteger(value)&&value>=0;

export function isXuexitongPendingScan(value:unknown):value is XuexitongPendingScan{
  if(!value||typeof value!=="object")return false;
  const {pending,checked_chapters,pending_chapters,truncated,errors,source}=
    value as Partial<PendingSummary&ChapterCoverage>&{source?:unknown};
  if(!isCount(pending)||!isCount(errors)||typeof truncated!=="boolean")return false;
  // Only an explicitly complete platform counter establishes a course-wide total, including zero.
  if(source==="course_counter")return errors===0&&!truncated;
  return (source===undefined||source==="chapter_scan")
    &&isCount(checked_chapters)&&isCount(pending_chapters)&&checked_chapters+errors<=pending_chapters
    &&(pending===0||checked_chapters>0);
}
