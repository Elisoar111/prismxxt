const test=require("node:test");
const assert=require("node:assert/strict");
const React=require("react");
const {act,create}=require("react-test-renderer");
const load=require("./helpers/load.cjs");

const {CourseCard}=load("ui/CourseCard.tsx");
const {fetchCourses}=load("bridge.ts");
const platform="xuexitong";
const cover="https://p.ananas.chaoxing.com/star3/270_160c/0123456789abcdef.jpg?w=270&h=160";
const baseCourse={platform,course_id:"9:8:7",title:"电路基础",progress_percent:null};
const onInspect=()=>{};
const card=(cover_url)=>React.createElement(CourseCard,{course:{...baseCourse,cover_url},onInspect});
const coverImages=(renderer)=>renderer.root.findAllByType("img");

test("courses.list mapping forwards the normalized cover to the course card",async()=>{
  const transport={async request(message){
    assert.equal(message.operation,"courses.list");
    return {id:message.id,ok:true,data:[{...baseCourse,cover_url:cover}]};
  }};
  const [course]=await fetchCourses(transport,platform);
  assert.equal(course.cover_url,cover);
  const renderer=create(React.createElement(CourseCard,{course,onInspect}));
  const [image]=coverImages(renderer);
  assert.equal(image.props.src,cover);
  assert.equal(image.props.referrerPolicy,"no-referrer");
  assert.equal(image.props.loading,"lazy");
});

test("course-card fallback is scoped to the failing cover URL, not the course",()=>{
  const renderer=create(card(cover));
  const [firstImage]=coverImages(renderer);
  act(()=>firstImage.props.onError());
  assert.equal(coverImages(renderer).length,0);
  assert.equal(renderer.root.findByProps({className:"sf-course-head"}).type,"div");
  act(()=>renderer.update(card(cover)));
  assert.equal(coverImages(renderer).length,0);

  const newCover=cover+"&v=2";
  act(()=>renderer.update(card(newCover)));
  assert.equal(coverImages(renderer)[0].props.src,newCover);
  act(()=>renderer.update(card(cover)));
  assert.equal(coverImages(renderer)[0].props.src,cover);
});

test("absent or stale HTTP covers never make an image request",()=>{
  for(const url of [undefined,cover.replace("https:","http:")]){
    const renderer=create(card(url));
    assert.equal(coverImages(renderer).length,0);
    assert.equal(renderer.root.findByProps({className:"sf-course-head"}).type,"div");
  }
});
