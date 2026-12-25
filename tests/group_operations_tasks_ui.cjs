
// Run only against a dedicated, freshly seeded instance:
//   python scripts/run_group_operations.py --port 8898
//   node tests/group_operations_tasks_ui.cjs 8898
// Requires the existing Playwright test harness, not an application dependency.
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const port=Number(process.argv[2]);
assert(Number.isInteger(port)&&port>=1024&&port<=65535,'Supply the isolated instance port');
const origin=`http://127.0.0.1:${port}`;
(async()=>{
 const browser=await chromium.launch({headless:true,args:['--disable-background-networking'],
  ...(process.env.GROUP_OPS_TEST_BROWSER?{executablePath:process.env.GROUP_OPS_TEST_BROWSER}:{})});
 const ctx=await browser.newContext({locale:'zh-CN',timezoneId:'Asia/Shanghai',viewport:{width:1440,height:950}});
 await ctx.route('**/*',route=>new URL(route.request().url()).origin===origin?route.continue():route.abort());
 const p=require('./group_platform_page.cjs')(await ctx.newPage());
 const errors=[],taskWrites=[];
 // Synthetic contact only. Record every write initiated by the workspace, even if blocked.
 const contactQueries=[];
 await ctx.route(origin+'/api/group-operations/contacts',route=>{
  const {query}=route.request().postDataJSON();
  contactQueries.push(query);
  const contacts=query==='梁'?[
   {id:'ou_liang1',name:'梁测试',department:'模拟一组'},
   {id:'ou_liang2',name:'梁测试',department:'模拟二组'}
  ]:query==='合成'?[{id:'ou_fixture',name:'合成需求人',department:'模拟部门'}]:[];
  return route.fulfill({json:{contacts}});
 });
 const trackTaskWrite=req=>{
  if(req.method()!=='GET'&&req.frame()===p.frameObject)
   taskWrites.push([req.method(),req.url()]);
 };
 p.on('request',trackTaskWrite);
 p.setDefaultTimeout(5500);
 p.on('pageerror',err=>errors.push(err.message));
 p.on('response',r=>{if(r.status()>=400)errors.push(r.status()+' '+new URL(r.url()).pathname)});
 const read=f=>p.evaluate(f);
 const wait=async()=>{
  await p.waitForFunction(()=>typeof opsReady!=='undefined'&&opsReady);
  await p.waitForFunction(()=>opsStopped||(!opsPending.length&&!opsSaving&&!opsMessages.length));
  assert.equal(await read(()=>opsStopped),false,await p.locator('#ops-error').textContent());
 };
 const reload=async()=>{await wait();await p.reload();await wait()};
 const click=(label,selector='#main')=>p.locator(selector).getByRole('button',{name:label,exact:true}).first().click();
 const d=t=>click(t,'#drawer'),m=t=>click(t,'#modal'),nav=t=>p.nav(t);
 // Day cells and event spans must share the same coordinates inside the embedded workspace.
 const frameBox=locator=>locator.evaluate(el=>el.getBoundingClientRect().toJSON());
 const close=()=>p.keyboard.press('Escape');
 try{
  const initial=await p.request.get(`${origin}/api/group-operations`);
  assert(initial.ok());const data=await initial.json();
  assert(data.sandbox&&data.version===1&&data.state.players[0].name==='测试玩家 0001'&&data.state.batches.length===0,
     'Requires a fresh sandbox with only synthetic records');
  await p.goto(`${origin}/static/group-operations.html#tasks`);await wait();
  const desktop=p.viewportSize();
  await p.setViewportSize({width:1280,height:650});
  const taskList=p.locator('.tsk-index .table-wrap');
  const headerY=await taskList.locator('th').first().evaluate(el=>el.getBoundingClientRect().top);
  assert(await taskList.evaluate(el=>{
   el.scrollTop=el.scrollHeight;
   const kinds=document.querySelector('#tsk-tabs').getBoundingClientRect();
   const times=document.querySelector('#tsk-times').getBoundingClientRect();
   const search=document.querySelector('.tsk-find').getBoundingClientRect();
   const rowsReachable=el.scrollHeight<=el.clientHeight+1||el.scrollTop>0;
   return rowsReachable&&kinds.bottom<=times.top&&times.bottom>=search.top&&search.bottom>=times.top&&
    document.querySelector('.tsk-footer').getBoundingClientRect().bottom<=innerHeight;
  }),'Type tabs sit above the time filters and search, scrolling stays inside the table');
  assert.equal(await taskList.locator('th').first().evaluate(el=>el.getBoundingClientRect().top),headerY);
  await p.setViewportSize(desktop);
  await click('新建事项','#top .page-actions');await p.fill('#cal-title','跨群收集 <测试>');
  assert.equal(await p.locator('#cal-owner-hint').innerText(),'不通知对方');
  await p.fill('#cal-owner','@合成');
  const contact=p.getByRole('option',{name:'合成需求人',exact:true});
  assert.equal(await contact.innerText(),'合成需求人');
  assert.equal(await contact.locator('img,.av,small').count(),0);
  assert.equal(await contact.getAttribute('title'),null);
  await contact.click();
  assert.equal(await p.inputValue('#cal-owner'),'合成需求人');
  const shift=days=>new Date(Date.parse(data.today)+days*86400000).toISOString().slice(0,10);
  await p.fill('#cal-start',shift(-2));await p.fill('#cal-end',shift(2));
  await p.locator('[name=cal-group][value="g1"]').check();
  await p.locator('[name=cal-group][value="g2"]').check();
  await p.locator('.tsk-advanced summary').click();
  await p.fill('#tsk-remind',shift(1));
  await p.getByLabel('基础奖励',{exact:true}).fill('50');
  await p.getByLabel('优秀加奖',{exact:true}).fill('100');
  await m('下一步 · 分群公告');assert.equal(await p.locator('#drawer textarea').count(),2);
  await d('保存为待发布');await d('编辑');await p.fill('#tsk-notice','第一群公告');await m('保存公告');
  await reload();
  assert.equal(await read(()=>db.tasks[0].notices.g1),'第一群公告');
  await p.fill('.tsk-find','跨群收集');
  const publishedRow=p.locator('#tsk-results tbody tr').filter({hasText:'跨群收集 <测试>'});
  await publishedRow.locator('.tsk-name').click();await m('详情与发布');await d('分群公告');await d('登记发布');
  assert.match(await p.locator('#modal').innerText(),/不会通知需求人、其他同事或玩家/);
  await m('确认登记');
  await wait();const published=await read(()=>db.tasks[0]);
  assert.equal(published.requesterId,'ou_fixture');
  assert.equal(published.status,'进行中');
  await d('任务详情');
  assert.match(await p.locator('#drawer').innerText(),/负责人、群组和奖励规则已锁定/);
  await d('修改截止日');
  await p.fill('#task-end-date',shift(-3));
  assert(await p.getByRole('button',{name:'保存日期',exact:true}).isDisabled());
  await p.fill('#task-end-date',shift(-1));
  assert.match(await p.locator('#task-end-hint').innerText(),/提醒日期/);
  await m('保存日期');await reload();
  assert.deepEqual(await read(()=>db.tasks[0]),{...published,end:shift(-1),remind:shift(-1)});
  await p.fill('.tsk-find',published.title);
  assert.match(await publishedRow.innerText(),/已结束/);
  await publishedRow.locator('.tsk-name').click();await d('修改截止日');
  await p.fill('#task-end-date',data.today);await m('保存日期');await wait();
  assert.match(await publishedRow.innerText(),/今天截止/);
  await p.locator('#drawer .tsk-tabs button').filter({hasText:'参与名单'}).click();
  await d('豁免');await p.fill('#tsk-reason','请假');await m('确认豁免');
  await d('登记提醒');
  assert.match(await p.locator('#modal').innerText(),/不会通知同事或玩家/);
  await m('记录已提醒');await wait();
  p.off('request',trackTaskWrite);
  assert.deepEqual(taskWrites.filter(([method])=>method!=='PUT'),[['POST',origin+'/api/group-operations/contacts']]);
  assert(taskWrites.some(([method])=>method==='PUT'));
  assert(taskWrites.every(([method,url])=>method!=='PUT'||url===origin+'/api/group-operations'));
  assert.equal(await read(()=>db.tasks[0].reminders[0].pids.length),234);
  await d('关联反馈');
  await p.fill('#iaInput','P0001\t1\t豁免\nP0002\t1\t有效\nP0002\t2\t重复\nP0003\t0\t次数错误\nP-XYZ\t1\t查无此人');
  assert.match(await p.locator('#iaPreview').innerText(),/可关联 1 条/);
  await m('确认关联');await d('关联反馈');
  await p.locator('#iaFile').setInputFiles({name:'answers.csv',mimeType:'text/csv',
   buffer:Buffer.from('\ufeff玩家编号,次数,答卷\r\n8000003(3018),1,"多行,带""引号""\n第二行"\r\nP0004,3,新样本\r\n')});
  await p.getByText(/可关联 2 条/).first().waitFor();await m('确认关联');
  assert.equal(await read(()=>db.tasks[0].responses[1].text),'多行,带"引号"\n第二行');
  await d('补录');await p.fill('#tsk-text','补录反馈');await m('保存并待复核');
  await d('结束收集');await m('结束并去标注');
  await d('优秀');await d('有效');await d('AI 作答');await d('无效');
  await d('确认标注结果');await m('确认并进入结算');await wait();
  assert.equal(await read(()=>qrTotal(qrCompute().items)),200);
  await d('保存批次');await m('确认保存');await d('TXT 预览');
  const download=p.waitForEvent('download');await m('下载 TXT');const dl=await download;
  const stream=await dl.createReadStream(),chunks=[];for await(const chunk of stream)chunks.push(chunk);
  assert.equal(Buffer.concat(chunks).toString(),'3018\t8000002\t301-150\r\n3018\t8000003\t301-50\r\n');
  await m('关闭');await d('作废批次');await m('确认作废');await reload();
  assert.equal(await read(()=>db.tasks[0].status),'待结算');
  await nav('奖励整理');await click('全选任务');await click('合并预览 · 2');
  await p.getByLabel('计划发放',{exact:true}).fill(await read(()=>TODAY));
  await d('其他奖励');await p.selectOption('#qr-other-p','P0002');await p.fill('#qr-other-value','15');
  await p.fill('#qr-other-reason','活动协助');await m('保存');await d('保存批次');await m('确认保存');await wait();
  await d('确认已发放');await m('确认发放记录');await reload();
  assert.deepEqual(await read(()=>db.batches.map(b=>b.status)),['已发放','已作废']);
  assert.deepEqual(await read(()=>db.batches[0].tids.map(id=>task(id).status)),['已完成','已完成']);
  assert.equal(await read(()=>player('P0002').history.filter(h=>h.bid===db.batches[0].id).length),3);
  assert(await read(()=>db.batches[0].items.every(x=>qrTotal(player(x.pid).history.filter(h=>h.bid===db.batches[0].id))===x.amount)));
  await p.locator('#main .tabs button').filter({hasText:'历史明细'}).click();
  await p.getByLabel('搜索历史记录').fill('活动协助');
  assert.match(await p.locator('#qr-hist').innerText(),/15/);
  await nav('运营首页');
  assert.doesNotMatch(await p.locator('#main').innerText(),/最近一期记录/);
  await nav('运营事项');await click('参与总表','#top .page-actions');await p.selectOption('#mxStatus',{label:'有豁免'});
  assert.equal(await p.locator('#mxContent tbody tr').count(),1);
  await d('历史参与');await p.fill('#periodQ','P0002');
  assert.equal(await p.locator('#periodRows tbody tr').count(),1);
  assert.match(await p.locator('#periodRows tbody').innerText(),/测试玩家 0002/);await close();
  await nav('质量标注');await click('复核');await d('优秀');await d('有效');
  await d('确认标注结果');await m('确认并进入结算');await wait();
  await d('保存批次');await m('确认保存');await reload();
  assert.equal(await read(()=>task('T002').status),'待发放');
  await nav('任务日历');await click('周');await click('下一周');await click('今天');await click('月');
  await wait();

  // The second row is a complete week of the current month, independent of the sandbox clock.
  const legend=kind=>p.locator(`#main .cal-legend button[data-kind="${kind}"]`).click();
  const barKinds=()=>p.locator('#main .cal-bar').evaluateAll(bars=>[...new Set(bars.map(b=>b.dataset.kind))].sort());
  async function openDate(selector,date){
   await p.locator(selector).click();
   assert.equal(await p.inputValue('#cal-start'),date);assert.equal(await p.inputValue('#cal-end'),date);
   assert.equal(await p.inputValue('#cal-title'),'');
  }
  const weekDates=await p.locator('.cal-week').nth(1).locator('.cal-date').evaluateAll(days=>days.map(d=>d.dataset.date));
  const start=weekDates[1],end=weekDates[3],taskCount=await read(()=>db.tasks.length);
  await openDate(`.cal-date[data-date="${start}"]`,start);
  await p.locator('#modal .cal-types button[data-kind="special"]').click();
  await p.fill('#cal-title','版本排期');await p.fill('#cal-end',end);await p.fill('#cal-note','三日节点');
  await m('保存排期');await reload();
  const [saved]=await read(()=>db.calendarItems);
  assert.deepEqual([saved.title,saved.kind,saved.start,saved.end,saved.note],['版本排期','special',start,end,'三日节点']);
  assert.equal(await read(()=>db.tasks.length),taskCount);
  await legend('special');assert.deepEqual(await barKinds(),['special']);
  const savedBar=p.locator(`.cal-bar[data-id="${saved.id}"][data-kind="special"]`);
  assert.equal(await savedBar.count(),1);
  assert.equal(await savedBar.evaluate(b=>Math.round(7*b.offsetWidth/b.closest('.cal-week').offsetWidth)),3);
  await savedBar.click();assert.equal(await p.inputValue('#cal-note'),'三日节点');
  await p.fill('#cal-title','版本排期已调整');await m('保存排期');await reload();
  assert.deepEqual(await read(()=>db.calendarItems.map(t=>[t.id,t.title])),[[saved.id,'版本排期已调整']]);
  assert.equal(await read(()=>db.tasks.length),taskCount);

  // A read-only page fixture keeps calendar layout independent of the seed date and prior mutations.
  const plan=(id,type,first,last)=>({
   id,calendar:true,title:id,type,start:last,end:last,created:first+' 00:00:00',deadline:last+' 00:00:00',
   groups:['g1'],origin:'UE · Group Plan',src:'0hr1iLK',seq:1,checked:false
  });
  const fixture={...data,today:'2026-12-17',state:{...data.state,calendarItems:[],cases:[],recruits:[],crewBatches:[],agenda:[
   {...plan('CAL_second','内部排期','2026-12-10','2026-12-10'),groups:['g2']},
   {...plan('CAL_outside','内部排期','2026-12-10','2026-12-10'),groups:['wa']},
   plan('CAL_task','任务规划','2026-12-15','2026-12-17'),
   plan('CAL_ops','内部排期','2026-12-16','2026-12-18'),
   plan('CAL_brief','内部排期','2026-12-16','2026-12-16'),
   plan('CAL_activity','活动规划','2026-12-19','2026-12-22'),
   plan('CAL_holiday','节假日','2026-12-31','2027-01-03'),
   {...plan('CAL_explicit','活动规划','2026-12-01','2026-12-09'),fromAt:'2026-12-08 00:00:00'},
   plan('CAL_invalid','版本节点','2026-12-13','2026-12-11'),
   ...Array.from({length:5},(_,i)=>plan('CAL_short'+i,'内部排期','2026-12-03','2026-12-03')),
   ...Array.from({length:8},(_,i)=>plan('CAL_dense'+i,'内部排期','2026-12-24','2026-12-24')),
   plan('CAL_long','任务规划','2026-12-03','2026-12-06')
  ],tasks:[{...data.state.tasks.find(t=>!t.archive),id:'NATIVE',title:'三日问卷',type:'问卷调研',
   groups:['g1','g2'],status:'待发布',start:'2026-12-21',end:'2026-12-23',remind:'',payout:''}]}};
  const writes=[];
  await p.route(url=>url.origin===origin&&url.pathname==='/api/group-operations',route=>{
   if(route.request().method()==='GET')return route.fulfill({json:fixture});
   writes.push(route.request().method());return route.abort();
  });
  await p.goto(`${origin}/static/group-operations.html?fixture=calendar#calendar`);await wait();
  const scopeTrigger=p.locator('#scope-trigger'),scopeBox=id=>p.locator(`#scope-menu input[value="${id}"]`);
  async function chooseScope(...ids){
   await scopeTrigger.click();await scopeBox('all').check();
   for(const id of ids)await scopeBox(id).check();
   await click('应用','#scope-menu');
  }
  const scopeBars=()=>p.locator('.cal-bar').evaluateAll(bars=>bars.map(b=>b.dataset.id)
   .filter(id=>['CAL_task','CAL_second','CAL_outside','NATIVE'].includes(id)).sort());
  assert.deepEqual(await scopeBars(),['CAL_outside','CAL_second','CAL_task','NATIVE']);
  await chooseScope('g1','g2');
  assert.equal(new URL(p.url()).searchParams.get('group'),'g1,g2');
  assert.deepEqual(await scopeBars(),['CAL_second','CAL_task','NATIVE'],'Only selected groups, shared task shown once');
  await reload();
  assert.equal((await scopeTrigger.innerText()).trim(),'已选 2 个群组');
  assert.deepEqual(await scopeBars(),['CAL_second','CAL_task','NATIVE']);
  await chooseScope();
  assert.equal(new URL(p.url()).searchParams.has('group'),false);
  assert.deepEqual(writes,[]);
  await p.setViewportSize({width:1280,height:720});
  await click('上一个月','.cal-toolbar');
  assert.equal(await p.locator('.cal-month .cal-week').count(),6);
  assert(await read(()=>{
   const box=selector=>document.querySelector(selector).getBoundingClientRect();
   const controls=['.cal-nav','.cal-toolbar .cal-legend','.cal-toolbar .seg'].map(box);
   return Math.max(...controls.map(b=>b.top))<Math.min(...controls.map(b=>b.bottom))&&
    box('.cal-month .cal-week:last-child').bottom<=innerHeight&&
    document.documentElement.scrollHeight<=innerHeight;
  }),'A six-week month with the full toolbar fits the viewport');
  await p.setViewportSize(desktop);
  await click('下一个月','.cal-toolbar');
  const weeks=selector=>p.locator(selector).evaluateAll(rows=>rows.map(row=>row.dataset.week));
  const bars=await read(()=>Array.from(document.querySelectorAll('.cal-week .cal-bar'),bar=>{
   const row=bar.closest('.cal-week'),week=row.getBoundingClientRect(),rect=bar.getBoundingClientRect();
   return {...bar.dataset,week:row.dataset.week,first:Math.round((rect.left-week.left)*7/week.width),
    days:Math.round(rect.width*7/week.width),top:rect.top,bottom:rect.bottom,color:getComputedStyle(bar).backgroundColor};
  }));
  function checkSpans(id,kind,start,end,expected){
   const spans=bars.filter(bar=>bar.id===id);
   assert.deepEqual(spans.map(bar=>[bar.week,bar.first,bar.days]),expected,id);
   for(const b of spans)assert.deepEqual([b.kind,b.start,b.end],[kind,start,end],id);
   return spans[0];
  }
  const taskBar=checkSpans('CAL_task','task','2026-12-15','2026-12-17',[['2026-12-14',1,3]]);
  const opsBar=checkSpans('CAL_ops','ops','2026-12-16','2026-12-18',[['2026-12-14',2,3]]);
  const activityBar=checkSpans('CAL_activity','activity','2026-12-19','2026-12-22',
   [['2026-12-14',5,2],['2026-12-21',0,2]]);
  checkSpans('NATIVE','task','2026-12-21','2026-12-23',[['2026-12-21',0,3]]);
  const holiday=checkSpans('CAL_holiday','special','2026-12-31','2027-01-03',[['2026-12-28',3,4]]);
  checkSpans('CAL_explicit','activity','2026-12-08','2026-12-09',[['2026-12-07',1,2]]);
  const release=checkSpans('CAL_invalid','special','2026-12-11','2026-12-11',[['2026-12-07',4,1]]);
  assert.equal(release.color,holiday.color);
  assert(taskBar.bottom<=opsBar.top||opsBar.bottom<=taskBar.top,'Overlapping dates need separate rows');
  assert.equal(new Set([taskBar.color,opsBar.color,activityBar.color]).size,3);
  assert(!bars.some(bar=>bar.id==='CAL_long'),'Preserve input order for equal start dates');
  // Viewing the day's schedule must leave the unsaved plan in its own modal.
  const calendarUrl=p.url(),toggle=p.locator('#modal #cal-day-toggle'),preview=p.locator('#modal #cal-day-preview');
  await openDate('.cal-date[data-date="2026-12-16"]','2026-12-16');
  await p.fill('#cal-title','未保存的排期');await p.fill('#cal-note','保留备注');
  assert.equal(await toggle.innerText(),'查看当天 3 项安排');
  assert.equal(await toggle.getAttribute('aria-expanded'),'false');
  await toggle.click();
  assert.equal(await toggle.getAttribute('aria-expanded'),'true');
  assert.equal(await preview.locator('.cal-item:visible').count(),3);
  assert.equal(await preview.locator('button,a,[onclick]').count(),0);
  const dayText=await preview.innerText();
  for(const title of ['CAL_task','CAL_ops','CAL_brief'])assert(dayText.includes(title));
  assert.match(dayText,/12[-/月]15/);assert.match(dayText,/12[-/月]18/);
  assert.equal(await p.locator('#drawer.show').count(),0);
  assert(await p.locator('#modal #cal-form').isVisible());
  await toggle.click();assert(await preview.isHidden());
  await p.fill('#cal-start','2026-12-19');
  assert.equal(await toggle.innerText(),'查看当天 1 项安排');
  await toggle.click();assert.match(await preview.locator('.cal-item').innerText(),/CAL_activity/);
  await p.fill('#cal-start','2026-12-27');
  assert(await toggle.isHidden()&&await preview.isHidden());
  assert.equal(await p.inputValue('#cal-title'),'未保存的排期');assert.equal(await p.inputValue('#cal-note'),'保留备注');
  assert.equal(p.url(),calendarUrl);await close();
  await openDate('.cal-slot[data-day="2026-12-27"]','2026-12-27');await close();
  const more=p.locator('.cal-more[aria-label^="2026-12-03"]');
  const shown=bars.filter(b=>b.start<='2026-12-03'&&b.end>='2026-12-03');
  assert.equal((await more.innerText()).replace(/\s+/g,''),`还有${6-shown.length}项`);
  const hint=await frameBox(more),dayBox=await frameBox(p.locator('.cal-slot[data-day="2026-12-03"]'));
  assert(shown.length&&hint.y>=Math.max(...shown.map(b=>b.bottom))-1,'Overflow hint belongs below the visible entries');
  assert(hint.x>=dayBox.x-1&&hint.x+hint.width<=dayBox.x+dayBox.width+1,'Overflow hint stays in its own day column');
  await more.click();
  assert.equal(await p.locator('#drawer .cal-item').count(),6);await close();
  await legend('special');assert.deepEqual(await barKinds(),['special']);
  assert.equal(await p.locator('.cal-more').count(),0);
  assert.equal(await p.locator('.cal-bar').count(),2);
  await legend('activity');assert.deepEqual(await barKinds(),['activity','special']);
  await legend('special');assert.deepEqual(await barKinds(),['activity']);
  await legend('all');assert.deepEqual(await barKinds(),['activity','ops','special','task']);
  const source=p.locator('#top .page-actions').getByLabel('排期来源');
  await source.selectOption('0hr1iLK');
  assert.equal(await p.locator('.cal-bar[data-id="NATIVE"]').count(),0);
  await click('日');await click('今天');assert.equal(await p.locator('.cal-item').count(),2);
  await legend('ops');assert.equal(await p.locator('.cal-item').count(),1);
  assert.equal(await p.locator('.cal-item').getAttribute('data-kind'),'ops');await legend('all');
  await source.selectOption('');
  await click('周');await click('下一周');
  assert.deepEqual(await weeks('.cal-week'),['2026-12-21']);
  assert.equal(await p.locator('.cal-bar[data-id="CAL_activity"]').count(),1);
  await legend('task');assert.deepEqual(await barKinds(),['task']);await legend('all');
  await click('今天');assert.deepEqual(await weeks('.cal-week'),['2026-12-14']);
  await nav('运营首页');
  async function homeDates(first){
   const expected=Array.from({length:14},(_,i)=>new Date(Date.parse(first)+i*86400000).toISOString().slice(0,10));
   assert.deepEqual(await weeks('.agenda .cal-week'),[expected[0],expected[7]]);
   const dates=await p.locator('.agenda .cal-date[data-date]').evaluateAll(buttons=>buttons.map(button=>{
    const {left,right,top,bottom}=button.getBoundingClientRect();
    return {date:button.dataset.date,left,right,top,visible:left>=0&&right<=innerWidth&&top>=0&&bottom<=innerHeight&&right>left&&bottom>top};
   }));
   assert.deepEqual(dates.map(d=>d.date),expected);
   assert(dates[7].top>dates[0].top&&dates.every((d,i)=>d.visible&&Math.abs(d.top-dates[i<7?0:7].top)<1&&
    (i%7===0||d.left>=dates[i-1].right-1)&&Math.abs(d.left-dates[i%7].left)<1),
    'Two visible Monday-to-Sunday rows should align by weekday');
   return dates;
  }
  const days=await homeDates('2026-12-14');
  const dense=p.locator('.agenda .cal-bar[data-id^="CAL_dense"]:visible');
  assert.equal(await dense.count(),8,'All eight concurrent operations remain in the scrollable week');
  assert.equal(await p.locator('.agenda .cal-expand,.agenda .cal-more').count(),0);
  const activity=p.locator('.agenda .cal-bar[data-id="CAL_activity"]');
  assert.equal(await activity.count(),2);
  const periods=[['2026-12-19','2026-12-20'],['2026-12-21','2026-12-22']];
  for(const [i,period] of periods.entries()){
   const segment=activity.nth(i),span=await frameBox(segment);
   assert.equal(await segment.evaluate(el=>el.closest('.cal-week').dataset.week),days[7*i].date);
   assert.deepEqual(days.slice(7*i,7*i+7).filter(d=>{const x=(d.left+d.right)/2;return x>=span.x&&x<=span.x+span.width}).map(d=>d.date),
    period,'A cross-week activity spans only the matching days of each week');
  }
  await legend('activity');assert.deepEqual(await barKinds(),['activity']);
  await legend('all');assert.equal(await dense.count(),8);
  await click('下一周','.agenda');await homeDates('2026-12-21');
  await click('上一周','.agenda');await homeDates('2026-12-14');
  const agenda=await p.locator('.agenda').boundingBox(),work=await p.locator('.workpane').boundingBox();
  const todos=await p.locator('.todopane').boundingBox();
  assert(agenda.x+agenda.width<=Math.min(work.x,todos.x)&&Math.abs(agenda.y-work.y)<2&&
   Math.abs(agenda.y+agenda.height-todos.y-todos.height)<2,'Calendar should align with the full stack on its right');
  assert(work.y+work.height<=todos.y&&Math.abs(work.x-todos.x)<2&&Math.abs(work.width-todos.width)<2&&
   Math.abs(work.height-todos.height)<2,'Active tasks and todos should occupy equal cards, top to bottom');
  const head=await p.locator('.todopane .blockHead').boundingBox(),todo=await p.locator('.todopane .todo').boundingBox();
  assert(todo.height>0&&todo.height<65&&todo.y>=head.y+head.height&&todo.y-head.y-head.height<24,
   'A single todo should stay compact and directly below its heading');
  await openDate('.agenda .cal-slot[data-day="2026-12-27"]','2026-12-27');await close();
  await wait();assert.deepEqual(writes,[]);assert.deepEqual(errors,[]);

  // Mock saves in memory; keep the imported rows intact across reloads.
  const puts=[],edited={...fixture,state:{...fixture.state,agendaGroups:{}}};
  await p.route(url=>url.origin===origin&&url.pathname==='/api/group-operations',route=>{
   const req=route.request();
   if(req.method()==='GET')return route.fulfill({json:edited});
   if(req.method()!=='PUT')return route.abort();
   const body=req.postDataJSON();puts.push(body);
   Object.assign(edited.state,body.changes);
   const logs=body.messages.map(msg=>({msg,actor:edited.actor,time:edited.today}));
   edited.state.logs=[...logs,...edited.state.logs];
   return route.fulfill({json:{version:++edited.version,logs}});
  });
  await nav('任务日历');await reload();
  const imported=p.locator('.cal-bar[data-id="CAL_ops"]');
  const groupBox=id=>p.locator(`#drawer [name=agenda-group][value="${id}"]`);
  const groupIds=(filter='')=>p.locator('#drawer [name=agenda-group]'+filter).evaluateAll(xs=>xs.map(x=>x.value).sort());
  await chooseScope('g1');await imported.click();
  assert.deepEqual(await groupIds(),['g1','g2','hero','wa']);
  await groupBox('g2').check();await d('取消');await wait();assert.equal(puts.length,0);
  assert.equal(await p.locator('#drawer.show').count(),0);
  await imported.click();assert.deepEqual(await groupIds(':checked'),['g1']);
  assert.equal(await p.inputValue('#agenda-title'),'CAL_ops','Calendar opens the full scheduling form');
  await groupBox('g2').check();await groupBox('g1').uncheck();await d('保存修改');await wait();
  assert.equal(puts.length,1);assert.deepEqual(puts[0].changes,{agendaGroups:{CAL_ops:['g2']}});
  assert.deepEqual(puts[0].upserts,{});assert.deepEqual(puts[0].order,{});assert.equal(puts[0].messages.length,1);
  assert.match(puts[0].messages[0],/CAL_ops/);
  assert.deepEqual(await read(()=>db.agenda),fixture.state.agenda);
  assert.equal(await p.locator('#drawer.show').count(),0);assert.equal((await scopeTrigger.innerText()).trim(),'UE Discord 1.0');
  assert.equal(await imported.count(),0);await reload();assert.equal(await imported.count(),0);
  await chooseScope('g2');await imported.click();
  assert.deepEqual(await groupIds(':checked'),['g2']);
  await d('恢复原表群组');assert.equal(puts.length,1);
  await d('保存修改');await wait();assert.deepEqual(puts[1].changes,{agendaGroups:{}});
  assert.equal(await imported.count(),0);await chooseScope('g1');assert.equal(await imported.count(),1);
  assert.equal(await p.locator('#drawer.show').count(),0);
  await imported.click();assert.doesNotMatch(await p.locator('#drawer').innerText(),/修改截止日/);await close();
  await nav('运营首页');
  const workTask=p.locator('.worklist .task-summary').filter({hasText:'CAL_task'});
  assert.match(await workTask.innerText(),/今天截止/);
  await workTask.click();
  const sourceFields=()=>p.locator('#agenda-edit :is(input,select,textarea):visible').evaluateAll(els=>els.map(el=>el.id||el.name));
  const homeFields=await sourceFields();
  for(const key of ['agenda-title','agenda-kind','agenda-subtype','agenda-owner','agenda-start','agenda-end','agenda-group','agenda-detail'])
   assert(homeFields.includes(key),key);
  assert.doesNotMatch(await p.locator('#drawer').innerText(),/修改群组|修改截止日/);
  await p.fill('#agenda-owner','梁');
  await p.getByRole('option',{name:'梁测试（模拟一组）'}).click();
  await p.fill('#agenda-end','2026-12-16');
  const leave=p.host.waitForEvent('dialog');
  const jump=d('定位到这周');
  const warning=await leave;assert.match(warning.message(),/尚未保存/);
  await warning.dismiss();await jump;
  assert.equal(await p.inputValue('#agenda-owner'),'梁测试');
  assert.equal(await p.inputValue('#agenda-end'),'2026-12-16');
  await d('取消');
  assert.equal(puts.length,2);
  await workTask.click();assert.equal(await p.inputValue('#agenda-owner'),'');
  await p.fill('#agenda-end','2026-12-16');await d('保存修改');await wait();
  assert.deepEqual(puts[2].changes,{agendaDeadlines:{CAL_task:'2026-12-16'}});
  assert.deepEqual(puts[2].upserts,{});assert.deepEqual(puts[2].order,{});
  assert.match(puts[2].messages[0],/2026-12-17.*2026-12-16/);
  await reload();assert.equal(await workTask.count(),0);
  const past=p.locator('.agenda .cal-bar[data-id="CAL_task"]');
  assert.match(await past.getAttribute('title'),/2026-12-15.*2026-12-16/);
  await past.click();assert.deepEqual(await sourceFields(),homeFields);
  await d('恢复原表日期');
  assert.equal(await p.inputValue('#agenda-end'),'2026-12-17');
  await d('保存修改');await wait();assert.deepEqual(puts[3].changes,{agendaDeadlines:{}});
  assert.deepEqual(await read(()=>db.agenda),fixture.state.agenda);
  assert.match(await workTask.innerText(),/今天截止/);
  await close();await chooseScope();

  // A full page at the effective viewport of a wide, 125%-scaled desktop.
  const originalRows=[...fixture.state.agenda,
   {...plan('CAL_unassigned','节假日','2026-12-24','2026-12-25'),groups:[]},
   {...plan('CAL_urgent','紧急需求','2026-12-16','2026-12-18'),detail:'原'.repeat(4001)}];
  edited.state.agenda=structuredClone(originalRows);
  await p.setViewportSize({width:2040,height:995});
  await nav('运营事项');await reload();
  const rows=taskList.locator('tbody tr'),names=rows.locator('.tsk-name');
  await p.waitForFunction(()=>document.querySelectorAll('#tsk-results tbody tr').length>12);
  assert(await taskList.evaluate(el=>{
   const rect=node=>node.getBoundingClientRect(),last=rect(el.querySelector('tbody tr:last-child'));
   const actions=Array.from(el.querySelectorAll('tbody tr td:last-child'));
   return Math.abs(rect(el).bottom-last.bottom)<4&&actions.every(cell=>{
    const control=cell.querySelector('button');
    return control&&control.scrollWidth<=control.clientWidth+1&&rect(control).width>0&&
     rect(control).left>=rect(cell).left-1&&rect(control).right<=rect(cell).right+1;
   });
  }),'Rows fill the available page and each action fits its column');
  const pageOne=await names.allTextContents();
  await click('下一页','.tsk-footer');
  const listed=[...pageOne,...await names.allTextContents()];
  assert.deepEqual(listed.sort(),[...originalRows,...fixture.state.tasks].map(t=>t.title).sort(),
   'Pagination must neither skip nor duplicate records');
  await click('上一页','.tsk-footer');
  assert.deepEqual(await names.allTextContents(),pageOne);

  // Edit an unassigned imported holiday without disturbing the underlying Feishu record.
  const untouched=()=>read(()=>JSON.stringify([db.tasks,db.batches]));
  const previousWork=await untouched(),newTitle='成员信息更新 <测试>',owner='模拟负责人';
  const edit=p.locator('#drawer form#agenda-edit');
  const emptyRow=rows.filter({hasText:'CAL_unassigned'});
  await p.fill('.tsk-find','CAL_unassigned');
  await emptyRow.locator('.item-edit').click();
  assert.equal(await edit.locator('#agenda-kind').inputValue(),'special');
  assert.deepEqual(await groupIds(':checked'),[]);
  await p.fill('#agenda-title','应当取消');await d('取消');await wait();
  assert.equal(puts.length,4);
  assert(await p.locator('#drawer').isHidden());await emptyRow.locator('.tsk-name').click();
  assert.equal(await p.inputValue('#agenda-title'),'CAL_unassigned');
  await p.fill('#agenda-title',newTitle);
  await p.selectOption('#agenda-kind','ops');
  await p.selectOption('#agenda-category',{label:'奖励发放'});
  await p.fill('#agenda-owner',owner);await p.fill('#agenda-detail','第一行\n第二行 <示例>');
  await p.fill('#agenda-start','2026-12-17');await p.fill('#agenda-end','2026-12-16');
  await d('保存修改');await wait();
  assert.equal(puts.length,4);
  assert.match(await edit.locator('[role=alert]').innerText(),/日期|早于/);
  await p.fill('#agenda-end','2026-12-18');await d('保存修改');await reload();
  assert.equal(puts.length,5);
  await p.locator('#tsk-tabs button[data-kind="ops"]').click();
  const categories=p.getByRole('combobox',{name:'运营分类',exact:true});
  await p.fill('.tsk-find',owner);await categories.selectOption({label:'信息更新'});
  assert.equal(await rows.count(),0,'An explicit category takes precedence over keywords in the title');
  await categories.selectOption({label:'奖励发放'});
  assert.equal(await rows.count(),1);
  assert.equal(await names.innerText(),newTitle);
  assert.match(await rows.innerText(),/未指定子群/);assert.match(await rows.innerText(),/今天发奖/);
  await nav('运营首页');
  const adjusted=p.locator('.worklist .task-summary').filter({hasText:newTitle});
  assert.equal(await adjusted.count(),1);assert.match(await adjusted.innerText(),/今天发奖/);
  await nav('任务日历');
  const bar=p.locator('.cal-bar[data-id="CAL_unassigned"]');
  assert.equal(await bar.count(),1);
  assert.equal(await bar.getAttribute('data-kind'),'ops');
  assert.match(await bar.getAttribute('title'),/2026-12-17.*2026-12-18/);
  await bar.click();
  assert.equal(await p.inputValue('#agenda-detail'),'第一行\n第二行 <示例>');
  assert.equal(await p.inputValue('#agenda-owner'),owner);
  await groupBox('g2').check();await d('恢复自动识别');await d('保存修改');await reload();
  assert.equal(await bar.getAttribute('data-kind'),'special','Automatic classification uses the original type again');
  assert.match(await bar.getAttribute('title'),/成员信息更新.*2026-12-17.*2026-12-18/);
  await chooseScope('g1');assert.equal(await bar.count(),0);
  await chooseScope('g2');assert.equal(await bar.count(),1);
  assert.equal(puts.length,6);
  await chooseScope();await nav('运营事项');
  await p.fill('.tsk-find','CAL_urgent');
  const urgentRow=rows.filter({hasText:'CAL_urgent'});
  await urgentRow.locator('.item-edit').click();
  assert.equal(await p.isChecked('#agenda-urgent'),true);
  const ownerField=edit.getByRole('combobox',{name:'负责人',exact:true});
  const suggestions=edit.getByRole('listbox');
  const reopenPlan=async()=>{
   await p.fill('.tsk-find','CAL_urgent');
   await urgentRow.locator('.item-edit').click();
  };
  await ownerField.fill('梁');
  const secondContact=suggestions.getByRole('option',{name:'梁测试（模拟二组）'});
  assert.equal(await secondContact.getAttribute('title'),'模拟二组');
  assert.deepEqual(await suggestions.getByRole('option').allInnerTexts(),['梁测试','梁测试']);
  assert.equal(await suggestions.locator('img,.av,small').count(),0);
  assert.equal(contactQueries.at(-1),'梁');
  assert.equal(await suggestions.getByRole('option').count(),2);
  await ownerField.press('ArrowDown');await ownerField.press('Enter');
  assert.equal(await ownerField.inputValue(),'梁测试');
  assert.equal(await ownerField.getAttribute('data-requester'),'ou_liang2');
  assert.equal(puts.length,6,'Selecting a contact must not submit the form');
  await p.uncheck('#agenda-urgent');await d('保存修改');await reload();
  await reopenPlan();
  assert.equal(await ownerField.inputValue(),'梁测试');
  assert.equal(await ownerField.getAttribute('data-requester'),'ou_liang2');
  await ownerField.fill('＠梁');
  await suggestions.getByRole('option',{name:'梁测试（模拟一组）'}).click();
  await d('保存修改');await reload();await reopenPlan();
  assert.equal(await ownerField.getAttribute('data-requester'),'ou_liang1','A same-name change must be saved');
  await ownerField.fill('未匹配姓名');
  await suggestions.getByText(/没有匹配/).waitFor();
  await ownerField.press('Escape');
  assert(await edit.isVisible());assert(await suggestions.isHidden());
  await d('保存修改');await reload();await reopenPlan();
  assert.equal(await ownerField.inputValue(),'未匹配姓名');
  assert.equal(await ownerField.getAttribute('data-requester'),'');
  await d('取消');
  await p.fill('.tsk-find','CAL_urgent');
  assert.doesNotMatch(await urgentRow.innerText(),/紧急/);
  await urgentRow.locator('.tsk-name').click();
  await edit.locator('.agenda-original summary').click();
  assert.equal(await edit.locator('.agenda-original dd').last().innerText(),'原'.repeat(4001));
  await d('取消');
  // The same live imported task can be maintained from the work list, both calendars and the full list.
  await nav('运营首页');await workTask.click();
  await ownerField.fill('梁');
  await secondContact.click();
  await p.fill('#agenda-detail','从在办事项更新');
  await d('保存修改');await reload();
  const verifyTask=async target=>{
   await target.click();assert.deepEqual(await sourceFields(),homeFields);
   assert.equal(await ownerField.inputValue(),'梁测试');
   assert.equal(await ownerField.getAttribute('data-requester'),'ou_liang2');
   assert.equal(await p.inputValue('#agenda-detail'),'从在办事项更新');
   await d('取消');
  };
  await verifyTask(past);
  await nav('运营事项');await p.fill('.tsk-find','CAL_task');
  await verifyTask(rows.locator('.tsk-name'));await verifyTask(rows.locator('.item-edit'));
  await nav('任务日历');
  await verifyTask(p.locator('.cal-bar[data-id="CAL_task"]').first());
  assert.equal(await read(()=>db.calendarItems.filter(t=>t.id==='EVT_CAL_task').length),1);
  for(const write of puts.slice(4)){
   assert.deepEqual(write.upserts,{});assert.deepEqual(write.order,{});
   assert(!['agenda','tasks','batches','players'].some(key=>Object.hasOwn(write.changes,key)));
  }
  assert.deepEqual(await read(()=>db.agenda),originalRows);
  assert.equal(await untouched(),previousWork);
  assert.deepEqual(errors,[]);
  console.log('PASS: scheduling, import, reminder, exemption, grading, TXT, void, merged payout, persisted history, calendar, home, operations layout and imported schedule edits');
 }catch(error){
  console.error('Errors:',errors,'State:',await p.locator('#ops-error').textContent().catch(()=>''));
  throw error;
 }finally{await browser.close()}
})().catch(error=>{console.error(error);process.exitCode=1});
