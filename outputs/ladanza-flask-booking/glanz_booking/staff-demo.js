/* Isolated practice data. This adapter never calls a booking API. */
'use strict';
if (new URLSearchParams(location.search).get('demo') === '1') {
  window.glanzDemo = (() => {
    let counter = 100;
    const id = () => (++counter).toString(16).padStart(32, '0');
    const day = offset => {const local=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Tokyo'}).format(new Date());const d=new Date(local+'T00:00:00Z');d.setUTCDate(d.getUTCDate()+offset);return d.toISOString().slice(0,10);};
    const slots = [];
    for (const offset of [0,1,2]) {
      for (const teacher of ['大村 尊','大村 友恵','村松 樹']) {
        for (const time of ['16:00','16:30','17:00']) slots.push({id:id(),menu:'個人レッスン 30分',instructor:teacher,starts_at:day(offset)+'T'+time+':00+09:00',duration:30,capacity:1,enabled:true,session:{}});
      }
      slots.push({id:id(),menu:'サロンドグランツ',instructor:'スタジオ主催',starts_at:day(offset)+'T12:30:00+09:00',duration:180,capacity:20,enabled:true,session:{fee:'練習用の料金表示'}});
    }
    const bookings = [
      {id:id(),slot_id:slots[19].id,name:'練習用のお客様 A',party_size:2,memo:'お電話での代理予約（練習用）',version:1,status:'confirmed',source:'staff',history:[]},
      {id:id(),slot_id:slots[10].id,name:'練習用のお客様 B',party_size:1,memo:'',version:1,status:'confirmed',source:'staff',history:[]}
    ];
    const requests = new Map();
    let bulkHistory = [];
    const count = sid => bookings.filter(b=>b.slot_id===sid&&b.status==='confirmed').reduce((n,b)=>n+b.party_size,0);
    const detail = b => ({...b,...Object.fromEntries(['menu','instructor','starts_at','session'].map(k=>[k,slots.find(s=>s.id===b.slot_id)[k]])),line_linked:false});
    function slotDetail(slot){let deadline=new Date(slot.starts_at);if(slot.instructor==='大村 友恵')deadline=new Date(deadline.getTime()-5*3600000);else if(slot.instructor==='別當 純也'){const previous=new Date(slot.starts_at.slice(0,10)+'T00:00:00Z');previous.setUTCDate(previous.getUTCDate()-1);deadline=new Date(previous.toISOString().slice(0,10)+'T22:00:00+09:00');}return {...slot,booking_deadline:deadline.toISOString()};}
    function change(b, action, before) {b.history.push({at:new Date().toISOString(),actor:'練習中のスタッフ',action,before,after:{slot_id:b.slot_id,name:b.name,party_size:b.party_size,memo:b.memo,status:b.status}});b.version++;}
    return {async request(path,method,body) {
      if(path==='/api/admin/state')return structuredClone({slots:slots.map(slotDetail),bookings:bookings.map(detail),actor:{id:'practice',name:'練習中のスタッフ',role:'reception'},migration:null,intake_enabled:true});
      if(path==='/api/admin/bookings'&&requests.has(body.request_id))return {ok:true,calendar_synced:true,booking_id:requests.get(body.request_id)};
      if(path.startsWith('/api/admin/bookings')&&method==='POST'){
        const bid=path.split('/')[4],existing=bookings.find(b=>b.id===bid);
        if(path.endsWith('/cancel')){if(!existing)throw Error('練習用の予約が見つかりません。');const before=structuredClone(existing);existing.status='cancelled';change(existing,'予約をキャンセル',before);return {ok:true,calendar_synced:true};}
        const slot=slots.find(s=>s.id===body.slot_id);if(!slot)throw Error('予約時間を選んでください。');
        const held=existing?.slot_id===slot.id?existing.party_size:0;
        if(!slot.enabled||count(slot.id)-held+body.party_size>slot.capacity)throw Error('人数が空き枠を超えています。');
        if(existing){const before=structuredClone(existing);Object.assign(existing,{slot_id:body.slot_id,name:body.name,party_size:body.party_size,memo:body.memo});change(existing,'予約を変更',before);}
        else {const b={id:id(),slot_id:body.slot_id,name:body.name,party_size:body.party_size,memo:body.memo,status:'confirmed',source:'staff',version:0,history:[]};change(b,'予約を追加',null);bookings.push(b);requests.set(body.request_id,b.id);}
        return {ok:true,calendar_synced:true};
      }
      if(path==='/api/admin/bulk-lessons/history')return structuredClone({history:bulkHistory});
      if((path==='/api/admin/bulk-lessons/preview'||path==='/api/admin/bulk-lessons')&&method==='POST'){
        const pending=[],dates=[],end=new Date(body.to+'T00:00:00Z');let skipped_past=0,excluded_days=0,created=0,existing=0;
        for(let day=new Date(body.from+'T00:00:00Z');day<=end;day.setUTCDate(day.getUTCDate()+1)){
          const date=day.toISOString().slice(0,10),rows=body.weekdays[String((day.getUTCDay()+6)%7)]||[],times=[];let added=0,known=0;
          if(body.excluded_dates.includes(date)){if(rows.length)excluded_days++;continue;}
          for(const row of [...rows].sort((a,b)=>a.time.localeCompare(b.time))){
            const starts_at=date+'T'+row.time+':00+09:00';if(new Date(starts_at)<=new Date()){skipped_past++;continue;}
            times.push(row.time);if(slots.some(s=>s.menu==='個人レッスン 30分'&&s.instructor===body.instructor&&s.starts_at===starts_at))known++;
            else{added++;pending.push({menu:'個人レッスン 30分',instructor:body.instructor,starts_at,duration:30,capacity:1,enabled:true,session:{}});}
          }
          if(times.length)dates.push({date,times,created:added,existing:known});created+=added;existing+=known;
        }
        if(!dates.length)throw Error('登録できる枠がありません。期間・曜日・除外日を確認してください（過去の時間は登録しません）。');
        if(created+existing>1500)throw Error('1回に登録できる枠は1500枠までです。期間を短くしてください。');
        const result={instructor:body.instructor,from:body.from,to:body.to,days:dates.length,dates,created,existing,total:created+existing,skipped_past,excluded_days};
        if(path==='/api/admin/bulk-lessons'){
          for(const slot of pending)slots.push({id:id(),...slot});
          if(!bulkHistory.some(h=>JSON.stringify(h.configuration)===JSON.stringify(body))){bulkHistory.unshift({id:id(),created_at:new Date(Date.now()+9*3600000).toISOString().replace('Z','+09:00'),actor:'練習中のスタッフ',total:result.total,configuration:structuredClone(body)});const count={};bulkHistory=bulkHistory.filter(h=>{const teacher=h.configuration.instructor;count[teacher]=(count[teacher]||0)+1;return count[teacher]<=10;});}
        }
        return result;
      }
      if(path==='/api/admin/lesson-days'&&method==='POST'){
        let created=0,existing=0;
        for(const item of body.days){const start=new Date(item.date+'T'+item.start+':00+09:00'),end=new Date(item.date+'T'+item.end+':00+09:00');for(let time=start;time<end;time=new Date(time.getTime()+30*60000)){const hour=String(new Date(time.getTime()+9*3600000).getUTCHours()).padStart(2,'0'),minute=String(time.getUTCMinutes()).padStart(2,'0'),starts_at=item.date+'T'+hour+':'+minute+':00+09:00';if(slots.some(s=>s.instructor===body.instructor&&s.menu==='個人レッスン 30分'&&s.starts_at===starts_at))existing++;else{slots.push({id:id(),menu:'個人レッスン 30分',instructor:body.instructor,starts_at,duration:30,capacity:1,enabled:true,session:{}});created++;}}}
        return {created,existing,total:created+existing,days:body.days.length};
      }
      if(path==='/api/admin/slots'&&method==='POST'){
        for(const input of body.slots){const existing=slots.find(s=>s.starts_at===input.starts_at&&s.instructor===input.instructor&&s.menu===input.menu);if(existing&&count(existing.id)>input.capacity)throw Error('予約済みの人数より定員を少なくできません。');}
        for(const input of body.slots){const existing=slots.find(s=>s.starts_at===input.starts_at&&s.instructor===input.instructor&&s.menu===input.menu);if(existing)Object.assign(existing,input);else slots.push({id:id(),enabled:true,...input});}return {ok:true};
      }
      throw Error('この操作は練習画面では利用できません。');
    }};
  })();
}

