let rpWeeks=[],rpWeek=TODAY,rpPinnedWeek=false;
function rpRefreshWeeks(){
 const friday=dayDelta(TODAY,-((new Date(TODAY+'T00:00Z').getUTCDay()+2)%7));
 const datesFor=source=>Object.keys(source||{}).filter(day=>scope==='all'||Object.keys(source[day]).some(scopeOK));
 const recorded=[...rpDates,...datesFor(db.notes),...datesFor(db.weekly)].filter(d=>rpValidDate(d)&&d<=TODAY);
 if(!rpPinnedWeek)rpWeek=recorded.sort().at(-1)||TODAY;
 const weeks=new Set([TODAY,rpWeek,...recorded]);
 for(let i=0;i<8;i++)weeks.add(dayDelta(friday,-7*i));
 rpWeeks=[...weeks].filter(d=>rpValidDate(d)&&d<=TODAY).sort().reverse();
 // 周报可以没有本周发奖期。此时只允许前溯，不使用未来数据。
 rpDate=rpDates.find(d=>d<=rpWeek)||rpWeek;
}
function rpChange(day){
 if(day==='choose'){
  byId('rp-week').value=rpWeek;
  modal('选择周报截止日期',`<label class="field">周报日期<input type="date" id="rp-day" value="${rpWeek}" max="${TODAY}"></label>`,
    btn('取消','closeModal()')+btn('查看周报',"rpChange(byId('rp-day').value)",'primary'),430);
  return;
 }
 if(!rpValidDate(day)||day>TODAY)return toast('请选择不晚于今天的日期');
 rpPinnedWeek=true;
 rpWeek=day;
 closeModal();
 render();
}
function rpWeekBanner(){
 if(!rpDates.includes(rpDate))return '<div class="notice" style="margin-bottom:16px">截至本周报日期暂无任务或奖励归档，可先登记周活跃和运营记录。</div>';
 return rpWeek===rpDate?'':`<div class="notice" style="margin-bottom:16px">${rpWeek} 当日无发奖记录。任务、月内成员分层和奖励沿用 ${rpDate} 归档，周活跃和运营记录对应 ${rpWeek} 截止的七天。</div>`;
}
