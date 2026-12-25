'use strict';
(() => {
const q = s => document.querySelector(s), all = s => [...document.querySelectorAll(s)];
const base = location.pathname.replace(/\/admin\/?$/, '');
const teachers = ['大村 尊', '大村 友恵', '村松 樹', '別當 純也', '廣瀬 裕貴'];
const salon = 'サロンドグランツ', privateMenu = '個人レッスン 30分';
const roles = {owner:'管理者', reception:'スタッフ', teacher:'担当講師', viewer:'閲覧のみ'};
const demo = window.glanzDemo;
let key = '', data = {slots:[], bookings:[]}, future = false, editing = null, requestId = '', staffEditing = null, accounts = [], focusReturn = null, tablePage = 1, tableLimit = 10, sortDirection = 1;
const today = () => new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Tokyo'}).format(new Date());
const when = value => new Intl.DateTimeFormat('ja-JP', {timeZone:'Asia/Tokyo', month:'numeric', day:'numeric', weekday:'short', hour:'2-digit', minute:'2-digit'}).format(new Date(value));
const resourceName = s => s.instructor === 'スタジオ主催' ? salon : s.instructor;
const canWrite = () => data.actor?.role !== 'viewer';
const owner = () => data.actor?.role === 'owner';
const bookingWrites = () => canWrite() && data.intake_enabled;
const node = (tag, text, cls) => {const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
const say = (text, error=false) => {q('#status').textContent=text;q('#status').className=error?'error':'';};
function options(select, values, blank) {const previous=select.value;select.replaceChildren();if(blank!==undefined)select.append(new Option(blank,''));for(const [value,label] of values)select.append(new Option(label,value));if([...select.options].some(o=>o.value===previous))select.value=previous;}
function resources() {return data.actor?.role==='teacher'?[data.actor.instructor]:[salon,...teachers];}
async function api(path, method='GET', body, auth=true) {
  if(demo)return demo.request(path,method,body);
  const headers={'Content-Type':'application/json'};if(auth)headers.Authorization='Bearer '+key;
  const response=await fetch(base+path,{method,headers,body:body===undefined?undefined:JSON.stringify(body),cache:'no-store'});
  let value;try{value=await response.json();}catch{throw Error('結果を確認できません。一覧を更新してから、もう一度お試しください。');}
  if(!response.ok){if(response.status===401&&auth)logout();throw Error(value.detail||'操作を完了できませんでした。');}return value;
}
async function run(fn, errorTarget) {try{if(errorTarget)q(errorTarget).textContent='';await fn();}catch(e){say(e.message,true);if(errorTarget)q(errorTarget).textContent=e.message;}}
async function busy(button, fn) {if(button.disabled)return;button.disabled=true;try{await fn();}finally{button.disabled=false;}}
function action(parent, label, fn, cls='quiet', disabled=false) {const b=node('button',label,cls);b.type='button';b.disabled=disabled;b.addEventListener('click',()=>run(()=>busy(b,fn)));parent.append(b);return b;}
function openDialog(id) {focusReturn=document.activeElement;q('#'+id).hidden=false;document.body.classList.add('dialog-open');q('#'+id).querySelector('input:not([type=hidden]),select,button')?.focus();}
function closeDialog(id) {q('#'+id).hidden=true;document.body.classList.remove('dialog-open');if(id==='staff-dialog')q('#staff-password').value='';focusReturn?.focus();}
all('[data-close]').forEach(b=>b.addEventListener('click',()=>closeDialog(b.dataset.close)));
document.addEventListener('keydown',event=>{const modal=all('.overlay').find(n=>!n.hidden);if(!modal)return;if(event.key==='Escape'){closeDialog(modal.id);return;}if(event.key==='Tab'){const controls=[...modal.querySelectorAll('button,input,select,textarea,a[href]')].filter(n=>!n.disabled&&!n.closest('[hidden]'));const first=controls[0],last=controls.at(-1);if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}}});
function logout(){setPasswordVisible(false);key='';data={slots:[],bookings:[]};accounts=[];editing=staffEditing=null;all('.overlay').forEach(n=>n.hidden=true);document.body.classList.remove('dialog-open');q('#workspace').hidden=true;q('#login').hidden=false;q('#logout').hidden=true;for(const id of ['bookings','slots','accounts','history','stats','slot-detail-summary','slot-detail-bookings'])q('#'+id).replaceChildren();all('input[type=password]').forEach(n=>n.value='');q('#booking-name').value=q('#booking-memo').value='';q('#who').textContent='スタッフ用の管理画面';say('ログアウトしました。');}
function setTab(tab){all('[data-tab]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.tab===tab)));all('.tab-panel').forEach(n=>n.hidden=n.id!==tab);q('#filters').hidden=tab==='settings';if(tab==='settings'&&owner())run(loadAccounts);}
all('[data-tab]').forEach(b=>b.addEventListener('click',()=>setTab(b.dataset.tab)));
async function refresh(){data=await api('/api/admin/state');q('#workspace').hidden=false;q('#login').hidden=true;q('#logout').hidden=!!demo;q('#who').textContent=data.actor.name+' ／ '+roles[data.actor.role];q('#launch-notice').hidden=demo?false:data.intake_enabled;if(demo)q('#launch-notice').textContent='練習画面です。架空の予約だけを表示しています。操作は実際の予約には反映されません。';q('#staff-settings').hidden=!owner();q('#my-password').hidden=owner()||!!demo;all('.owner-only').forEach(n=>n.hidden=!owner());q('#new-booking').hidden=q('#new-slots').hidden=!canWrite();options(q('#teacher-filter'),resources().map(v=>[v,v]),'すべて');render();say(demo?'練習用の予約を表示しています。':'最新の予約情報を読み込みました。');}
const dateText=value=>new Intl.DateTimeFormat('ja-JP',{timeZone:'Asia/Tokyo',year:'numeric',month:'numeric',day:'numeric',weekday:'short'}).format(new Date(value));
const deadline=s=>new Date(s.booking_deadline||s.starts_at);
function intake(s){const n=occupied(s.id);if(!s.enabled)return {label:'受付停止',className:'muted'};if(deadline(s)<=new Date())return {label:'受付終了',className:'muted'};if(n>=s.capacity)return {label:'満席',className:'warn'};if(!data.intake_enabled)return {label:'切替待ち',className:'muted'};return {label:'受付中',className:''};}
function inView(item){const date=item.starts_at.slice(0,10),dateOK=future?new Date(item.starts_at)>new Date():date>=q('#day').value&&date<=q('#range-end').value;return dateOK&&(!q('#teacher-filter').value||resourceName(item)===q('#teacher-filter').value);}
function occupied(sid){return data.bookings.filter(b=>b.slot_id===sid&&b.status==='confirmed').reduce((n,b)=>n+(b.party_size||1),0);}
function slotMatches(s){const count=occupied(s.id);switch(q('#slot-filter').value){case 'booked':return count>0;case 'available':return s.enabled&&deadline(s)>new Date()&&count<s.capacity;case 'full':return count>=s.capacity;case 'stopped':return !s.enabled;case 'ended':return s.enabled&&deadline(s)<=new Date();default:return true;}}
function render(){
 q('#new-lesson-days').hidden=!canWrite();
 const search=q('#search').value.trim().normalize('NFKC').toLocaleLowerCase(),includeCancelled=q('#status-filter').value==='all';
 const visibleBooking=b=>(includeCancelled||b.status==='confirmed')&&(!search||b.name.normalize('NFKC').toLocaleLowerCase().includes(search));
 const valid=future||!!(q('#day').value&&q('#range-end').value&&q('#day').value<=q('#range-end').value);
 q('#filter-error').textContent=valid?'':'開始日と終了日を確認してください。終了日は開始日以降にしてください。';
 const slots=valid?data.slots.filter(s=>inView(s)&&slotMatches(s)&&(!search||data.bookings.some(b=>b.slot_id===s.id&&visibleBooking(b)))).sort((a,b)=>sortDirection*(a.starts_at.localeCompare(b.starts_at)||a.instructor.localeCompare(b.instructor,'ja'))):[];
 const ids=new Set(slots.map(s=>s.id)),bookings=data.bookings.filter(b=>ids.has(b.slot_id)&&visibleBooking(b)),confirmed=bookings.filter(b=>b.status==='confirmed');
 q('#future').setAttribute('aria-pressed',String(future));q('#day').disabled=q('#range-end').disabled=future;q('#list-title').textContent='予約管理';
 q('#count').textContent=(future?'今後すべて':q('#day').value.replace(/-/g,'/')+'〜'+q('#range-end').value.replace(/-/g,'/'))+' ／ '+slots.length+'枠';q('#stats').replaceChildren();
 for(const [label,value,unit] of [['予約',confirmed.length,'件'],['ご予約人数',confirmed.reduce((n,b)=>n+(b.party_size||1),0),'名'],['表示中の予約枠',slots.length,'枠']]){const card=node('div',undefined,'stat'),number=node('div');number.append(node('strong',String(value)),document.createTextNode(unit));card.append(node('p',label),number);q('#stats').append(card);}
 tablePage=Math.max(1,Math.min(tablePage,Math.ceil(slots.length/tableLimit)||1));
 renderSlotTable(q('#bookings'),slots,'reservations');renderSlotTable(q('#slots'),slots,'availability');
}
function renderSlotTable(container,slots,prefix){
 container.replaceChildren();
 const start=(tablePage-1)*tableLimit,shown=slots.slice(start,start+tableLimit),toolbar=node('div',undefined,'table-toolbar'),limitLabel=node('label','表示件数'),select=node('select');select.setAttribute('aria-label',(prefix==='reservations'?'予約管理':'予約枠')+'の表示件数');select.className='table-page-size';
 for(const count of [10,25,50,100])select.append(new Option(count+'件',String(count)));select.value=String(tableLimit);select.onchange=()=>{tableLimit=+select.value;tablePage=1;render();};limitLabel.append(select);
 toolbar.append(node('p',(slots.length?start+1:0)+'〜'+Math.min(start+tableLimit,slots.length)+'件 ／ 全'+slots.length+'件','table-count'),limitLabel);container.append(toolbar);container.append(node('p','横にスワイプすると、予約者名や空き状況を確認できます。','table-mobile-hint'));
 if(!slots.length){container.append(node('p','この条件の予約枠はありません。期間や先生、お名前を変えて確認できます。','empty'));return;}
 const scroll=node('div',undefined,'management-table-scroll');scroll.tabIndex=0;scroll.setAttribute('role','region');scroll.setAttribute('aria-label','予約管理の一覧表（横にスクロールできます）');
 const table=node('table',undefined,'management-table'),caption=node('caption','予約日・時間・予約者・空き状況の一覧','visually-hidden'),thead=node('thead'),header=node('tr');table.append(caption);
 const dateHeader=node('th');dateHeader.scope='col';dateHeader.setAttribute('aria-sort',sortDirection===1?'ascending':'descending');action(dateHeader,'予約日 '+(sortDirection===1?'↑':'↓'),async()=>{sortDirection*=-1;tablePage=1;render();},'table-sort');header.append(dateHeader);
 for(const label of ['開始時間','予約メニュー','予約者名','受付状況','予約人数 / 定員','操作']){const th=node('th',label);th.scope='col';header.append(th);}thead.append(header);table.append(thead);const tbody=node('tbody');
 for(const s of shown){
  const row=node('tr');row.dataset.slotId=s.id;
  const dayCell=node('td',dateText(s.starts_at),'table-date'),timeCell=node('td',undefined,'table-time');action(timeCell,s.starts_at.slice(11,16),async()=>openSlotDetails(s.id),'table-link');
  const menu=node('td',undefined,'table-menu');menu.append(node('strong',resourceName(s)));if(s.menu===privateMenu)menu.append(node('small','個人レッスン 30分'));else if(s.session?.title)menu.append(node('small',s.session.title));
  const customer=node('td',undefined,'table-customers'),names=node('div',undefined,'customer-tags'),members=data.bookings.filter(b=>b.slot_id===s.id&&(q('#status-filter').value==='all'||b.status==='confirmed'));
  for(const b of members){const label=b.name+'（'+(b.party_size||1)+'名）'+(b.status==='cancelled'?' キャンセル済み':'');const button=action(names,label,async()=>{if(canWrite()&&b.status==='confirmed')openBooking(b);else openSlotDetails(s.id);},'customer-tag'+(b.status==='cancelled'?' cancelled':''));button.dataset.bookingId=b.id;button.title='予約の詳細・変更';}
  if(!members.length)names.append(node('span','予約なし','subtle'));customer.append(names);
  const status=node('td'),state=intake(s);status.append(node('span',state.label,'badge '+state.className));
  const capacity=node('td',undefined,'table-capacity'),n=occupied(s.id),free=Math.max(0,s.capacity-n);capacity.append(node('strong',n+'名 / 定員 '+s.capacity+'名'),node('small',free?'残り '+free+'名':'満席'));
  const controls=node('td'),details=action(controls,'詳細',async()=>openSlotDetails(s.id),'table-detail');details.setAttribute('aria-label',dateText(s.starts_at)+' '+s.starts_at.slice(11,16)+' '+resourceName(s)+'の詳細');
  row.append(dayCell,timeCell,menu,customer,status,capacity,controls);tbody.append(row);
 }table.append(tbody);scroll.append(table);container.append(scroll);
 const pages=Math.ceil(slots.length/tableLimit),pagination=node('nav',undefined,'table-pagination');pagination.setAttribute('aria-label',(prefix==='reservations'?'予約管理':'予約枠')+'のページ切り替え');
 action(pagination,'‹ 前へ',async()=>{tablePage--;render();},'quiet',tablePage===1);
 const numbers=[...new Set([1,tablePage-1,tablePage,tablePage+1,pages])].filter(n=>n>=1&&n<=pages).sort((a,b)=>a-b);let previous=0;
 for(const page of numbers){if(previous&&page-previous>1)pagination.append(node('span','…'));const button=action(pagination,String(page),async()=>{tablePage=page;render();},'quiet');button.setAttribute('aria-label',page+'ページ目');if(page===tablePage)button.setAttribute('aria-current','page');previous=page;}
 action(pagination,'次へ ›',async()=>{tablePage++;render();},'quiet',tablePage===pages);container.append(pagination);
}
function openSlotDetails(sid){
 const slot=data.slots.find(s=>s.id===sid);if(!slot)throw Error('予約枠が見つかりません。一覧を更新してください。');q('#slot-detail-summary').replaceChildren();q('#slot-detail-bookings').replaceChildren();renderSlot(slot,q('#slot-detail-summary'));
 const bookings=data.bookings.filter(b=>b.slot_id===sid).sort((a,b)=>a.status.localeCompare(b.status)||a.name.localeCompare(b.name,'ja'));for(const b of bookings)renderBooking(b,q('#slot-detail-bookings'));if(!bookings.length)q('#slot-detail-bookings').append(node('p','この枠の予約はありません。','empty'));
 openDialog('slot-detail-dialog');
}
function closeSlotDetails(){if(!q('#slot-detail-dialog').hidden)closeDialog('slot-detail-dialog');}
function safeReservationUrl(value){try{const url=new URL(value);return url.origin===location.origin&&url.pathname===base+'/reservation.html'?url.href:null;}catch{return null;}}
function renderBooking(b,target){
 const card=node('article',undefined,'booking-card'+(b.status==='cancelled'?' cancelled':''));card.dataset.bookingId=b.id;
 const top=node('div',undefined,'card-top');top.append(node('p',when(b.starts_at),'when'),node('span',b.status==='confirmed'?'予約済み':'キャンセル済み','badge'+(b.status==='cancelled'?' muted':'')));
 const customer=node('p',b.name,'customer');customer.append(node('small',(b.party_size||1)+'名'));card.append(top,node('h3',resourceName(b)),customer);
 if(b.memo)card.append(node('p',b.memo,'memo'));
 if(b.history?.length){const last=b.history.at(-1);card.append(node('p',when(last.at)+'　'+last.actor+'：'+last.action,'subtle'));}
 const actions=node('div',undefined,'actions');if(canWrite()&&b.status==='confirmed'){
  action(actions,'変更',async()=>openBooking(b));
  action(actions,'キャンセル',async()=>{if(!confirm(b.name+' 様 '+(b.party_size||1)+'名\n'+when(b.starts_at)+' '+resourceName(b)+'\nこの予約をキャンセルしますか？'))return;const result=await api('/api/admin/bookings/'+b.id+'/cancel','POST',{expected_version:b.version});closeSlotDetails();await refresh();say(result.calendar_synced?'キャンセルしました。お客様へのご連絡をお願いします。':'キャンセル済みです。カレンダー表示は未反映のため、管理者へお知らせください。',!result.calendar_synced);},'danger',!bookingWrites());
 }
 const url=safeReservationUrl(b.reservation_url);if(url){action(actions,'確認リンクをコピー',async()=>{try{await navigator.clipboard.writeText(url);say('専用リンクをコピーしました。ご予約者様だけにお渡しください。');}catch{say('コピーできませんでした。「予約確認ページ」を開き、URLをコピーしてください。',true);}});const link=node('a','予約確認ページ');link.href=url;link.target='_blank';link.rel='noopener noreferrer';actions.append(link);}
 card.append(actions);target.append(card);
}
function renderSlot(s,target){const n=occupied(s.id),remaining=Math.max(0,s.capacity-n),card=node('article',undefined,'booking-card'),top=node('div',undefined,'card-top');top.append(node('p',when(s.starts_at),'when'),node('span',intake(s).label,'badge '+intake(s).className));card.append(top,node('h3',resourceName(s)),node('p',n+'名 / 定員 '+s.capacity+'名'));if(s.session?.fee)card.append(node('p',s.session.fee,'subtle'));if(s.session?.note)card.append(node('p',s.session.note,'subtle'));if(canWrite()){const actions=node('div',undefined,'actions');action(actions,'この枠に予約を追加',async()=>openBooking(null,s), 'quiet',!s.enabled||remaining===0||new Date(s.starts_at)<=new Date());action(actions,s.enabled?'受付を止める':'受付を再開',async()=>{if(!confirm(when(s.starts_at)+' '+resourceName(s)+'\n'+(s.enabled?'受付を停止します。登録済みの予約はそのまま残ります。':'受付を再開します。')))return;await api('/api/admin/slots','POST',{slots:[{...s,enabled:!s.enabled}]});closeSlotDetails();await refresh();say(s.enabled?'この枠の受付を停止しました。':'この枠の受付を再開しました。');});card.append(actions);}target.append(card);}
function setRange(from,to=from){q('#day').value=from;q('#range-end').value=to;future=false;tablePage=1;render();}
function shiftedDate(date,days){const value=new Date(date+'T00:00:00Z');value.setUTCDate(value.getUTCDate()+days);return value.toISOString().slice(0,10);}
function nextMonthDate(date){const value=new Date(date+'T00:00:00Z'),day=value.getUTCDate();value.setUTCDate(1);value.setUTCMonth(value.getUTCMonth()+1);const last=new Date(Date.UTC(value.getUTCFullYear(),value.getUTCMonth()+1,0)).getUTCDate();value.setUTCDate(Math.min(day,last));return value.toISOString().slice(0,10);}
function shiftDay(delta){setRange(shiftedDate(q('#day').value||today(),delta));}
function monthRange(offset){const start=new Date(today().slice(0,7)+'-01T00:00:00Z');start.setUTCMonth(start.getUTCMonth()+offset);const end=new Date(Date.UTC(start.getUTCFullYear(),start.getUTCMonth()+1,0));setRange(start.toISOString().slice(0,10),end.toISOString().slice(0,10));}
function weekRange(offset){const weekday=(new Date(today()+'T00:00:00Z').getUTCDay()+6)%7,start=shiftedDate(today(),-weekday+offset*7);setRange(start,shiftedDate(start,6));}
q('#day').value=q('#from').value=q('#to').value=today();q('#range-end').value=nextMonthDate(today());
q('#day').addEventListener('change',()=>{if(q('#range-end').value<q('#day').value)q('#range-end').value=q('#day').value;future=false;tablePage=1;render();});q('#range-end').onchange=()=>{future=false;tablePage=1;render();};
q('#previous-day').onclick=()=>shiftDay(-1);q('#next-day').onclick=()=>shiftDay(1);q('#today').onclick=()=>setRange(today());q('#tomorrow').onclick=()=>setRange(shiftedDate(today(),1));q('#this-week').onclick=()=>weekRange(0);q('#next-week').onclick=()=>weekRange(1);q('#this-month').onclick=()=>monthRange(0);q('#next-month').onclick=()=>monthRange(1);q('#future').onclick=()=>{future=!future;tablePage=1;render();};
const filterChanged=()=>{tablePage=1;render();};q('#teacher-filter').onchange=q('#status-filter').onchange=q('#slot-filter').onchange=filterChanged;q('#search').oninput=filterChanged;q('#reload').onclick=()=>run(()=>busy(q('#reload'),refresh));q('#logout').onclick=logout;
function setPasswordVisible(visible){q('#password').type=visible?'text':'password';q('#password-toggle').textContent=visible?'非表示':'表示';q('#password-toggle').setAttribute('aria-pressed',String(visible));q('#password-toggle').setAttribute('aria-label',visible?'パスワードを非表示':'パスワードを表示');}
q('#password-toggle').onclick=()=>setPasswordVisible(q('#password').type==='password');
document.addEventListener('visibilitychange',()=>{if(document.hidden)setPasswordVisible(false);});
q('#login-kind').onchange=()=>{setPasswordVisible(false);const isStaff=q('#login-kind').value==='staff';q('#username-field').hidden=!isStaff;q('#username').required=isStaff;};
q('#login-form').onsubmit=e=>{e.preventDefault();setPasswordVisible(false);run(()=>busy(q('#enter'),async()=>{say('予約情報を読み込んでいます…');if(q('#login-kind').value==='staff'){const result=await api('/api/admin/login','POST',{username:q('#username').value,password:q('#password').value},false);key=result.token;}else key=q('#password').value;await refresh();q('#password').value='';}));};
function openBooking(booking=null, selectedSlot=null){closeSlotDetails();editing=booking;requestId=crypto.randomUUID();q('#booking-form').reset();q('#booking-error').textContent='';q('#editor-title').textContent=booking?'予約を変更':'予約を追加';q('#save-booking').textContent=booking?'変更内容を確認して保存':'内容を確認して登録';q('#save-booking').disabled=!bookingWrites();q('#editor-notice').textContent=data.intake_enabled?'電話・口頭の予約も登録できます。':'移行準備中のため、入力内容の確認まで行えます。保存は本番切り替え後に利用できます。';options(q('#booking-resource'),resources().map(v=>[v,v]));const s=selectedSlot||(booking&&data.slots.find(s=>s.id===booking.slot_id));if(s)q('#booking-resource').value=resourceName(s);else if(q('#teacher-filter').value)q('#booking-resource').value=q('#teacher-filter').value;q('#booking-day').value=s?s.starts_at.slice(0,10):q('#day').value;q('#booking-name').value=booking?.name||'';q('#booking-memo').value=booking?.memo||'';q('#booking-size').value=booking?.party_size||1;populateTimes(s?.id);renderHistory(booking);openDialog('booking-dialog');}
function populateTimes(selected){const old=q('#booking-slot').value;const choices=data.slots.filter(s=>resourceName(s)===q('#booking-resource').value&&s.starts_at.slice(0,10)===q('#booking-day').value).sort((a,b)=>a.starts_at.localeCompare(b.starts_at));q('#booking-slot').replaceChildren(new Option(choices.length?'時間を選んでください':'この日の予約枠はありません',''));for(const s of choices){const held=editing?.slot_id===s.id&&editing.status==='confirmed'?(editing.party_size||1):0,free=s.capacity-occupied(s.id)+held;const option=new Option(s.starts_at.slice(11,16)+(held?'（現在の予約）':!s.enabled?'（受付停止）':free<=0?'（満席）':'（空き '+free+'）'),s.id);option.disabled=(!s.enabled||free<=0||new Date(s.starts_at)<=new Date())&&!held;q('#booking-slot').append(option);}const target=selected||old;if([...q('#booking-slot').options].some(o=>o.value===target&&!o.disabled))q('#booking-slot').value=target;const group=q('#booking-resource').value===salon;q('#booking-size').max=group?'100':'1';q('#booking-size').disabled=!group;if(!group)q('#booking-size').value='1';}
q('#booking-resource').onchange=q('#booking-day').onchange=()=>populateTimes();q('#new-booking').onclick=()=>openBooking();
function snapshotText(value){if(!value)return '';const slot=data.slots.find(s=>s.id===value.slot_id);return (slot?when(slot.starts_at)+' '+resourceName(slot)+' / ':'')+(value.name||'')+' '+(value.party_size||1)+'名'+(value.status==='cancelled'?'（キャンセル）':'')+(value.memo?'\nメモ：'+value.memo:'');}
function renderHistory(b){q('#history').replaceChildren();if(!b?.history?.length)return;const details=node('details');details.append(node('summary','変更履歴（最新20件まで）'));for(const h of [...b.history].reverse()){const item=node('div',undefined,'history-item');item.append(node('strong',when(h.at)+' '+h.actor+'：'+h.action));if(h.before)item.append(node('p','変更前：'+snapshotText(h.before)));if(h.after)item.append(node('p','変更後：'+snapshotText(h.after)));details.append(item);}q('#history').append(details);}
q('#booking-form').onsubmit=e=>{e.preventDefault();run(()=>busy(q('#save-booking'),async()=>{if(!bookingWrites())throw Error('予約の保存は本番切り替え後に利用できます。');const values={slot_id:q('#booking-slot').value,name:q('#booking-name').value.trim(),party_size:+q('#booking-size').value,memo:q('#booking-memo').value.trim()};const slot=data.slots.find(s=>s.id===values.slot_id);if(!slot)throw Error('予約時間を選んでください。');const summary=values.name+' 様 '+values.party_size+'名\n'+when(slot.starts_at)+' '+resourceName(slot);if(!confirm((editing?'次の内容に変更しますか？':'この内容で予約を登録しますか？')+'\n\n'+summary))return;const result=await api('/api/admin/bookings'+(editing?'/'+editing.id:''),'POST',{...values,...(editing?{expected_version:editing.version}:{request_id:requestId})});closeDialog('booking-dialog');q('#day').value=q('#range-end').value=slot.starts_at.slice(0,10);tablePage=1;future=false;q('#slot-filter').value='all';q('#search').value='';q('#teacher-filter').value=resourceName(slot);await refresh();setTab('reservations');say(result.calendar_synced?'予約を保存しました。お客様へのご連絡をお願いします。':'予約は保存済みです。カレンダー表示は未反映のため、管理者へお知らせください。',!result.calendar_synced);}), '#booking-error');};
for(const [i,name] of [...'日月火水木金土'].entries()){const label=node('label'),input=node('input');input.type='checkbox';input.value=i;input.checked=true;label.append(input,document.createTextNode(name));q('#weekdays').append(label);}
function slotResourceChanged(){const group=q('#resource').value===salon;q('#capacity-label').hidden=!group;q('#capacity').value=group?'20':'1';q('#slot-start').value=group?'12:30':'10:00';q('#slot-end').value=group?'15:30':'12:00';q('#slot-help').textContent=group?'指定した時間帯で、1日につき1枠のサロンを作ります。':'指定した時間帯に30分ごとの個人レッスン枠を作ります。例：10:00〜12:00なら4枠です。';}
q('#new-slots').onclick=()=>{q('#slot-form').reset();options(q('#resource'),resources().map(v=>[v,v]));if(q('#teacher-filter').value)q('#resource').value=q('#teacher-filter').value;q('#from').value=q('#to').value=q('#day').value;q('#slot-error').textContent='';slotResourceChanged();openDialog('slot-dialog');};q('#resource').onchange=slotResourceChanged;
q('#slot-form').onsubmit=e=>{e.preventDefault();run(()=>busy(q('#add'),async()=>{const from=q('#from').value,to=q('#to').value,days=all('#weekdays input:checked').map(n=>+n.value),group=q('#resource').value===salon;const timeMinutes=value=>{if(!/^([01]\d|2[0-3]):(00|30)$/.test(value))throw Error('時刻は30分単位で入力してください。');return +value.slice(0,2)*60+(+value.slice(3));};const start=timeMinutes(q('#slot-start').value),end=timeMinutes(q('#slot-end').value);if(!from||!to||to<from||(new Date(to)-new Date(from))/86400000>366||!days.length)throw Error('期間（1年以内）と曜日を確認してください。');if(end<=start||(group&&end-start>240))throw Error('終了時刻を確認してください。サロンは4時間以内で設定できます。');const dates=[];for(let day=new Date(from+'T00:00:00Z');day<=new Date(to+'T00:00:00Z');day.setUTCDate(day.getUTCDate()+1))if(days.includes(day.getUTCDay()))dates.push(day.toISOString().slice(0,10));const times=[];for(let m=start;m<end;m+=group?end-start:30)times.push(String(Math.floor(m/60)).padStart(2,'0')+':'+String(m%60).padStart(2,'0'));const slots=dates.flatMap(date=>times.map(time=>({menu:group?salon:privateMenu,instructor:group?'スタジオ主催':q('#resource').value,starts_at:date+'T'+time+':00+09:00',capacity:group?+q('#capacity').value:1,duration:group?end-start:30,session:{fee:q('#fee').value,note:q('#note').value}})));if(!slots.length||slots.length>500)throw Error('1回の追加は1〜500枠で指定してください。');if(!confirm(q('#resource').value+'\n'+from+'〜'+to+'\n'+q('#slot-start').value+'〜'+q('#slot-end').value+'：'+slots.length+'枠\n\n同じ枠がある場合は定員・ご案内を更新し、受付を再開します。追加しますか？'))return;await api('/api/admin/slots','POST',{slots});closeDialog('slot-dialog');q('#day').value=from;q('#range-end').value=to;q('#slot-filter').value='all';q('#search').value='';tablePage=1;future=false;await refresh();setTab('availability');say(slots.length+'枠を保存しました。');}), '#slot-error');};
async function loadAccounts(){const result=await api('/api/admin/staff');accounts=result.accounts;q('#accounts').replaceChildren();for(const account of accounts){const row=node('div',undefined,'account'),info=node('div'),buttons=node('div',undefined,'actions');info.append(node('strong',account.name),node('p',account.username+' ／ '+roles[account.role]+(account.instructor?'：'+account.instructor:'')+(account.pending?' ／ 初回設定待ち':account.enabled?'':' ／ 停止中'),'subtle'));row.append(info);if(account.invitation?.url){const link=node('a','初回設定リンク');link.href=account.invitation.url;link.target='_blank';link.rel='noopener noreferrer';buttons.append(link);action(buttons,'リンクをコピー',async()=>{await navigator.clipboard.writeText(account.invitation.url);say('初回設定リンクをコピーしました。本人だけにお渡しください。有効期限は7日間です。');});}action(buttons,account.pending?'リンクを再発行':'設定を変更',async()=>openStaff(account));row.append(buttons);q('#accounts').append(row);}if(!accounts.length)q('#accounts').append(node('p','スタッフの個別ログインはまだ登録されていません。','empty'));}
function openStaff(account=null){staffEditing=account;const invite=!demo&&(!account||account.pending);q('#staff-form').reset();q('#staff-error').textContent='';q('#staff-title').textContent=account?(invite?'初回設定リンクを再発行':'スタッフ設定を変更'):'スタッフを追加';q('#staff-name').value=account?.name||'';q('#staff-username').value=account?.username||'';q('#staff-enabled').checked=account?account.enabled:true;q('#staff-password').required=!invite&&!account;q('#staff-password').closest('label').hidden=invite;q('#staff-enabled').closest('label').hidden=invite;q('#staff-invite-help').hidden=!invite;q('#staff-password-help').textContent=account?'変更しない場合は空欄。再設定する場合は10文字以上で入力してください。':'10文字以上で設定してください。';openDialog('staff-dialog');}
q('#new-staff').onclick=()=>openStaff();
q('#staff-form').onsubmit=e=>{e.preventDefault();run(()=>busy(q('#save-staff'),async()=>{const invite=!demo&&(!staffEditing||staffEditing.pending),values={name:q('#staff-name').value,username:q('#staff-username').value,role:'reception',instructor:'',password:q('#staff-password').value,enabled:q('#staff-enabled').checked};if(staffEditing)values.expected_version=staffEditing.version;if(!confirm(values.name+' さん\nすべての予約を操作できます。\n'+(invite?'本人がパスワードを設定するためのリンクを発行します。再発行すると以前のリンクは使えなくなります。':'ログイン：'+(values.enabled?'有効':'停止'))+'\nこの設定で保存しますか？'))return;await api('/api/admin/staff'+(staffEditing?'/'+staffEditing.id:'')+(invite?'/invite':''),'POST',values);q('#staff-password').value='';closeDialog('staff-dialog');await loadAccounts();say(invite?'初回設定リンクを発行しました。本人だけにお渡しください。':'スタッフの設定を保存しました。ログイン情報は本人だけにお伝えください。');}), '#staff-error');};
q('#password-form').onsubmit=e=>{e.preventDefault();const button=e.submitter||q('#password-form button');run(()=>busy(button,async()=>{if(q('#new-password').value!==q('#confirm-password').value)throw Error('新しいパスワードと確認用の入力が一致しません。');const result=await api('/api/admin/password','POST',{current_password:q('#current-password').value,new_password:q('#new-password').value});key=result.token;q('#password-form').reset();await refresh();say('パスワードを変更しました。他の端末ではログインし直してください。');}));};
q('#line-status').onclick=()=>run(()=>busy(q('#line-status'),async()=>{const result=await api('/api/admin/line-booking/status?verify=1');let text='LINE接続：'+(result.account_verified?'確認済み（'+result.expected_account+'）':'未確認')+' ／ 新システムの受付：'+(result.enabled?'開始':'停止');if(result.last_webhook)text+=' ／ 最終受信：'+when(result.last_webhook.received_at)+' ／ 応答：'+(result.last_webhook.can_reply?'このシステムで応答可能':'ほかの連携サービスが応答中');q('#line-info').textContent=text;}));
q('#sync').onclick=()=>run(()=>busy(q('#sync'),async()=>{let offset=0,succeeded=0,pending=0,result;do{result=await api('/api/admin/sync-calendar','POST',{offset});succeeded+=result.succeeded;pending+=result.pending;offset=result.next_offset;say('カレンダーに反映中：'+(succeeded+pending)+' / '+result.total+'件');}while(offset!==null);say('カレンダー反映：'+succeeded+'件、未反映：'+pending+'件',pending>0);}));
q('#export').onclick=()=>run(()=>busy(q('#export'),async()=>{if(demo)throw Error('練習画面では保存できません。');const response=await fetch(base+'/api/admin/export',{headers:{Authorization:'Bearer '+key},cache:'no-store'});if(!response.ok)throw Error('保存できませんでした。ログイン状態を確認してください。');const url=URL.createObjectURL(await response.blob()),a=node('a');a.href=url;a.download='グランツ_予約一覧_'+today()+'.csv';a.click();URL.revokeObjectURL(url);say('予約一覧と専用リンクを保存しました。リンクは予約者様だけにお渡しください。');}));
q('#link-legacy').onclick=()=>run(()=>busy(q('#link-legacy'),async()=>{if(!confirm('以前の予約の予約者IDを照合しますか？'))return;let offset=0,result;do{result=await api('/api/admin/link-legacy','POST',{offset});q('#line-info').textContent='予約者の照合中：'+result.customers_checked+' / '+result.total_customers+'名';offset=result.next_offset;}while(offset!==null);await refresh();q('#line-info').textContent='LINEへ引継ぎ済み：'+result.bookings_linked+'件 ／ 専用リンクで引継ぎが必要：'+result.bookings_unlinked+'件';}));
q('#import').onclick=()=>run(()=>busy(q('#import'),async()=>{const file=q('#import-file').files[0];if(!file)throw Error('移行用JSONファイルを選んでください。');const body=JSON.parse(await file.text());if(!confirm('予約枠 '+Object.keys(body.slots||{}).length+'件・予約 '+Object.keys(body.bookings||{}).length+'件を取り込みますか？'))return;const result=await api('/api/admin/import','POST',body);await refresh();say('取り込み完了：'+result.slots+'枠・'+result.bookings+'件');}));
let bulkWeek=0, bulkPattern=Array.from({length:7},()=>[]), bulkHistory=[], bulkPlan=null, bulkEpoch=0;
const weekNames=['月','火','水','木','金','土','日'];
const lessonDateLabel=date=>new Intl.DateTimeFormat('ja-JP',{timeZone:'Asia/Tokyo',month:'numeric',day:'numeric',weekday:'short'}).format(new Date(date+'T00:00:00+09:00'));
function bulkSummary(){
 const count=bulkPattern.reduce((n,rows)=>n+rows.length,0);
 q('#lesson-summary').textContent='曜日別に '+count+'枠を設定（期間内の登録件数は確認画面に表示）';
 q('#lesson-preview').disabled=!count;
 for(const button of all('#bulk-week-tabs button')){const i=+button.dataset.weekday;button.textContent=weekNames[i]+(bulkPattern[i].length?' '+bulkPattern[i].length:'');button.setAttribute('aria-pressed',String(i===bulkWeek));}
 for(const panel of all('#bulk-weekdays .bulk-weekday'))panel.dataset.active=String(+panel.dataset.weekday===bulkWeek);
}
function renderBulkDay(i){
 const panel=q('#bulk-weekday-'+i);panel.replaceChildren(node('h4',weekNames[i]+'曜日'));
 const head=node('div',undefined,'bulk-row-labels');head.append(node('span','開始時間'),node('span','枠数'));panel.append(head);
 for(const [index,row] of bulkPattern[i].entries()){
  const fields=node('div',undefined,'bulk-slot-row'),time=node('select'),capacity=node('input'),remove=node('button','×','quiet');
  time.required=true;time.append(new Option('時刻',''));for(let minute=0;minute<1440;minute+=30){const value=String(Math.floor(minute/60)).padStart(2,'0')+':'+String(minute%60).padStart(2,'0');time.append(new Option(value,value));}time.value=row.time;time.setAttribute('aria-label',weekNames[i]+'曜日 '+(index+1)+'枠目の開始時間');
  time.oninput=time.onchange=()=>{row.time=time.value;};
  capacity.type='number';capacity.value='1';capacity.min=capacity.max='1';capacity.readOnly=true;capacity.setAttribute('aria-label',weekNames[i]+'曜日 '+(index+1)+'枠目の人数（1名）');
  remove.type='button';remove.setAttribute('aria-label',weekNames[i]+'曜日 '+(index+1)+'枠目を削除');remove.onclick=()=>{bulkPattern[i].splice(index,1);renderBulkDay(i);panel.querySelector('.bulk-add-slot').focus();};
  fields.append(time,capacity,remove);panel.append(fields);
 }
 const add=node('button','＋ 予約枠を追加','quiet bulk-add-slot');add.type='button';add.disabled=bulkPattern[i].length>=48;add.setAttribute('aria-label',weekNames[i]+'曜日の予約枠を追加');
 add.onclick=()=>{const last=bulkPattern[i].at(-1)?.time||'09:30',minutes=+last.slice(0,2)*60+(+last.slice(3))+30;const next=minutes<1440?String(Math.floor(minutes/60)).padStart(2,'0')+':'+String(minutes%60).padStart(2,'0'):'';bulkPattern[i].push({time:next,capacity:1});renderBulkDay(i);panel.querySelectorAll('select').item(bulkPattern[i].length-1).focus();};
 panel.append(add);bulkSummary();
}
function renderBulkWeek(){for(let i=0;i<7;i++)renderBulkDay(i);}
for(const [i,name] of weekNames.entries()){
 const button=node('button',name,'quiet');button.type='button';button.dataset.weekday=i;button.setAttribute('aria-label',name+'曜日の設定');button.setAttribute('aria-controls','bulk-weekday-'+i);button.onclick=()=>{bulkWeek=i;bulkSummary();};q('#bulk-week-tabs').append(button);
 const panel=node('section',undefined,'bulk-weekday');panel.id='bulk-weekday-'+i;panel.dataset.weekday=i;panel.setAttribute('aria-label',name+'曜日の予約枠');q('#bulk-weekdays').append(panel);
}
function addExcluded(value=''){
 const row=node('div',undefined,'bulk-excluded-row'),input=node('input'),remove=node('button','削除','quiet');input.type='date';input.value=value;input.setAttribute('aria-label','除外日');
 remove.type='button';remove.setAttribute('aria-label','この除外日を削除');remove.onclick=()=>{row.remove();q('#bulk-add-excluded').disabled=false;q('#bulk-add-excluded').focus();};row.append(input,remove);q('#bulk-excluded').append(row);q('#bulk-add-excluded').disabled=q('#bulk-excluded').children.length>=366;input.focus();
}
q('#bulk-add-excluded').onclick=()=>addExcluded();
function bulkPeriod(month){
 const [year,number]=month.split('-').map(Number),end=new Date(Date.UTC(year,number,0));q('#bulk-from').value=month+'-01';q('#bulk-to').value=end.toISOString().slice(0,10);
}
function calendarMonth(offset){const d=new Date(today().slice(0,7)+'-01T00:00:00Z');d.setUTCMonth(d.getUTCMonth()+offset);return d.toISOString().slice(0,7);}
q('#bulk-this-month').onclick=()=>bulkPeriod(calendarMonth(0));q('#bulk-next-month').onclick=()=>bulkPeriod(calendarMonth(1));
function renderBulkHistory(){
 const entries=bulkHistory.filter(h=>h.configuration.instructor===q('#lesson-teacher').value);
 options(q('#bulk-history'),entries.map(h=>[h.id,h.configuration.from.replace(/-/g,'/')+'〜'+h.configuration.to.replace(/-/g,'/')+' ／ '+h.total+'枠 ／ '+h.created_at.slice(0,10).replace(/-/g,'/')+' 保存']),entries.length?'履歴を選んでください':'この先生の登録履歴はまだありません');
 q('#bulk-history').value='';q('#bulk-load-history').disabled=true;q('#bulk-history-status').textContent='';
}
q('#lesson-teacher').onchange=renderBulkHistory;
q('#bulk-history').onchange=()=>{q('#bulk-load-history').disabled=!q('#bulk-history').value;};
q('#bulk-load-history').onclick=()=>{
 const entry=bulkHistory.find(h=>h.id===q('#bulk-history').value&&h.configuration.instructor===q('#lesson-teacher').value);if(!entry)return;
 if(bulkPattern.some(rows=>rows.length)&&!confirm('入力中の曜日別の時間を、選んだ履歴の内容に入れ替えますか？'))return;
 bulkPattern=Array.from({length:7},(_,i)=>(entry.configuration.weekdays[String(i)]||[]).map(r=>({...r})));bulkWeek=Math.max(0,bulkPattern.findIndex(rows=>rows.length));renderBulkWeek();q('#bulk-history-status').textContent='曜日と時間を読み込みました。今回の期間と除外日は変えていません。';
};
q('#new-lesson-days').onclick=()=>{
 const epoch=++bulkEpoch;q('#lesson-days-form').reset();bulkPattern=Array.from({length:7},()=>[]);bulkHistory=[];bulkPlan=null;bulkWeek=0;
 options(q('#lesson-teacher'),resources().filter(v=>v!==salon).map(v=>[v,v+' 個人レッスン']));if(teachers.includes(q('#teacher-filter').value))q('#lesson-teacher').value=q('#teacher-filter').value;
 bulkPeriod((q('#day').value>=today()?q('#day').value:today()).slice(0,7));q('#bulk-excluded').replaceChildren();q('#bulk-add-excluded').disabled=false;q('#lesson-error').textContent='';q('#bulk-history-status').textContent='';q('#bulk-history').replaceChildren(new Option('履歴を読み込み中…',''));q('#bulk-load-history').disabled=true;
 q('#lesson-days-edit').hidden=false;q('#lesson-days-review').hidden=true;renderBulkWeek();openDialog('lesson-days-dialog');
 run(async()=>{try{const result=await api('/api/admin/bulk-lessons/history');if(epoch!==bulkEpoch)return;bulkHistory=result.history;renderBulkHistory();}catch(e){if(epoch!==bulkEpoch)return;q('#bulk-history').replaceChildren(new Option('履歴を読み込めませんでした',''));q('#bulk-history-status').textContent='履歴を確認できません。画面を開き直すか、曜日別の時間を直接入力してください。';}});
};
function bulkPayload(){
 const from=q('#bulk-from').value,to=q('#bulk-to').value;
 if(!from||!to||from>to||(new Date(to)-new Date(from))/86400000>=366)throw Error('開始日から終了日までを366日以内で指定してください。');
 const excluded=all('#bulk-excluded input').map(n=>n.value);if(excluded.some(d=>!d||d<from||d>to))throw Error('除外日は選んだ期間内の日付を入力してください。不要な行は削除できます。');if(new Set(excluded).size!==excluded.length)throw Error('同じ除外日が重複しています。');
 for(const [i,rows] of bulkPattern.entries()){const times=rows.map(r=>r.time);if(times.some(t=>!/^([01][0-9]|2[0-3]):(00|30)$/.test(t)))throw Error(weekNames[i]+'曜日：開始時間を30分単位で指定してください。');if(new Set(times).size!==times.length)throw Error(weekNames[i]+'曜日：同じ開始時間が重複しています。');}
 return {instructor:q('#lesson-teacher').value,from,to,excluded_dates:excluded,weekdays:Object.fromEntries(bulkPattern.map((rows,i)=>[String(i),rows.map(r=>({...r}))]))};
}
function renderBulkReviewCalendar(plan,result){
 const dates=new Map(result.dates.map(item=>[item.date,item])),excluded=new Set(plan.excluded_dates),calendars=q('#lesson-review-calendars');
 let selected=null;calendars.replaceChildren();q('#lesson-review-day').textContent='日付を選んでください';q('#lesson-review-day-summary').textContent='カレンダーの日付を押すと、予約枠の時間を表示します。';q('#lesson-review-list').replaceChildren();q('#lesson-calendar-back').hidden=true;
 function showDay(date,button){
  if(selected)selected.setAttribute('aria-pressed','false');selected=button;button.setAttribute('aria-pressed','true');
  const item=dates.get(date);q('#lesson-review-day').textContent=date.slice(0,4)+'年'+lessonDateLabel(date)+' の予約枠';
  q('#lesson-review-day-summary').textContent=item?item.times.length+'枠（新規 '+item.created+'枠・登録済み '+item.existing+'枠）':excluded.has(date)?'除外日のため、新しい枠は作りません。':'この日に登録する枠はありません。';
  q('#lesson-review-list').replaceChildren(...(item?.times||[]).map(time=>{const row=node('li');row.append(node('strong',time),node('span','30分・1名'));return row;}));
  q('#lesson-calendar-back').hidden=false;
  if(window.innerWidth<=900){q('#lesson-review-day').focus({preventScroll:true});q('#lesson-review-detail').scrollIntoView({block:'nearest'});}
 }
 q('#lesson-calendar-back').onclick=()=>{if(selected){selected.focus({preventScroll:true});selected.scrollIntoView({block:'center'});}};
 const end=new Date(plan.to+'T00:00:00Z'),month=new Date(plan.from.slice(0,7)+'-01T00:00:00Z');
 for(;month<=end;month.setUTCMonth(month.getUTCMonth()+1)){
  const year=month.getUTCFullYear(),number=month.getUTCMonth()+1,key=String(year).padStart(4,'0')+'-'+String(number).padStart(2,'0'),table=node('table',undefined,'bulk-review-calendar');table.dataset.month=key;
  table.append(node('caption',year+'年'+number+'月'));const head=node('thead'),headers=node('tr');
  for(const name of [...'日月火水木金土']){const th=node('th',name);th.scope='col';headers.append(th);}head.append(headers);table.append(head);
  const body=node('tbody'),last=new Date(Date.UTC(year,number,0)).getUTCDate(),offset=month.getUTCDay();
  for(let week=0;week<Math.ceil((offset+last)/7);week++){
   const row=node('tr');for(let weekday=0;weekday<7;weekday++){
    const cell=node('td'),day=week*7+weekday-offset+1;
    if(day>=1&&day<=last){
     const date=key+'-'+String(day).padStart(2,'0'),item=dates.get(date),outside=date<plan.from||date>plan.to,button=node('button',undefined,'quiet bulk-review-date');button.type='button';button.dataset.reviewDate=date;button.disabled=outside;button.setAttribute('aria-pressed','false');
     button.append(node('span',String(day),'bulk-review-day-number'));
     if(item)button.append(node('span',item.times.length+'枠','bulk-review-count'));
     else if(!outside&&excluded.has(date))button.append(node('span','除外','bulk-review-excluded'));
     button.setAttribute('aria-label',date.replace(/-/g,'/')+' '+lessonDateLabel(date)+(outside?' 期間外':item?' '+item.times.length+'枠（新規 '+item.created+'枠・登録済み '+item.existing+'枠）':excluded.has(date)?' 除外日':' 登録する枠なし'));
     button.onclick=()=>showDay(date,button);cell.append(button);
    }
    row.append(cell);
   }body.append(row);
  }table.append(body);calendars.append(table);
 }
}
q('#lesson-back').onclick=()=>{bulkPlan=null;q('#lesson-days-review').hidden=true;q('#lesson-days-edit').hidden=false;q('#lesson-preview').focus();};
q('#lesson-days-form').onsubmit=event=>{
 event.preventDefault();run(async()=>{
  if(!canWrite())throw Error('この操作を行う権限がありません。');
  if(q('#lesson-days-review').hidden){
   await busy(q('#lesson-preview'),async()=>{const plan=bulkPayload(),result=await api('/api/admin/bulk-lessons/preview','POST',plan);bulkPlan=plan;
    q('#lesson-review-summary').textContent=plan.instructor+' ／ '+plan.from.replace(/-/g,'/')+'〜'+plan.to.replace(/-/g,'/')+'\n'+result.days+'日・'+result.total+'枠（新規 '+result.created+'枠、登録済み '+result.existing+'枠）'+'\n除外日 '+result.excluded_days+'日 ／ 過去の時間 '+result.skipped_past+'枠を除外';
    renderBulkReviewCalendar(plan,result);
    q('#lesson-days-edit').hidden=true;q('#lesson-days-review').hidden=false;q('#lesson-review-heading').focus();});return;
  }
  await busy(q('#lesson-save'),async()=>{if(!bulkPlan)throw Error('登録内容を確認してください。');const plan=bulkPlan,result=await api('/api/admin/bulk-lessons','POST',plan);closeDialog('lesson-days-dialog');q('#day').value=q('#range-end').value=result.dates[0].date;tablePage=1;future=false;q('#slot-filter').value='all';q('#search').value='';await refresh();q('#teacher-filter').value=plan.instructor;render();setTab('availability');say(plan.instructor+'：'+result.days+'日分を一括登録しました。新規 '+result.created+'枠、登録済み '+result.existing+'枠はそのままです。曜日と時間を履歴に保存しました。');bulkPlan=null;});
 },'#lesson-error');
};
q('#logout').addEventListener('click',()=>{bulkEpoch++;bulkPattern=Array.from({length:7},()=>[]);bulkHistory=[];bulkPlan=null;});
if(demo){q('#practice-link').hidden=true;run(refresh);}


let preflightRequestId='';
q('#preflight').onclick=()=>run(()=>busy(q('#preflight'),async()=>{
 if(demo){q('#preflight-info').textContent='練習画面では外部サービスへの接続テストは行いません。';return;}
 if(!confirm('Googleカレンダーに「動作確認用」の予定を1件作成し、キャンセル表示に変更します。実際のお客様の予約は変更しません。LINEへのメッセージ送信は行いません。実行しますか？'))return;
 preflightRequestId ||= crypto.randomUUID().replace(/-/g,'');
 q('#preflight-info').textContent='予約・キャンセル・カレンダー反映を確認しています…';
 const result=await api('/api/admin/preflight','POST',{request_id:preflightRequestId});
 q('#preflight-info').textContent='予約処理・重複防止・残席復元・Googleカレンダーの登録とキャンセル反映・LINEカード形式：確認済み。\n'+result.note;
 preflightRequestId='';
}),'#preflight-info');

})();
