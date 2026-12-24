const {JSDOM}=require('jsdom'),fs=require('fs'),path=require('path'),assert=require('assert/strict'),vm=require('vm');
const base=path.resolve(__dirname,'..'),tick=()=>new Promise(r=>setImmediate(r));
const start='2030-01-07T13:00:00+09:00',slot={id:1,starts_at:start,available:true,capacity:1,remaining:1,duration_minutes:30};
function setup(params={},fetcher){
  const q=new URLSearchParams({source:'line',line_booking:'1',menu:'個人レッスン 30分',instructor:'大村 友恵',starts_at:start,...params});
  const dom=new JSDOM(fs.readFileSync(path.join(base,'index.html'),'utf8'),{url:'https://booking.example.com/?'+q,runScripts:'outside-only'});
  let requests=[];const w=dom.window;
  w.fetch=async(url,options)=>{requests.push({url,options});assert(!options?.method,'Selecting in LINE must not create bookings');return fetcher?fetcher(url,options):{ok:true,json:async()=>[slot]}};
  for(const script of w.document.querySelectorAll('script')){
    const code=script.src?fs.readFileSync(path.join(base,new URL(script.src).pathname.slice(1)),'utf8'):script.textContent;
    new vm.Script(code).runInContext(dom.getInternalVMContext());
  }
  return {w,dom,requests,$:s=>w.document.querySelector(s)};
}
(async()=>{
  let e=setup();await tick();assert.equal(e.$('#stepNo').textContent,'03');assert.match(e.$('#summary').textContent,/大村 友恵/);assert.equal(e.$('#name').value,'');assert.equal(e.$('#privacy').checked,false);assert.equal(e.requests.length,1);e.$('#back').click();await tick();assert.equal(e.$('#stepNo').textContent,'02');e.w.close();
  e=setup({menu:'サロン',instructor:'スタジオ主催'});await tick();assert.equal(e.$('#stepNo').textContent,'03');assert.match(e.$('#summary').textContent,/サロン/);e.w.close();
  e=setup({},async()=>({ok:true,json:async()=>[{...slot,available:false}]}));await tick();assert.equal(e.$('#stepNo').textContent,'02');assert.match(e.$('#message').textContent,/現在予約できません/);assert.equal(e.$('#next').disabled,true);e.w.close();
  e=setup({},async()=>({ok:false,json:async()=>({detail:'空き状況を取得できませんでした'})}));await tick();assert.equal(e.$('#stepNo').textContent,'02');assert.match(e.$('#message').textContent,/取得できません/);e.w.close();
  for(const params of [{source:'website'},{line_booking:'0'},{menu:'不正なメニュー'},{menu:'サロン',instructor:'大村 友恵'},{starts_at:'bad-date'}]){
    e=setup(params);await tick();assert.equal(e.$('#stepNo').textContent,'01');assert.equal(e.requests.length,0);e.w.close();
  }
  let finish;e=setup({},()=>new Promise(resolve=>finish=resolve));e.$('#back').click();finish({ok:true,json:async()=>[slot]});await tick();assert.equal(e.$('#stepNo').textContent,'01','Late response must not advance after user goes back');e.w.close();
  console.log('LINE booking UI: prefill, availability recheck, input consent, invalid links, and navigation passed');
})().catch(error=>{console.error(error);process.exit(1)});
