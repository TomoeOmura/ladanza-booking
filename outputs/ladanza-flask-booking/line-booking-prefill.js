(async function continueLineBooking(){
  if(source!=='line'||params.get('line_booking')!=='1')return;
  const menu=params.get('menu'),teacher=params.get('instructor'),startsAt=params.get('starts_at');
  const validTeacher=groupMenus.has(menu)?teacher==='スタジオ主催':teachers.includes(teacher);
  if(!publicMenus.includes(menu)||!validTeacher||!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:00\+09:00$/.test(startsAt||'')){
    showMessage('LINEでの選択内容を確認できません。メニューから選び直してください。');
    return;
  }
  chooseMenu(menu);state.teacher=teacher;
  select('[data-menu]',Array.from(document.querySelectorAll('[data-menu]')).find(el=>el.dataset.menu===menu));
  if(!groupMenus.has(menu))select('[data-teacher]',Array.from(document.querySelectorAll('[data-teacher]')).find(el=>el.dataset.teacher===teacher));
  await go(2);
  if(state.step!==2||state.menu!==menu||state.teacher!==teacher)return;
  const chosen=state.slots.find(slot=>slot.starts_at===startsAt&&slot.available===true);
  if(!chosen){
    if(!document.querySelector('#message').textContent)showMessage('選択された枠は現在予約できません。別の日付・時間をお選びください。');
    return;
  }
  state.slot=chosen;go(3);
})();
