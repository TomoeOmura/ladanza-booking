/* La Danza uses the same three sections and bulk-entry workflow as Glanz. */
(()=>{
'use strict';
const q=s=>document.querySelector(s),all=s=>[...document.querySelectorAll(s)];
const today=japanToday,api=deskApi,canWrite=()=>!!deskActor,say=deskMessage;
const options=deskOptions;
const demo=window.LADANZA_PRACTICE;
async function run(fn,target){try{if(target)q(target).textContent='';await fn();}catch(e){deskMessage(e.message,true);if(target)q(target).textContent=e.message;}}
async function busy(button,fn){if(button.disabled)return;button.disabled=true;try{return await fn();}finally{button.disabled=false;}}
function openDialog(id){q('#'+id).showModal();}
function closeDialog(id){q('#'+id).close();}
function readyForSlots(){if(!commitVisible())return false;if(changes().length){deskMessage('未保存の予約枠設定があります。「繰り返し・休業日の設定」で保存してからお試しください。',true);return false;}return true;}
async function reloadSettings(){const result=await deskApi('/api/admin/settings');config=normalize(result);config.recurrence_rules||={};baseline=clone(config);monthOverview=null;renderSchedule();renderMenus();updateSaveState();}
for(const button of all('[data-parity-close]'))button.onclick=()=>closeDialog(button.dataset.parityClose);
q('#availabilityTab').onclick=()=>switchAdminView('availability');
for(const [id,n] of [['desk-previous',-1],['desk-next',1]])q('#'+id).onclick=()=>{q('#desk-from').value=q('#desk-to').value=deskDateShift(q('#desk-from').value||today(),n);deskPage=1;loadDesk();};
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
  time.required=true;time.append(new Option('時刻',''));for(let minute=600;minute<1320;minute+=30){const value=String(Math.floor(minute/60)).padStart(2,'0')+':'+String(minute%60).padStart(2,'0');time.append(new Option(value,value));}time.value=row.time;time.setAttribute('aria-label',weekNames[i]+'曜日 '+(index+1)+'枠目の開始時間');
  time.oninput=time.onchange=()=>{row.time=time.value;};
  capacity.type='number';capacity.value='1';capacity.min=capacity.max='1';capacity.readOnly=true;capacity.setAttribute('aria-label',weekNames[i]+'曜日 '+(index+1)+'枠目の人数（1名）');
  remove.type='button';remove.setAttribute('aria-label',weekNames[i]+'曜日 '+(index+1)+'枠目を削除');remove.onclick=()=>{bulkPattern[i].splice(index,1);renderBulkDay(i);panel.querySelector('.bulk-add-slot').focus();};
  fields.append(time,capacity,remove);panel.append(fields);
 }
 const add=node('button','＋ 予約枠を追加','quiet bulk-add-slot');add.type='button';add.disabled=bulkPattern[i].length>=24;add.setAttribute('aria-label',weekNames[i]+'曜日の予約枠を追加');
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
 if(!readyForSlots())return; const epoch=++bulkEpoch;q('#lesson-days-form').reset();bulkPattern=Array.from({length:7},()=>[]);bulkHistory=[];bulkPlan=null;bulkWeek=0;
 options(q('#lesson-teacher'),instructors.slice(0,3).map(v=>[v,v+' 個人レッスン']));if(instructors.slice(0,3).includes(q('#desk-resource').value))q('#lesson-teacher').value=q('#desk-resource').value;
 bulkPeriod((q('#desk-from').value>=today()?q('#desk-from').value:today()).slice(0,7));q('#bulk-excluded').replaceChildren();q('#bulk-add-excluded').disabled=false;q('#lesson-error').textContent='';q('#bulk-history-status').textContent='';q('#bulk-history').replaceChildren(new Option('履歴を読み込み中…',''));q('#bulk-load-history').disabled=true;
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
   await busy(q('#lesson-preview'),async()=>{const plan=bulkPayload(),result=await api('/api/admin/bulk-lessons/preview','POST',plan);bulkPlan={...plan,revision:result.revision};
    q('#lesson-review-summary').textContent=plan.instructor+' ／ '+plan.from.replace(/-/g,'/')+'〜'+plan.to.replace(/-/g,'/')+'\n'+result.days+'日・'+result.total+'枠（新規 '+result.created+'枠、登録済み '+result.existing+'枠）'+'\n除外日 '+result.excluded_days+'日 ／ 過去の時間 '+result.skipped_past+'枠・休業日など '+result.skipped_closed+'枠を除外';
    renderBulkReviewCalendar(plan,result);
    q('#lesson-days-edit').hidden=true;q('#lesson-days-review').hidden=false;q('#lesson-review-heading').focus();});return;
  }
  await busy(q('#lesson-save'),async()=>{if(!bulkPlan)throw Error('登録内容を確認してください。');const plan=bulkPlan,result=await api('/api/admin/bulk-lessons','POST',plan);closeDialog('lesson-days-dialog');q('#desk-from').value=q('#desk-to').value=result.dates[0].date;deskPage=1;q('#desk-state').value='';q('#desk-search').value='';await reloadSettings();q('#desk-resource').value=plan.instructor;await loadDesk();switchAdminView('availability');say(plan.instructor+'：'+result.days+'日分を一括登録しました。新規 '+result.created+'枠、登録済み '+result.existing+'枠はそのままです。曜日と時間を履歴に保存しました。');bulkPlan=null;});
 },'#lesson-error');
};


for(const [i,name] of [...'日月火水木金土'].entries()){
 const label=node('label'),input=node('input');input.type='checkbox';input.value=i;input.defaultChecked=input.checked=true;label.append(input,document.createTextNode(name));q('#weekdays').append(label);
}
function slotResourceChanged(){
 const resource=q('#resource').value,group=!instructors.slice(0,3).includes(resource);
 q('#capacity-label').hidden=!group;q('#capacity').value=group?'10':'1';
 const menu=resource==='サロン'?'サロン':Object.entries(menuLabels).find(([key,value])=>value===resource)?.[0];
 if(group&&menu)q('#capacity').value=String(config.menus[menu].capacity);
 q('#slot-start').value=group?'12:30':'10:00';q('#slot-end').value=group?'15:30':'12:00';
 q('#slot-help').textContent=group?'指定した時間帯で、1日につき1枠を作ります。定員とご案内も設定できます。':'指定した時間帯に30分ごとの個人レッスン枠を作ります。例：10:00〜12:00なら4枠です。';
}
q('#resource').onchange=slotResourceChanged;
q('#new-slots').onclick=()=>{
 if(!readyForSlots())return;q('#slot-form').reset();options(q('#resource'),instructors.map(v=>[v,v]));
 if(q('#desk-resource').value)q('#resource').value=q('#desk-resource').value;
 q('#from').value=q('#to').value=q('#desk-from').value||today();q('#slot-error').textContent='';slotResourceChanged();openDialog('slot-dialog');
};
q('#slot-form').onsubmit=event=>{
 event.preventDefault();run(()=>busy(q('#add'),async()=>{
  const from=q('#from').value,to=q('#to').value,weekdays=all('#weekdays input:checked').map(n=>+n.value),resource=q('#resource').value,group=!instructors.slice(0,3).includes(resource);
  const start=minutes(q('#slot-start').value),end=minutes(q('#slot-end').value);
  if(!from||!to||from>to||(new Date(to)-new Date(from))/86400000>=366||!weekdays.length)throw Error('期間（366日以内）と曜日を確認してください。');
  if(!Number.isFinite(start)||!Number.isFinite(end)||start<600||end>1320||end<=start||start%30||end%30||(group&&end-start>240))throw Error('時刻は10:00〜22:00の30分単位で選んでください。サロンなどは4時間以内です。');
  const slots=[];
  for(let day=from;day<=to;day=deskDateShift(day,1)){
   if(!weekdays.includes(new Date(day+'T00:00:00Z').getUTCDay()))continue;
   for(let t=start;t<end;t+=group?end-start:30){const starts_at=day+'T'+timeLabel(t)+':00+09:00';if(new Date(starts_at)<=new Date())continue;slots.push({resource,starts_at,enabled:true,duration:group?end-start:30,capacity:group?+q('#capacity').value:1,fee:q('#fee').value,note:q('#note').value});}
  }
  if(!slots.length||slots.length>500)throw Error('これからの日時を1〜500枠で指定してください。');
  if(!confirm(resource+'\n'+from+'〜'+to+'\n'+q('#slot-start').value+'〜'+q('#slot-end').value+'：'+slots.length+'枠\n同じ枠がある場合は定員・ご案内を更新し、受付を再開します。追加しますか？'))return;
  await api('/api/admin/desk/slots','POST',{slots,revision:deskData?.settings_revision||config.revision});
  closeDialog('slot-dialog');await reloadSettings();q('#desk-from').value=q('#desk-to').value=from;q('#desk-resource').value=resource;q('#desk-state').value='';q('#desk-search').value='';deskPage=1;switchAdminView('availability');say(slots.length+'枠を保存しました。');
 }), '#slot-error');
};
window.changeDeskSlot=async row=>{
 if(!readyForSlots())return;
 if(!confirm(deskDay(row.starts_at)+' '+deskTime(row.starts_at)+' '+row.resource+'\n'+(row.enabled?'受付を停止します。登録済みの予約はそのまま残ります。':'受付を再開します。')))return;
 await api('/api/admin/desk/slots','POST',{revision:deskData.settings_revision,slots:[{resource:row.resource,starts_at:row.starts_at,enabled:!row.enabled,duration:row.group?row.duration:30,capacity:row.capacity,fee:row.session?.fee||'',note:row.session?.note||''}]});
 q('#desk-detail').close();await reloadSettings();await loadDesk();say(row.enabled?'この枠の受付を停止しました。':'この枠の受付を再開しました。');
};
})();
