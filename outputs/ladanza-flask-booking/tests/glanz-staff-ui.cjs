const fs=require('node:fs'),assert=require('node:assert/strict'),{JSDOM}=require('jsdom');
const base=new URL('../glanz_booking/',`file://${__filename}`),read=name=>fs.readFileSync(new URL(name,base),'utf8');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const settle=async()=>{for(let i=0;i<5;i++)await tick();};
function fixture(role='owner',enabled=true){
 const slots=[{id:'a'.repeat(32),menu:'サロンドグランツ',instructor:'スタジオ主催',starts_at:'2099-01-04T12:30:00+09:00',capacity:20,duration:180,enabled:true,session:{}},{id:'b'.repeat(32),menu:'個人レッスン 30分',instructor:'村松 樹',starts_at:'2099-01-04T16:00:00+09:00',capacity:1,duration:30,enabled:true,session:{}}];
 const bookings=[{...slots[0],id:'c'.repeat(32),slot_id:slots[0].id,name:'練習 太郎',party_size:2,memo:'電話で受付',status:'confirmed',source:'staff',version:3,history:[],reservation_url:'https://booking.test/glanz/reservation.html?token=test-only'}];
 const state={actor:{id:'tester',name:'テスト担当',role},slots,bookings,intake_enabled:enabled},calls=[],confirms=[];
 const dom=new JSDOM(read('admin.html'),{url:'https://booking.test/glanz/admin',runScripts:'dangerously',beforeParse(w){w.confirm=text=>{confirms.push(text);return true;};w.structuredClone=structuredClone;w.fetch=async(url,options)=>{const body=options?.body?JSON.parse(options.body):null;calls.push({url,options,body});let result;if(url.endsWith('/state'))result=structuredClone(state);else if(url.endsWith('/staff')&&options.method==='GET')result={accounts:[]};else if(url.endsWith('/login'))result={token:'staff.test-only'};else if(url.includes('/bookings')&&options.method==='POST'){result={ok:true,calendar_synced:true};if(url.endsWith('/cancel'))state.bookings[0].status='cancelled';else if(url.endsWith('/bookings')){state.bookings.push({...slots.find(s=>s.id===body.slot_id),...body,id:'d'.repeat(32),status:'confirmed',version:1,source:'staff',history:[]});}else Object.assign(state.bookings[0],body,{version:4});}else result={ok:true};return {ok:true,status:200,json:async()=>result};};}});
 dom.window.eval(read('admin.js'));return {dom,d:dom.window.document,w:dom.window,state,calls,confirms};
}
async function login(t){t.d.querySelector('#password').value='test-only';t.d.querySelector('#enter').click();await settle();}
function change(t,id,value){const element=t.d.querySelector(id);element.value=value;element.dispatchEvent(new t.w.Event('change'));}
(async()=>{
 const t=fixture();await login(t);change(t,'#day','2099-01-04');
 assert(t.d.querySelector('#bookings').textContent.includes('練習 太郎'));
 assert(t.d.querySelector('#slots').textContent.includes('2名 / 定員 20名'));
 change(t,'#teacher-filter','村松 樹');assert(t.d.querySelector('#bookings').textContent.includes('予約なし'));assert.equal(t.d.querySelectorAll('#bookings tbody tr').length,1);
 change(t,'#teacher-filter','');
 t.d.querySelector('#search').value='太郎';t.d.querySelector('#search').dispatchEvent(new t.w.Event('input'));assert(t.d.querySelector('#bookings').textContent.includes('練習 太郎'));
 t.d.querySelector('#new-booking').click();assert.equal(t.d.querySelector('#booking-dialog').hidden,false);
 change(t,'#booking-resource','サロンドグランツ');change(t,'#booking-day','2099-01-04');change(t,'#booking-slot','a'.repeat(32));
 t.d.querySelector('#booking-name').value='<img src=x onerror=alert(1)>';t.d.querySelector('#booking-size').value='3';t.d.querySelector('#save-booking').click();await settle();
 const added=t.calls.find(c=>c.url==='/glanz/api/admin/bookings'&&c.options.method==='POST');assert.equal(added.body.party_size,3);assert(added.body.request_id);assert.equal(t.d.querySelectorAll('img').length,0);assert.equal(t.d.querySelector('#booking-dialog').hidden,true);
 t.d.querySelector('#bookings [data-booking-id="'+'c'.repeat(32)+'"]').click();
 assert.equal(t.d.querySelector('#booking-name').value,'練習 太郎');t.d.querySelector('#booking-name').value='変更済み 太郎';t.d.querySelector('#save-booking').click();await settle();
 const edited=t.calls.find(c=>c.url==='/glanz/api/admin/bookings/'+'c'.repeat(32));assert.equal(edited.body.expected_version,3);assert.equal(edited.body.name,'変更済み 太郎');
 assert.equal(t.w.localStorage.length,0);assert.equal(t.w.sessionStorage.length,0);
 t.d.querySelector('[data-tab=settings]').click();await settle();t.d.querySelector('#new-staff').click();assert.equal(t.d.querySelector('#staff-role'),null);t.d.querySelector('#staff-name').value='受付担当';t.d.querySelector('#staff-username').value='desk-one';assert.equal(t.d.querySelector('#staff-password').required,false);assert(t.d.querySelector('#staff-password').closest('label').hidden);t.d.querySelector('#save-staff').click();await settle();assert.equal(t.calls.find(c=>c.url.endsWith('/staff/invite')&&c.options.method==='POST').body.role,'reception');
 t.d.querySelector('#logout').click();assert(t.d.querySelector('#workspace').hidden);assert.equal(t.d.querySelector('#bookings').children.length,0);t.dom.window.close();
 const preparing=fixture('reception',false);await login(preparing);change(preparing,'#day','2099-01-04');preparing.d.querySelector('#new-booking').click();assert(preparing.d.querySelector('#save-booking').disabled);assert(!preparing.d.querySelector('#launch-notice').hidden);assert(preparing.d.querySelector('#staff-settings').hidden);assert.equal(preparing.d.querySelector('#booking-resource').options.length,6);assert.equal(preparing.calls.filter(c=>c.options.method==='POST').length,0);preparing.dom.window.close();
 const viewer=fixture('viewer');delete viewer.state.bookings[0].reservation_url;await login(viewer);change(viewer,'#day','2099-01-04');assert(viewer.d.querySelector('#new-booking').hidden);viewer.d.querySelector('#bookings .table-detail').click();assert(!viewer.d.querySelector('#slot-detail-dialog').hidden);assert.equal(viewer.d.querySelector('#slot-detail-bookings button'),null);assert.equal(viewer.d.querySelector('#slot-detail-summary button'),null);viewer.dom.window.close();
 const grid=fixture();
 for(let i=0;i<45;i++)grid.state.slots.push({id:(100+i).toString(16).padStart(32,'0'),menu:'個人レッスン 30分',instructor:'大村 尊',starts_at:'2099-01-05T'+String(Math.floor(i/2)).padStart(2,'0')+':'+(i%2?'30':'00')+':00+09:00',capacity:1,duration:30,enabled:true,session:{}});
 grid.state.slots[2].enabled=false;grid.state.slots[3].booking_deadline='2000-01-01T00:00:00+09:00';
 grid.state.bookings.push({...grid.state.slots[1],id:'e'.repeat(32),slot_id:'b'.repeat(32),name:'満席のお客様',party_size:1,status:'confirmed',source:'staff',version:0,history:[]});
 grid.state.bookings.push({...grid.state.bookings[1],id:'f'.repeat(32),name:'取消のお客様',status:'cancelled'});
 await login(grid);change(grid,'#day','2099-01-04');change(grid,'#range-end','2099-01-05');
 const gd=grid.d;assert(gd.querySelector('#bookings .table-count').textContent.includes('全47件'));assert.equal(gd.querySelectorAll('#bookings tbody tr').length,10);
 gd.querySelector('#bookings [aria-label="2ページ目"]').click();await settle();assert(gd.querySelector('#bookings .table-count').textContent.includes('11〜20件'));
 change(grid,'#bookings .table-page-size','25');assert.equal(gd.querySelectorAll('#bookings tbody tr').length,25);assert(gd.querySelector('#bookings .table-count').textContent.includes('1〜25件'));
 change(grid,'#slot-filter','booked');assert.equal(gd.querySelectorAll('#bookings tbody tr').length,2);assert(gd.querySelector('#bookings').textContent.includes('2名 / 定員 20名'));assert(gd.querySelector('#bookings').textContent.includes('1名 / 定員 1名'));assert(!gd.querySelector('#bookings').textContent.includes('取消のお客様'));
 change(grid,'#status-filter','all');assert(gd.querySelector('#bookings').textContent.includes('取消のお客様'));assert(!gd.querySelector('#bookings').textContent.includes('2名 / 定員 1名'));
 change(grid,'#slot-filter','full');assert.equal(gd.querySelectorAll('#bookings tbody tr').length,1);assert(gd.querySelector('#bookings').textContent.includes('満席のお客様'));
 change(grid,'#slot-filter','stopped');assert.equal(gd.querySelectorAll('#bookings tbody tr').length,1);assert(gd.querySelector('#bookings').textContent.includes('受付停止'));
 change(grid,'#slot-filter','ended');assert.equal(gd.querySelectorAll('#bookings tbody tr').length,1);assert(gd.querySelector('#bookings').textContent.includes('受付終了'));
 change(grid,'#slot-filter','available');assert(gd.querySelector('#bookings .table-count').textContent.includes('全44件'));
 change(grid,'#slot-filter','all');change(grid,'#teacher-filter','村松 樹');assert.equal(gd.querySelectorAll('#bookings tbody tr').length,1);
 change(grid,'#teacher-filter','');gd.querySelector('#search').value='取消';gd.querySelector('#search').dispatchEvent(new grid.w.Event('input'));assert.equal(gd.querySelectorAll('#bookings tbody tr').length,1);change(grid,'#status-filter','confirmed');assert(gd.querySelector('#bookings .empty'));
 gd.querySelector('#search').value='';gd.querySelector('#search').dispatchEvent(new grid.w.Event('input'));gd.querySelector('#bookings .table-sort').click();await settle();assert.equal(gd.querySelector('#bookings tbody tr .table-link').textContent,'22:00');
 change(grid,'#range-end','2099-01-03');assert(gd.querySelector('#filter-error').textContent);assert.equal(gd.querySelectorAll('#bookings tbody tr').length,0);
 gd.querySelector('#today').click();assert.equal(gd.querySelector('#day').value,gd.querySelector('#range-end').value);
 gd.querySelector('#next-month').click();assert(gd.querySelector('#day').value.endsWith('-01'));assert(gd.querySelector('#range-end').value>gd.querySelector('#day').value);
 gd.querySelector('#future').click();assert(gd.querySelector('#day').disabled);assert(gd.querySelector('#bookings .table-count').textContent.includes('全47件'));assert.equal(grid.calls.filter(c=>c.options.method==='POST').length,0);
 gd.querySelector('#bookings .table-detail').click();assert(!gd.querySelector('#slot-detail-dialog').hidden);gd.querySelector('#logout').click();assert.equal(gd.querySelector('#slot-detail-summary').textContent,'');assert.equal(gd.querySelector('#slot-detail-bookings').textContent,'');grid.dom.window.close();
 let network=0;
 const demo=new JSDOM(read('admin.html'),{url:'https://booking.test/glanz/admin?demo=1',runScripts:'dangerously',beforeParse(w){w.structuredClone=structuredClone;w.confirm=()=>true;w.fetch=async()=>{network++;throw Error('Practice must never use an API');};}});
 demo.window.eval(read('staff-demo.js'));demo.window.eval(read('admin.js'));await settle();const d=demo.window.document;
 assert(d.querySelector('#launch-notice').textContent.includes('練習画面'));
 d.querySelector('#slot-filter').value='booked';d.querySelector('#slot-filter').dispatchEvent(new demo.window.Event('change'));assert(d.querySelector('#bookings').textContent.includes('練習用のお客様'));
 const first=d.querySelector('#bookings .customer-tag');first.click();d.querySelector('#booking-name').value='練習で変更しました';d.querySelector('#save-booking').click();await settle();assert(d.querySelector('#bookings').textContent.includes('練習で変更しました'));assert.equal(network,0);
 d.querySelector('#bookings .customer-tag').closest('tr').querySelector('.table-detail').click();[...d.querySelector('#slot-detail-bookings').querySelectorAll('button')].find(b=>b.textContent==='キャンセル').click();await settle();assert.equal(network,0);demo.window.close();
 console.log('Glanz staff UI: date ranges, table pagination/sorting, occupancy, cancelled counts, detail/edit, account setup, prelaunch gate, logout and isolated practice passed');
})().catch(e=>{console.error(e);process.exitCode=1;});

