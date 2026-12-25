const {JSDOM}=require('jsdom'),fs=require('fs'),assert=require('assert/strict'),vm=require('vm'),crypto=require('crypto');
const root=require('path').resolve(__dirname,'..')+'/';
const tick=()=>new Promise(r=>setTimeout(r,0));
function make(mode='demo'){
 const dom=new JSDOM(fs.readFileSync(root+'admin.html','utf8'),{url:'https://booking.example/admin'+(mode==='demo'?'?demo=1':''),runScripts:'outside-only'}),w=dom.window;
 const run=code=>new vm.Script(code).runInContext(dom.getInternalVMContext()),get=s=>w.document.querySelector(s),all=s=>[...w.document.querySelectorAll(s)];
 w.HTMLDialogElement.prototype.showModal=function(){this.open=true};w.HTMLDialogElement.prototype.close=function(){this.open=false};w.HTMLElement.prototype.scrollIntoView=function(){};w.confirm=()=>true;w.crypto.randomUUID=crypto.randomUUID;
 let network=0;w.fetch=async()=>{network++;throw Error('Unexpected external request')};
 for(const name of ['admin-practice.js','admin-settings.js','admin-bookings.js','admin-desk.js'])run(fs.readFileSync(root+name,'utf8'));
 const change=(selector,value,type='change')=>{get(selector).value=value;get(selector).dispatchEvent(new w.Event(type,{bubbles:true}))};
 return {dom,w,run,get,all,change,network:()=>network};
}
(async()=>{
 const x=make(),{w,run,get,all,change}=x;await tick();await tick();
 assert.equal(get('#login').classList.contains('hidden'),true);assert.equal(get('#deskOverview').classList.contains('hidden'),false);
 assert.equal(all('#desk-table tbody tr').length,10);assert.match(get('#desk-table').textContent,/全30件/);assert.equal(get('#desk-practice-notice').classList.contains('hidden'),false);
 all('#desk-table .desk-pagination button').find(b=>b.getAttribute('aria-label')==='2ページ目').click();await tick();assert.match(get('#desk-table').textContent,/11〜20件/);assert.match(get('#desk-table').textContent,/練習用のお客様 A/);
 get('[data-period="tomorrow"]').click();await tick();change('#desk-state','booked');assert.equal(all('#desk-table tbody tr').length,2);assert.match(get('#desk-table').textContent,/残り 8名/);
 change('#desk-search','お客様 A','input');assert.equal(all('#desk-table tbody tr').length,1);change('#desk-search','','input');
 get('#desk-table .desk-customer').click();await tick();await tick();assert(get('#desk-editor').open);assert.equal(get('#desk-edit-size').value,'2');
 get('#desk-edit-size').value='3';get('#desk-edit-memo').value='架空の変更テスト';get('#desk-booking-form').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));await tick();await tick();assert(!get('#desk-editor').open);assert.match(get('#desk-table').textContent,/A（3名）/);assert.match(get('#desk-table').textContent,/残り 7名/);
 get('#desk-table .desk-detail-button').click();await tick();assert(get('#desk-detail').open);assert.match(get('#desk-detail-content').textContent,/架空の変更テスト/);get('#desk-detail .desk-danger').click();await tick();await tick();assert(!get('#desk-detail').open);assert.match(get('#desk-table').textContent,/0名 \/ 定員 10名/);change('#desk-cancelled','all');assert.match(get('#desk-table').textContent,/キャンセル済み/);
 // A new private booking and literal rendering of customer-supplied markup.
 get('#desk-add').click();await tick();change('#desk-edit-resource','廣瀬 裕貴');await tick();const start=all('#desk-edit-time option').find(o=>o.value);change('#desk-edit-time',start.value);get('#desk-edit-name').value='<img src=x onerror=alert(1)>';get('#desk-booking-form').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));await tick();await tick();assert.match(get('#desk-table').textContent,/<img/);assert.equal(all('#desk-table img').length,0);
 change('#desk-resource','');change('#desk-state','');const from=get('#desk-from').value;change('#desk-to','2000-01-01');await tick();assert.match(get('#desk-message').textContent,/62日以内/);assert.equal(all('#desk-table tbody tr').length,0);change('#desk-to',from);await tick();
 get('#staffTab').click();await tick();assert.equal(get('#staff-owner-panel').classList.contains('hidden'),false);get('#staff-add').click();get('#staff-edit-name').value='練習スタッフ';get('#staff-edit-username').value='practice-user';get('#staff-edit-password').value='practice-password-only';get('#staff-editor-form').dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}));await tick();await tick();assert.match(get('#staff-list').textContent,/練習スタッフ/);assert.equal(get('#staff-edit-password').value,'');assert.equal(get('#staff-list').textContent.includes('practice-password-only'),false);
 assert.equal(x.network(),0,'practice edits and staff settings must never reach live endpoints');
 get('#managementTab').click();await tick();get('#desk-table .desk-detail-button').click();await tick();assert(get('#desk-detail').open);w.deskLogout(false);assert(!get('#desk-detail').open);assert.equal(get('#desk-detail-content').textContent,'');assert.equal(get('#desk-table').textContent,'');assert.equal(get('#staff-list').textContent,'');assert.equal(run('token'),'');x.dom.window.close();
 // Independent staff sign-in keeps the token in page memory and shows no account management.
 const y=make('real');let calls=[],fail=false,resolveOld=null;
 y.w.fetch=async(url,options={})=>{
  calls.push({url,method:options.method||'GET'});
  if(url==='/api/admin/login'){assert.equal(JSON.parse(options.body).username,'test-staff');return {ok:true,status:200,json:async()=>({token:'ldstaff.test-session'})};}
  if(url==='/api/admin/settings')return {ok:true,status:200,json:async()=>({...y.run('defaultConfig()'),actor:{name:'テスト スタッフ',role:'reception'},revision:'v1'})};
  if(fail)return {ok:false,status:503,json:async()=>({detail:'読み込みに失敗しました'})};
  if(url.startsWith('/api/admin/desk?')){const p=new URL(url,'https://booking.example').searchParams;return {ok:true,status:200,json:async()=>({from:p.get('from'),to:p.get('to'),rows:[],bookings:[],updated_at:new Date().toISOString()})};}
  throw Error('Unexpected '+url);
 };
 y.change('#loginKind','staff');assert.equal(y.get('#staffUsernameLabel').classList.contains('hidden'),false);y.get('#staffUsername').value='test-staff';y.get('#password').value='password-for-fixture';y.get('#loginBtn').click();await tick();await tick();assert.equal(y.run('token'),'ldstaff.test-session');assert.equal(y.get('#password').value,'');assert.equal(y.w.localStorage.length,0);assert.equal(y.w.sessionStorage.length,0);y.get('#staffTab').click();await tick();assert(y.get('#staff-owner-panel').classList.contains('hidden'));assert(!y.get('#staff-password-form').classList.contains('hidden'));assert(!calls.some(c=>c.url==='/api/admin/staff'));
 fail=true;await y.w.loadDesk();assert.match(y.get('#desk-message').textContent,/読み込みに失敗/);assert.equal(y.get('#desk-table').textContent,'');
 // A slow response from a previous range must not replace the current range.
 y.w.fetch=url=>{const p=new URL(url,'https://booking.example').searchParams,from=p.get('from');if(from==='2027-02-01')return new Promise(r=>resolveOld=r);return Promise.resolve({ok:true,status:200,json:async()=>({from,rows:[],bookings:[],updated_at:new Date().toISOString()})});};
 y.get('#desk-from').value=y.get('#desk-to').value='2027-02-01';const old=y.w.loadDesk();y.get('#desk-from').value=y.get('#desk-to').value='2027-02-02';await y.w.loadDesk();resolveOld({ok:true,status:200,json:async()=>({from:'2027-02-01',rows:[],bookings:[],updated_at:new Date().toISOString()})});await old;assert.equal(y.run('deskData.from'),'2027-02-02');y.dom.window.close();
 console.log('PASS: 30-slot table, pagination, filters, names, occupancy after edit/cancel, details, safe rendering, input errors, staff account form, isolated practice, staff login, no token persistence, logout clearing and stale responses');
})().catch(e=>{console.error(e);process.exitCode=1});
