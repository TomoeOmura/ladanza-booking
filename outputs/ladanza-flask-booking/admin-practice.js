/* Explicit practice mode: all admin calls stay inside this page and disappear on reload. */
(()=>{
 if(new URLSearchParams(location.search).get('demo')!=='1')return;
 window.LADANZA_PRACTICE=true;
 const clone=x=>JSON.parse(JSON.stringify(x));
 const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Tokyo',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date()),shift=(day,n)=>{const d=new Date(day+'T00:00:00Z');d.setUTCDate(d.getUTCDate()+n);return d.toISOString().slice(0,10);};
 const teachers=['大村 尊','大村 友恵','廣瀬 裕貴'],groups={'サロン':'サロン','チャーター':'チャーター 30分','テーマパークダンス':'テーマパークダンス 60分','社会人サークル':'社会人サークル 60分'},resources=[...teachers,...Object.keys(groups)];
 const menus={'個人レッスン 60分':{duration:60,capacity:1},'個人レッスン 30分':{duration:30,capacity:1},'無料体験 20分':{duration:20,capacity:1},'初心者パック 30分':{duration:30,capacity:1},'初級パック 30分':{duration:30,capacity:1},'サロン':{duration:120,capacity:10},'チャーター 30分':{duration:120,capacity:6},'テーマパークダンス 60分':{duration:60,capacity:15},'社会人サークル 60分':{duration:60,capacity:10}};
 const actor={id:'practice-owner',name:'練習用の管理者',role:'owner'},emptyWeek=()=>Object.fromEntries(Array.from({length:7},(_,i)=>[String(i),[]]));
 let settings={open_time:'10:00',close_time:'22:00',slot_interval:30,instructor_slots:Object.fromEntries(resources.map(r=>[r,emptyWeek()])),date_overrides:Object.fromEntries(resources.map(r=>[r,{}])),menus:clone(menus),recurrence_rules:{},revision:'practice-1',actor};
 for(let d=0;d<3;d++){const day=shift(today,d);for(const r of teachers)settings.date_overrides[r][day]=['16:00','16:30','17:00'];settings.date_overrides['サロン'][day]=['12:30'];}
 let sequence=2,version=1,accounts=[],bookings=[];
 function makeBooking(id,resource,at,name,size=1){const key=groups[resource]||'個人レッスン 30分',start=at+'+09:00';return {id,event_id:id,revision:'practice-'+version,kind:'booking',customer_name:name,party_size:size,memo:'練習用の予約です',resource,instructor:groups[resource]?'スタジオ主催':resource,menu_key:key,menu:groups[resource]?resource:key,starts_at:start,ends_at:end(start,menus[key].duration),status:'confirmed',reservation_number:'練習-'+id,updated_by:'',updated_at:''};}
 function end(start,duration){const d=new Date(new Date(start).getTime()+duration*60000);return new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Tokyo',year:'numeric',month:'2-digit',day:'2-digit'}).format(d)+'T'+new Intl.DateTimeFormat('en-GB',{timeZone:'Asia/Tokyo',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}).format(d)+'+09:00';}
 bookings=[makeBooking('practice-1','サロン',shift(today,1)+'T12:30:00','練習用のお客様 A',2),makeBooking('practice-2',teachers[0],shift(today,1)+'T16:00:00','練習用のお客様 B')];
 const labels=(resource,day)=>{const base=settings.date_overrides[resource][day]??settings.instructor_slots[resource][String((new Date(day+'T00:00:00Z').getUTCDay()+6)%7)]??[],custom=settings.admin_slots?.[resource]?.[day]||{};return [...new Set([...base,...Object.keys(custom)])].filter(t=>custom[t]?custom[t].enabled:true).sort();};
 function rows(from,to){const result=new Map();let day=from;for(let count=0;day<=to&&count<62;day=shift(day,1),count++){for(const resource of resources){const menu=groups[resource]||'個人レッスン 30分';for(const label of labels(resource,day)){const starts_at=day+'T'+label+':00+09:00';result.set(resource+'|'+starts_at,{id:resource+'|'+starts_at,resource,starts_at,duration:settings.menus[menu].duration,capacity:settings.menus[menu].capacity,enabled:true,group:!!groups[resource]});}}}for(const b of bookings){if(b.starts_at.slice(0,10)<from||b.starts_at.slice(0,10)>to)continue;const id=b.resource+'|'+b.starts_at;if(!result.has(id))result.set(id,{id,resource:b.resource,starts_at:b.starts_at,duration:settings.menus[b.menu_key].duration,capacity:settings.menus[b.menu_key].capacity,enabled:false,group:!!groups[b.resource]});}for(const resource of resources)for(const [day,slots] of Object.entries(settings.admin_slots?.[resource]||{})){if(day<from||day>to)continue;for(const [label,value] of Object.entries(slots)){const starts_at=day+'T'+label+':00+09:00',id=resource+'|'+starts_at;result.set(id,{...(result.get(id)||{}),id,resource,starts_at,duration:value.duration,capacity:value.capacity,enabled:value.enabled,group:!!groups[resource],session:value});}}for(const row of result.values()){const members=bookings.filter(b=>b.resource===row.resource&&(row.group?b.starts_at===row.starts_at:new Date(b.starts_at)<new Date(end(row.starts_at,row.duration))&&new Date(b.ends_at)>new Date(row.starts_at)));row.booking_ids=members.map(b=>b.id);row.booked=members.filter(b=>b.status==='confirmed').reduce((n,b)=>n+b.party_size,0);row.remaining=Math.max(0,row.capacity-row.booked);row.blocked=!row.group&&row.booked>0;row.calendar_notes=[];row.state=new Date(row.starts_at)<=new Date()?'ended':!row.enabled?'stopped':!row.remaining?'full':'available';}return [...result.values()];}
 const response=(data,status=200)=>({ok:status<400,status,json:async()=>clone(data)});
 window.fetch=async(url,options={})=>{
  const parsed=new URL(typeof url==='string'?url:url.url,location.origin);if(parsed.origin!==location.origin||!parsed.pathname.startsWith('/api/admin/'))throw Error('練習画面では外部へ送信しません');
  const path=parsed.pathname,params=parsed.searchParams,method=options.method||'GET',payload=options.body?JSON.parse(options.body):null;
  if(path==='/api/admin/login')return response({token:'practice-only',actor});
  if(path==='/api/admin/settings'){if(method==='PUT'){settings={...settings,...payload,revision:'practice-'+(++version),actor};}return response(settings);}
  if(path==='/api/admin/bulk-lessons/history')return response({history:settings.bulk_history||[]});
  if(path==='/api/admin/bulk-lessons/preview'||path==='/api/admin/bulk-lessons'){
   if(!teachers.includes(payload.instructor))return response({detail:'先生を選んでください'},400);
   if(path.endsWith('bulk-lessons')&&payload.revision!==settings.revision)return response({detail:'設定が更新されています。確認し直してください'},409);
   const changed=clone(settings),dates=[];let skipped_past=0,skipped_closed=0;
   for(let day=payload.from;day<=payload.to;day=shift(day,1)){
    if(payload.excluded_dates.includes(day))continue;
    const weekday=String((new Date(day+'T00:00:00Z').getUTCDay()+6)%7),result={date:day,times:[],created:0,existing:0};
    for(const row of payload.weekdays[weekday]||[]){
     if(new Date(day+'T'+row.time+':00+09:00')<=new Date()){skipped_past++;continue;}
     if(settings.date_overrides[payload.instructor][day]?.length===0){skipped_closed++;continue;}
     const stored=settings.admin_slots?.[payload.instructor]?.[day]?.[row.time];
     const existing=!!stored||labels(payload.instructor,day).includes(row.time);
     if(!existing){changed.admin_slots||={};changed.admin_slots[payload.instructor]||={};changed.admin_slots[payload.instructor][day]||={};changed.admin_slots[payload.instructor][day][row.time]={enabled:true,duration:30,capacity:1};}
     result.times.push(row.time);result[existing?'existing':'created']++;
    }
    if(result.times.length)dates.push(result);
   }
   if(!dates.length)return response({detail:'登録できる予約枠がありません'},400);
   const result={dates,days:dates.length,total:dates.reduce((n,d)=>n+d.times.length,0),created:dates.reduce((n,d)=>n+d.created,0),existing:dates.reduce((n,d)=>n+d.existing,0),skipped_past,skipped_closed,excluded_days:payload.excluded_dates.length,revision:settings.revision};
   if(path.endsWith('bulk-lessons')){const configuration=clone(payload);delete configuration.revision;changed.bulk_history=[{id:'practice-history-'+(++version),configuration,total:result.total,created_at:new Date().toISOString()},...(changed.bulk_history||[])].slice(0,30);changed.revision='practice-'+version;settings=changed;}
   return response(result);
  }
  if(path==='/api/admin/desk/slots'){
   if(payload.revision!==settings.revision)return response({detail:'設定が更新されています。更新してください'},409);
   for(const s of payload.slots){const day=s.starts_at.slice(0,10),label=s.starts_at.slice(11,16);settings.admin_slots||={};settings.admin_slots[s.resource]||={};settings.admin_slots[s.resource][day]||={};settings.admin_slots[s.resource][day][label]=clone(s);}
   settings.revision='practice-'+(++version);return response({saved:payload.slots.length,revision:settings.revision});
  }
  if(path==='/api/admin/desk')return response({from:params.get('from'),to:params.get('to'),rows:rows(params.get('from'),params.get('to')),bookings,actor,updated_at:new Date().toISOString(),settings_revision:settings.revision});
  if(path==='/api/admin/desk/choices'){
   const resource=params.get('resource'),day=params.get('date'),menu=params.get('menu'),exclude=params.get('exclude'),duration=settings.menus[menu].duration,capacity=settings.menus[menu].capacity;const slots=[];
   for(const label of labels(resource,day)){const start=day+'T'+label+':00+09:00';if(new Date(start)<=new Date())continue;const conflicts=bookings.filter(b=>b.id!==exclude&&b.status==='confirmed'&&b.resource===resource&&new Date(b.starts_at)<new Date(end(start,duration))&&new Date(b.ends_at)>new Date(start));const used=conflicts.reduce((n,b)=>n+b.party_size,0);if(used<capacity)slots.push({starts_at:start,duration,remaining:capacity-used});}
   const current=bookings.find(b=>b.id===exclude&&b.resource===resource&&b.starts_at.slice(0,10)===day&&b.menu_key===menu);if(current){const found=slots.find(s=>s.starts_at===current.starts_at);if(found)found.current=true;else slots.push({starts_at:current.starts_at,duration,current:true,remaining:current.party_size});}return response({slots,group:!!groups[resource]});
  }
  if(path.startsWith('/api/admin/desk/bookings')){
   const id=path.split('/')[5],old=bookings.find(b=>b.id===id);if(id&&!old)return response({detail:'予約が見つかりません'},404);if(old&&payload.expected_revision!==old.revision)return response({detail:'別の画面で更新されています'},409);
   if(path.endsWith('/cancel')){old.status='cancelled';old.revision='practice-'+(++version);return response({booking:old});}
   const booking=makeBooking(old?.id||'practice-'+(++sequence),payload.resource,payload.starts_at.slice(0,19),payload.name,payload.party_size);booking.menu_key=payload.menu;booking.menu=groups[payload.resource]?payload.resource:payload.menu;booking.ends_at=end(booking.starts_at,settings.menus[payload.menu].duration);booking.memo=payload.memo;booking.revision='practice-'+(++version);booking.updated_by=actor.name;if(old)bookings[bookings.indexOf(old)]=booking;else bookings.push(booking);return response({booking},old?200:201);
  }
  if(path==='/api/admin/bookings')return response({date:params.get('date'),events:bookings.filter(b=>b.starts_at.startsWith(params.get('date'))),availability:[],updated_at:new Date().toISOString()});
  if(path==='/api/admin/month'){const month=params.get('month'),first=month+'-01',last=new Date(Number(month.slice(0,4)),Number(month.slice(5)),0).getDate();return response({month,days:Array.from({length:last},(_,i)=>{const day=shift(first,i),counts={};for(const b of bookings.filter(b=>b.starts_at.startsWith(day))){counts[b.resource]||={bookings:0,cancelled:0,calendar:0};counts[b.resource][b.status==='confirmed'?'bookings':'cancelled']++;}return {date:day,counts,availability:Object.fromEntries(resources.map(r=>[r,labels(r,day).length?'available':'closed']))};})});}
  if(path.startsWith('/api/admin/staff')){if(method==='GET')return response({accounts});const isInvite=path.endsWith('/invite'),id=path.split('/')[4]==='invite'?null:path.split('/')[4],old=accounts.find(a=>a.id===id),account={id:id||'practice-staff-'+accounts.length,name:payload.name,username:payload.username,role:'reception',enabled:isInvite?false:payload.enabled,pending:isInvite,version:(old?.version||0)+1};if(old)accounts[accounts.indexOf(old)]=account;else accounts.push(account);return response(account);}
  if(path==='/api/admin/password')return response({token:'practice-only',actor});
  return response({detail:'この操作は練習画面では利用できません'},400);
 };
})();
