// Use scripts/run_group_operations.py --check workspace for the isolated platform fixture.
 const assert=require('node:assert/strict');
 const {chromium}=require('playwright');
 const port=Number(process.argv[2]);
 assert(Number.isInteger(port)&&port>=1024&&port<=65535);
 const origin='http://127.0.0.1:'+port;
 (async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.GROUP_OPS_TEST_BROWSER||undefined,args:['--disable-background-networking']});
  try{
   const ctx=await browser.newContext({locale:'zh-CN',timezoneId:'Asia/Shanghai',viewport:{width:1440,height:948}});
   await ctx.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
   // The legacy platform shell expects the CDN renderer at startup. No report is generated here.
   await ctx.route('**/marked.min.js',r=>r.fulfill({contentType:'text/javascript',body:'window.marked={setOptions(){}};'}));
   // Exercise the contact picker without invoking the local CLI, including during earlier calendar checks.
   await ctx.route('**/api/group-operations/contacts',r=>r.fulfill({json:{contacts:[{id:'ou_mock1',name:'模拟联系人'}]}}));
   const translationRequests=[],translationPath='/api/group-operations/translate';
   const notices={zh:'模拟中文公告',en:'Sample notice',id:'Contoh pengumuman'};
   const copyFor=lang=>notices[lang]+'\n\n【问卷链接】';
   // Intercept every translation, including unexpected calls from the local-only case.
   await ctx.route(origin+translationPath,r=>{
    translationRequests.push({method:r.request().method(),body:r.request().postDataJSON()});
    return translationRequests.length===1
     ?r.fulfill({json:{translations:{en:copyFor('en'),id:copyFor('id')}}})
     :r.fulfill({status:503,json:{detail:'模拟翻译服务暂不可用，请重试'}});
   });
   const platformPage=require('./group_platform_page.cjs'),p=platformPage(await ctx.newPage()),errors=[];
   p.on('pageerror',ex=>{console.error(ex.message);errors.push(ex.message)});
   p.on('response',r=>{if(r.status()>=400)console.error(r.status(),new URL(r.url()).pathname)});
   p.setDefaultTimeout(6500);
   const ready=async page=>page.waitForFunction(()=>typeof opsReady!=='undefined'&&opsReady);
   const save=async()=>{assert(await p.evaluate(()=>opsRequireSaved()),await p.locator('#ops-error').textContent())};
   const click=(name,root='#main')=>p.locator(root).getByRole('button',{name,exact:true}).first().click();
   const action=name=>click(name,'#top .page-actions');
   const open=name=>p.nav(name);
   const check=await ctx.request.get(origin+'/api/group-operations');
   const start=await check.json();assert(start.sandbox&&start.state.players.length===0,'Use a fresh empty sandbox only');
   assert.equal(start.state.usePlatformRoster,true);
   const host=p.host;
   const pages=['运营首页','运营事项','任务日历','玩家管理','成员更替','招募入群','违规处理','质量标注','奖励整理','运营复盘'];
   const menu=host.locator('[data-feature-group="groups"] .nav-item__header');
   await host.goto(origin+'/');await host.locator('#nav-ops-home button').waitFor();
   assert.deepEqual(await menu.locator('span').allTextContents(),pages);
   assert.equal(await host.locator('#nav-roster,#nav-group-operations').count(),0);
   const restart=host.locator('#btn-restart');
   assert(await restart.isVisible());
   await host.evaluate(()=>window.initialSidebar=document.querySelector('.sidebar'));
   for(const mode of ['interview','comment','annotate','reward','survey']){
    await host.locator('#nav-header-'+mode).click();
    await host.locator('#nav-'+mode+'.nav-item--active').waitFor();
    assert.equal(await restart.isVisible(),mode==='survey');
    assert(await host.evaluate(()=>window.initialSidebar===document.querySelector('.sidebar')));
   }
   const url=origin+'/static/group-operations.html';
   // Mock only the initial read so each dashboard snapshot leaves the empty sandbox untouched.
   const loadHome=async(state,platformTranslation=false)=>{
    await p.route(origin+'/api/group-operations',r=>r.fulfill({json:{...start,platformTranslation,canManageModels:false,today:'2026-12-24',state:{...start.state,...state}}}),{times:1});
    await p.goto(url);await ready(p);
   };
   const calendarItems=Array.from({length:6},(_,i)=>({id:'busy'+i,title:'排期 '+i,groups:['g1'],kind:'task',start:'2026-12-23',end:'2026-12-23'}));
   calendarItems.push({id:'bridge',title:'跨周活动',groups:['g1'],kind:'activity',start:'2026-12-26',end:'2026-12-29'});
   await loadHome({calendarItems});
   assert.equal(await p.locator('#side').count(),0);
   const board=p.locator('.home-board'),calendar=board.locator('.cal-mini'),weeks=calendar.locator('.cal-week');
   const heights=async()=>{
    const [cal,work,todo]=await Promise.all([calendar,board.locator('.home-actions .workpane'),board.locator('.home-actions .todopane')].map(el=>el.boundingBox()));
    assert(cal.x+cal.width<=work.x&&cal.x+cal.width<=todo.x&&work.y+work.height<=todo.y,'Calendar on the left, work above todos on the right');
    assert(Math.abs(cal.y-work.y)<1&&Math.abs(cal.y+cal.height-todo.y-todo.height)<1,'Both columns align at the top and bottom');
    assert(Math.abs(work.height-todo.height)<1,'Work and todo cards have equal height');
    return [cal.height,work.height,todo.height,...await weeks.evaluateAll(rows=>rows.map(row=>row.offsetHeight))];
   };
   const sixRows=await heights(),events=weeks.first().locator('.home-week-events');
   assert(await events.evaluate(el=>el.scrollHeight<=el.clientHeight+1),'Six simultaneous entries fit without scrolling');
   assert.deepEqual(await weeks.evaluateAll(rows=>rows.map(row=>{
    const days=[...row.querySelectorAll('.cal-date')];
    return [days.length,days[0].dataset.date,days.at(-1).dataset.date];
   })),[[7,'2026-12-21','2026-12-27'],[7,'2026-12-28','2027-01-03']]);
   assert.equal(await weeks.locator('.cal-bar').count(),8);
   assert.equal(await weeks.first().locator('.cal-bar.continues[data-id="bridge"]').count(),1);
   assert.equal(await weeks.last().locator('.cal-bar.continued[data-id="bridge"]').count(),1);
   await click('活动','.cal-mini .cal-legend');
   assert.equal(await weeks.locator('.cal-bar').count(),2);
   await weeks.last().locator('.cal-date[data-date="2027-01-01"]').click();
   assert.equal(await p.inputValue('#cal-start'),'2027-01-01');
   assert.equal(await p.locator('#cal-form [data-kind="activity"]').getAttribute('aria-pressed'),'true');
   await p.keyboard.press('Escape');
   const tasks=Array.from({length:9},(_,i)=>({
    id:'work'+i,title:'模拟任务 '+i,groups:['g1'],type:'体验测试',start:'2026-12-23',end:'2026-12-24',
    status:['待标注','待结算','待发放'][i]||'进行中',responses:[],audience:[]
   }));
   tasks.push({...tasks[0],id:'pending',status:'待发布',start:'2027-01-04',end:'2027-01-04'});
   await loadHome({tasks,batches:[{id:'pay',status:'待发放',tids:['work2']}],cases:[{gid:'g1',status:'待处理'}],
    recruits:[{gid:'g1',status:'待筛选'}],crewBatches:[{id:'MC1',gid:'g1',items:[{status:'待处理'}]}]});
   assert.deepEqual(await heights(),sixRows,'Overflow must not stretch the board');
   assert.equal(await board.locator('.worklist .home-task').count(),9);
   const todos=board.locator('.todos');
   assert.equal(await todos.locator('.todo').count(),4);
   for(const label of ['任务待发布','招募待筛选','外部群组待跟进','违规待处理'])assert((await todos.innerText()).includes(label));
   assert.doesNotMatch(await todos.innerText(),/标注|结算|发放/);
   assert.equal(await events.locator('.cal-bar').count(),9);
   for(const region of [events,board.locator('.worklist')]){
    assert.equal(await region.evaluate(el=>{
     const bottom=el.getBoundingClientRect().bottom;
     return [...el.querySelectorAll('.cal-bar,.home-task,.todo')].filter(row=>row.getBoundingClientRect().bottom<=bottom+1).length;
    }),6,'Six complete rows fit before scrolling');
    assert(await region.evaluate(el=>{
     el.scrollTop=el.scrollHeight;
     return ['auto','scroll'].includes(getComputedStyle(el).overflowY)&&el.scrollTop>0;
    }),'Overflow scrolls inside each region');
   }
   assert.equal(await weeks.last().locator('.home-week-events').evaluate(el=>el.scrollTop),0);
   await board.locator('.cal-mini .home-more').click();
   assert.equal(await p.locator('#drawer .cal-item').count(),9);
   await p.keyboard.press('Escape');
   const viewWork=()=>board.locator('.workpane button').filter({hasText:'查看全部'}).click();
   const listRows=p.locator('#tsk-results tbody tr');
   const filter=(id,text)=>p.locator('#tsk-'+id+' button').filter({hasText:new RegExp('^\\s*'+text)});
   const time=text=>filter('times',text).click(),kind=text=>filter('tabs',text).click();
   await viewWork();
   assert.equal(new URL(p.url()).hash,'#tasks');
   assert.equal(await p.locator('#top h1').innerText(),'运营事项');
   assert.equal(await filter('times','今日在办').getAttribute('aria-pressed'),'true');
   assert.equal(await listRows.count(),9);
   assert.doesNotMatch(await p.locator('.tsk-index').innerText(),/待标注|待结算|待发放|批次/);
   // The work list follows today's dates and selected groups, even when browsing another week.
   const imported={id:'CAL_multi',title:'跨群调研',type:'任务规划',groups:['g1','wa'],origin:'模拟排期',src:'book',seq:1,
    created:'2026-12-20 00:00:00',start:'2026-12-25',end:'2026-12-25',checked:false};
   const plan={id:'EVT_today',title:'单日任务',kind:'task',groups:['g1'],start:'2026-12-24',end:'2026-12-24'};
   const draft={...tasks[3],id:'draft',title:'新建任务草稿',status:'待发布',urgent:true,start:'2026-12-24',end:'2027-01-01'};
   await loadHome({
    agenda:[imported,{...imported,id:'CAL_other',title:'另一群调研',end:'2026-12-26',start:'2026-12-26',checked:null},
     {...imported,id:'CAL_legacy',title:'旧表已勾选',checked:true},
     {...imported,id:'CAL_ops',title:'双周奖励整理与发放',type:'内部排期',created:'2026-12-24 00:00:00',start:plan.start,end:plan.end}],
    agendaGroups:{CAL_other:['hero']},
    calendarItems:[plan,{...plan,id:'EVT_cancelled',cancelled:true},
     {...plan,id:'EVT_activity',kind:'activity',title:'跨群友谊赛'},
     {...plan,id:'EVT_special',kind:'special',title:'版本上线',end:'2026-12-25'},
     {...plan,id:'EVT_other',kind:'other',title:'跨组周会'},
     {...plan,id:'EVT_update',kind:'ops',title:'成员信息更新',owner:'运营甲'},
     {...plan,id:'EVT_recruit',kind:'ops',title:'新成员招募',start:'2026-12-25',end:'2026-12-26'},
     {...plan,id:'EVT_rotate',kind:'ops',title:'成员更替',start:'2026-12-21',end:'2026-12-21'}],
    tasks:[draft,{...draft,id:'deleted',deleted:true},{...tasks[3],status:'已完成'},
     {...tasks[3],id:'archived',archive:true,title:'登记日期仅供查询',start:plan.start,end:plan.end,status:'已完成'},
     {...tasks[4],end:'2026-12-23',payout:'2026-12-24'},{...tasks[5],start:'',end:''},tasks.at(-1)]
   });
   const work=board.locator('.worklist .task-summary');
   const inScope=['单日任务','跨群友谊赛','跨组周会','成员信息更新','双周奖励整理与发放','版本上线','跨群调研','旧表已勾选','新建任务草稿'];
   assert.deepEqual((await work.locator('b').allTextContents()).sort(),[...inScope,'另一群调研'].sort());
   for(const [name,text] of [['单日任务','今天截止'],['双周奖励整理与发放','今天发奖'],['成员信息更新','今天更新'],
    ['跨群调研','还剩 1 天'],['旧表已勾选','还剩 1 天'],['另一群调研','还剩 2 天'],[draft.title,'还剩 8 天']]){
    assert.equal((await work.filter({hasText:name}).locator('.item-reminder').innerText()).trim(),text);
   }
   assert.match(await board.locator('.workpane .blockHead').innerText(),/10 项/);
   assert.equal(await work.filter({hasText:'今天发奖'}).count(),1,'One schedule for both groups, no per-task payout reminders');
   await work.filter({hasText:'跨群调研'}).click();
   assert.equal(await p.inputValue('#agenda-title'),'跨群调研');
   assert(await p.locator('#agenda-owner').isEditable());
   assert.equal(await p.locator('#agenda-edit [name=agenda-group]:checked').count(),2);
   const completion=/勾选完成|无完成字段|勾选状态|是否完成/;
   assert.doesNotMatch(await p.locator('#drawer').innerText(),completion);
   await click('全部排期','#drawer');
   assert.doesNotMatch(await p.locator('#agendaRows').innerText(),completion);
   await p.locator('#agendaRows button').filter({hasText:'跨群调研'}).click();
   assert.equal(await p.inputValue('#agenda-title'),'跨群调研');
   await p.keyboard.press('Escape');
   await work.filter({hasText:'单日任务'}).click();
   assert.equal(await p.inputValue('#cal-title'),'单日任务');
   await p.keyboard.press('Escape');
   await work.filter({hasText:draft.title}).click();
   assert.equal(await p.inputValue('#cal-title'),draft.title);
   await p.fill('#cal-title','暂不保存');
   host.once('dialog',dialog=>dialog.dismiss());
   await click('详情与发布','#modal');
   assert.equal(await p.inputValue('#cal-title'),'暂不保存');
   await p.fill('#cal-title',draft.title);
   await click('详情与发布','#modal');
   assert.equal(await p.locator('#drawer .tsk-title').innerText(),draft.title);
   await p.keyboard.press('Escape');
   await p.click('#scope-trigger');await p.check('#scope-menu [value=g1]');await p.check('#scope-menu [value=wa]');
   await click('应用','#scope-menu');
   await click('活动','.cal-mini .cal-legend');await click('下一周','.cal-mini .wkNav');
   assert.deepEqual((await work.locator('b').allTextContents()).sort(),[...inScope].sort());
   const workOrder=await work.locator('b').allTextContents();
   const stateBeforeFilter=await p.evaluate(()=>JSON.stringify(db));
   await viewWork();
   assert.equal(new URL(p.url()).searchParams.get('group'),'g1,wa');
   assert.equal(await listRows.count(),workOrder.length);
   for(const [i,title] of workOrder.entries())assert((await listRows.nth(i).locator('.tsk-name').innerText()).includes(title));
   await kind('任务');
   assert.equal(await listRows.count(),4);
   assert.equal(await listRows.filter({hasText:draft.title}).count(),1,'Urgent tasks stay in the task category');
   await time('今天截止');
   assert.equal(await listRows.count(),1);
   await listRows.locator('.tsk-name').click();
   assert.equal(await p.inputValue('#cal-title'),plan.title);
   await p.keyboard.press('Escape');
   await time('今日在办');
   for(const [type,title] of [['活动','跨群友谊赛'],['特殊节点','版本上线'],['其他','跨组周会']]){
    await kind(type);
    assert.equal(await listRows.count(),1);
    assert.equal(await listRows.filter({hasText:title}).count(),1);
   }
   await kind('运营');
   assert.equal(await listRows.count(),2);
   const opsSelect=p.getByRole('combobox',{name:'运营分类',exact:true});
   await opsSelect.selectOption({label:'奖励发放'});
   assert.equal(await listRows.count(),1);
   assert.match(await listRows.innerText(),/今天发奖/);
   await listRows.locator('.tsk-name').click();
   assert.equal(await p.inputValue('#agenda-title'),'双周奖励整理与发放');
   assert(await p.locator('#agenda-category').isVisible());
   await p.keyboard.press('Escape');
   await opsSelect.selectOption({label:'信息更新'});
   await p.fill('.tsk-find','运营甲');
   assert.equal(await listRows.count(),1);
   assert.match(await listRows.innerText(),/成员信息更新/);
   await p.fill('.tsk-find','');
   for(const [when,sub,title] of [['未开始','招募入群','新成员招募'],['已结束','成员更替','成员更替']]){
    await time(when);await opsSelect.selectOption({label:sub});
    assert.equal(await listRows.count(),1);
    assert.match(await listRows.locator('.tsk-name').innerText(),new RegExp(title));
   }
   await open('运营首页');await open('运营事项');
   assert.equal(await filter('times','全部时间').getAttribute('aria-pressed'),'true');
   assert.equal(await filter('tabs','全部').getAttribute('aria-pressed'),'true');
   await p.fill('.tsk-find','登记日期仅供查询');
   await listRows.locator('.tsk-name').click();
   assert.equal(await p.inputValue('#agenda-title'),'登记日期仅供查询');
   await click('历史详情','#drawer');
   assert.match(await p.locator('#drawer').innerText(),/历史排期/);
   await p.keyboard.press('Escape');
   assert.equal(await p.evaluate(()=>JSON.stringify(db)),stateBeforeFilter,'Filtering and opening records must not change stored data');
   // Advancing the server date must not save changes or mark feedback and reward steps complete.
   await loadHome({tasks:[tasks[0],tasks[1],tasks[3],{...draft,end:'2026-12-24'}],agenda:[imported]});
   const oldState=await p.evaluate(()=>JSON.stringify(db));
   assert.equal(await work.count(),5);
   const tomorrow={version:start.version,workspace:start.workspace,today:'2026-12-25'};
   await p.route(origin+'/api/group-operations?version_only=true',r=>r.fulfill({json:tomorrow}),{times:2});
   await work.filter({hasText:'跨群调研'}).click();
   await p.fill('#agenda-end','2026-12-26');
   assert.equal(await p.evaluate(()=>opsCheck()),false);
   assert.equal(await p.evaluate(()=>opsStopped),false);
   assert.equal(await p.inputValue('#agenda-end'),'2026-12-26');
   await click('取消','#drawer');assert(await p.locator('#drawer').isHidden());
   assert(await p.evaluate(()=>opsCheck()));
   assert.deepEqual(await work.locator('b').allTextContents(),['跨群调研']);
   assert.equal((await work.locator('.item-reminder').innerText()).trim(),'今天截止');
   const toFollow=await board.locator('.todos').innerText();
   assert.doesNotMatch(toFollow,/标注|结算|发放|任务待发布/);
   assert.equal(await p.evaluate(()=>JSON.stringify(db)),oldState);
   await viewWork();
   assert.equal(await listRows.count(),1);
   assert.match(await listRows.innerText(),/跨群调研/);
   await time('已结束');
   assert.equal(await listRows.count(),4);
   await listRows.filter({hasText:tasks[3].title}).locator('.tsk-name').click();
   await p.locator('#drawer .tsk-tabs button').filter({hasText:'参与名单'}).click();
   assert.doesNotMatch(await p.locator('#drawer').innerText(),/提醒未提交|登记提醒/);
   assert.match(await p.locator('#drawer').innerText(),/确认反馈并去标注/);
   await p.keyboard.press('Escape');
   const legacyOps={...tasks[3],id:'legacyOps',type:'运营事务',title:'运营旧记录',status:'待发布',
    remind:'2026-12-24',payout:'2026-12-25',parts:[],notices:{}};
   await loadHome({calendarItems:[{...plan,title:'奖励整理',kind:'ops',groups:['wa','g1','g2']}],
    tasks:[legacyOps,{...tasks.at(-1),id:'past',type:'社群活动',start:'2026-12-23',end:''}]});
   assert.equal(await todos.locator('.todo b').innerText(),'1');
   assert.match(await work.filter({hasText:'奖励整理'}).innerText(),/UE 三群/);
   assert.equal(await work.filter({hasText:'今天发奖'}).count(),0);
   await todos.locator('.todo').click();
   assert.equal(await p.inputValue('#cal-title'),'运营旧记录');
   await p.fill('#cal-end','2026-12-23');await click('保存排期','#modal');
   assert.match(await p.locator('#cal-error').innerText(),/提醒需在任务期内/);
   await p.fill('#cal-end','2026-12-26');await click('保存排期','#modal');
   assert.match(await p.locator('#cal-error').innerText(),/发放不能早于截止日期/);
   assert.equal(await p.evaluate(()=>db.tasks[0].end),'2026-12-24');
   await p.keyboard.press('Escape');
   await loadHome({},true);
   assert.equal(await weeks.locator('.cal-bar').count(),0);
   assert.deepEqual(await heights(),sixRows,'Empty weeks and empty lists keep their height');
   // Simulate an Edge session without a built-in Translator. Even capability checks are unnecessary.
   await p.evaluate(()=>{
    window.translatorChecks=0;
    Object.defineProperty(window,'Translator',{configurable:true,get(){window.translatorChecks++;return undefined}});
   });
   await action('新建事项');
   const translationStatus=p.locator('#task-copy-status');
   assert.match(await translationStatus.innerText(),/平台模型.*可能计费.*分群问卷链接.*内部备注/);
   await p.fill('#cal-title','仅本地标题');await p.fill('#cal-note','内部保密');
   await p.check('[name=cal-group][value=g1]');await p.fill('#tsk-link-g1','https://survey.example.test/g1');
   await p.fill('#tsk-text-zh',copyFor('zh'));
   assert.equal(translationRequests.length,0,'Draft edits do not trigger a model request');
   await p.click('#task-translate');await translationStatus.filter({hasText:'已生成'}).waitFor();
   const expectedRequest={method:'POST',body:{workspace:start.workspace,text:copyFor('zh'),targets:['en','id']}};
   assert.deepEqual(translationRequests,[expectedRequest]);
   for(const lang of ['zh','en','id'])assert.equal(await p.inputValue('#tsk-text-'+lang),copyFor(lang));
   await p.fill('#tsk-text-en','Manually revised English');
   p.once('dialog',dialog=>dialog.accept());
   await p.click('#task-translate');await translationStatus.filter({hasText:'模拟翻译服务暂不可用'}).waitFor();
   assert.deepEqual(translationRequests,[expectedRequest,expectedRequest]);
   assert.equal(await p.inputValue('#tsk-text-zh'),copyFor('zh'));
   assert.equal(await p.inputValue('#tsk-text-en'),'Manually revised English');
   assert.equal(await p.inputValue('#tsk-text-id'),copyFor('id'));
   assert(await p.isEnabled('#task-translate'));
   assert.equal(await p.evaluate(()=>window.translatorChecks),0);
   await click('取消','#modal');
   await p.reload();await ready(p);
   assert(await menu.evaluateAll(links=>{
    const leftEdge=document.querySelector('#group-frame').getBoundingClientRect().left;
    const boxes=links.map(el=>el.getBoundingClientRect());
    window.initialSidebar=document.querySelector('.sidebar');
    return boxes.length===10&&boxes.every((b,i)=>b.width>0&&b.left>=0&&b.right<=leftEdge+1&&(!i||b.top>=boxes[i-1].bottom-1));
   }),'Desktop navigation stays vertical on the left');
   for(const name of pages){
    await open(name);
    assert.equal(await host.locator('[data-feature-group="groups"] .nav-item--active span').innerText(),name);
    assert(await host.evaluate(()=>window.initialSidebar===document.querySelector('.sidebar')));
    assert(await restart.isHidden());
    assert.equal(await p.locator('#top h1').innerText(),name);
    assert.equal(await p.locator('#main h1, #main .heading').count(),0);
    assert(await p.locator('#top').evaluate(top=>{
     const title=top.querySelector('h1').getBoundingClientRect();
     const group=top.querySelector('button#scope-trigger[aria-label="选择群组"]');
     const actions=[...top.querySelectorAll('.page-actions button, .page-actions select')].filter(el=>!el.closest('[popover]'));
     return title.width>0&&group&&actions.length>0&&[group,...actions].every(el=>{
      const box=el.getBoundingClientRect();
      return box.width>0&&box.left>=title.right&&box.right<=innerWidth&&Math.abs(box.y+box.height/2-title.y-title.height/2)<3;
     });
    }),name+' keeps the group and page actions on the title row');
   }
   const theme=host.locator('#btn-theme'),before=await p.locator('html').getAttribute('data-theme');
   await theme.click();
   assert.notEqual(await p.locator('html').getAttribute('data-theme'),before);
   await theme.click();
   assert.equal(await p.locator('html').getAttribute('data-theme'),before);
   await open('玩家管理');
   assert.equal(await p.evaluate(()=>opsVersion),0);
   const ingest=async(key,content,count)=>{
    await action('更多操作');await click('迁移方案','#pl-more-menu');
    if(key)await click(key,'#drawer');
    await p.fill('#ops-input',content);
    assert((await p.locator('#ops-preview').innerText()).includes('可追加 '+count),await p.locator('#ops-preview').innerText());
    await click('确认导入','#drawer');await save()
   };
   await ingest('',`玩家编号,玩家昵称,所属群组,在群状态,Discord 账号,WhatsApp 账号,正式服 ID,测试服 ID,入群日期,地区,近两月发言数,名单任务数
PX1,"验收,甲",g1|g2,在群,discord-test1,,12002(3088),,2025-02-02,PH,1|5,2|3
PX2,乙,wa,在群,,whatsapp-test2,12003(3088),,2025-02-02,PH,0,0
PX3,重复,g1,在群,discord-test1
PX4,非法日期,g1,在群,other,,12006(3088),,2025-02-31`,2);
   await ingest('任务和奖励记录',`PX1,2025-03-01,g1,任务,体验评价,是,是,0,A,,2025-02-26
PX1,2025-03-01,g1,任务,错误日期,是,是,0,B,,2025-02-31
PX1,2025-03-01,g1,奖励,体验评价,,,100,A
PX1,2025-03-01,g1,奖励,体验评价,,,100,A
PX99,2025-03-01,g1,任务,体验评价,是,是,0,A`,2);
   await ingest('历史排期','H12,2025-02-01,g1 活动,g1,活动,社群活动,备注',1);
   await require('./group_player_tools_ui.cjs')(p.frameObject);
   const legacy=await ctx.request.get(origin+'/api/group-tasks/groups');
   assert.equal((await legacy.json()).groups.length,4);
   assert.deepEqual(await p.evaluate(()=>[members('all').length,members('g2').length,db.tasks.length,db.logs.length,db.players[0].history.length,db.usePlatformRoster]),[2,1,1,3,2,true]);
   await open('运营复盘');
   assert.equal(await p.evaluate(()=>db.players[0].history.find(h=>h.kind==='task').completedOn),'2025-02-26');
   for(const name of ['复盘概览','任务与钻石','成员表现','奖励榜','玩家画像','运营记录','历史统计'])await click(name);
   await click('运营记录');await click('填写本群记录');
   await p.fill('#rn-input-topic','刷新后保留的周报内容');await p.fill('#rn-input-private','仅后台可见');
   await click('保存记录','#drawer');await save();await p.reload();await ready(p);
   assert((await p.evaluate(()=>JSON.stringify(db.notes))).includes('刷新后保留的周报内容'));
   await action('预览周报');assert(!(await p.locator('#drawer').innerText()).includes('仅后台可见'));await p.keyboard.press('Escape');
   const other=platformPage(await ctx.newPage());await other.goto(url);await ready(other);
   await open('玩家管理');await p.evaluate(()=>setScope('g1'));await action('群组规则');await p.fill('#chatMin','19');await click('保存规则','#modal');await p.locator('#chatMin').waitFor({state:'hidden'});await save();
   await other.evaluate(()=>{db.rules[0].chatMin=25;logAction('冲突写入')});
   await other.locator('#ops-problem[open]').waitFor();
   assert((await other.locator('#ops-error').innerText()).includes('更新'));
   assert.equal((await (await ctx.request.get(origin+'/api/group-operations')).json()).state.rules[0].chatMin,19);
   await other.close();await p.evaluate(()=>setScope('all'));
   const logResponse=await ctx.request.get(origin+'/api/group-operations?logs_only=true');
   const activity=await logResponse.json();
   assert.deepEqual(Object.keys(activity),['logs']);
   assert.match(activity.logs[0].msg,/发言规则.*19/);
   await host.locator('#nav-header-settings').click();
   await host.locator('#stab-group_log-nav').click();
   const newest=host.locator('#stab-content-group_log article').first();
   await newest.waitFor();
   for(const field of ['actor','time','msg'])assert((await newest.innerText()).includes(activity.logs[0][field]));
   await host.keyboard.press('Escape');
   await host.locator('#settings-drawer.drawer--open').waitFor({state:'detached'});
   // Use the actual isolated workspace revisions for these forms.
   const state=async()=>(await (await ctx.request.get(origin+'/api/group-operations')).json()).state;
   const reload=async()=>{await save();await p.reload();await ready(p)};
   const modalButton=name=>click(name,'#modal');
   {
    // Synthetic paste only. Never read or overwrite the system clipboard.
    const draft=p.locator('#modal .case-draft img'),saved=p.locator('#modal .case-saved img');
    const pasteShot=async (field,text='')=>{
     await p.locator(field).evaluate(async (el,text)=>{
      el.focus();
      const canvas=document.createElement('canvas'),ctx=canvas.getContext('2d');
      canvas.width=120;canvas.height=32;
      ctx.fillStyle=el.id==='pl-reason'?'#204672':'#592246';ctx.fillText('Sample chat',6,20);
      const blob=await new Promise(done=>canvas.toBlob(done,'image/png')),clipboardData=new DataTransfer();
      if(text)clipboardData.setData('text/plain',text);
      clipboardData.items.add(new File([blob],'chat.png',{type:'image/png'}));
      el.dispatchEvent(new ClipboardEvent('paste',{clipboardData,bubbles:true,cancelable:true}));
     },text);
     await draft.waitFor();
    };
    await open('违规处理');await action('登记违规');
    await pasteShot('#pl-reason');await modalButton('取消');await save();
    assert.equal((await state()).cases.length,0);
    await action('登记违规');assert.equal(await draft.count(),0);
    await p.fill('#pl-pid','PX1');await p.selectOption('#pl-gid','g1');
    const reason='聊天记录待核对',desc='已核对聊天上下文';
    await p.fill('#pl-reason',reason);await pasteShot('#pl-reason');
    await p.click('#modal .case-remove');assert.equal(await draft.count(),0);
    assert.equal(await p.inputValue('#pl-reason'),reason);
    await pasteShot('#pl-reason');await modalButton('提交登记');await reload();
    await click('处理');await saved.click();await p.locator('dialog.case-viewer[open]').waitFor();
    await p.keyboard.press('Escape');await p.locator('dialog.case-viewer[open]').waitFor({state:'hidden'});
    assert(await p.isVisible('#pl-desc'));assert.equal(await draft.count(),0);
    await pasteShot('#pl-desc',desc);
    assert.equal(await p.inputValue('#pl-desc'),desc);
    await p.selectOption('#pl-res','已处理');
    await modalButton('确认处理');await save();
    await p.locator('#drawer .pl-record').filter({hasText:reason}).click();
    assert.equal(await saved.count(),2,'Both registration and resolution images appear in the player archive');
    await reload();await click('查看详情');
    const {cases,players,logs}=await state(),row=cases[0];
    assert.equal(cases.length,1);assert.equal(row.status,'已处理');
    assert.equal(row.reason,reason);assert.equal(row.desc,desc);
    for(const images of [row.reasonImages,row.descImages]){
     assert.equal(images.length,1);assert.match(images[0],/^data:image\/(?:png|webp);base64,/);
    }
    assert.deepEqual(await saved.evaluateAll(imgs=>imgs.map(img=>img.src)),[...row.reasonImages,...row.descImages]);
    assert.doesNotMatch(JSON.stringify([logs,players]),/data:image\//);
    await p.keyboard.press('Escape');
   }
   const form=p.locator('#modal #cal-form');
   const pickGroups=async(...gids)=>{
    for(const field of await form.locator('[name=cal-group]').all()){
     await field.setChecked(gids.includes(await field.inputValue()));
    }
   };
   await open('运营事项');
   const beforeEdit=await state();
   await listRows.filter({hasText:'g1 活动'}).locator('.item-edit').click();
   await p.fill('#agenda-title','更新后的活动排期');
   await p.fill('#agenda-detail','调整信息，不改历史公告');
   await p.fill('#agenda-owner','模拟');
   await p.locator('#agenda-owner-suggestions [role=option]').click();
   assert.equal(await p.inputValue('#agenda-owner'),'模拟联系人');
   await p.selectOption('#agenda-kind','special');
   const today=await p.evaluate(()=>TODAY);
   await p.fill('#agenda-start',today);await p.fill('#agenda-end',today);
   await p.uncheck('[name=agenda-group][value=g1]');
   await click('保存修改','#drawer');await reload();
   const afterEdit=await state();
   for(const key of ['tasks','players','batches'])assert.deepEqual(afterEdit[key],beforeEdit[key]);
   const historicalEdit=afterEdit.calendarItems.find(t=>t.title==='更新后的活动排期');
   assert.equal(historicalEdit.owner,'模拟联系人');assert.equal(historicalEdit.requesterId,'ou_mock1');
   assert.equal(await listRows.count(),1);
   assert.match(await listRows.innerText(),/更新后的活动排期/);
   assert.match(await listRows.innerText(),/特殊节点/);
   assert.match(await listRows.innerText(),/已结束/);
   await listRows.locator('.tsk-name').click();
   assert.equal(await p.inputValue('#agenda-detail'),'调整信息，不改历史公告');
   await p.keyboard.press('Escape');
   await p.click('#scope-trigger');await p.check('#scope-menu [value=g1]');await click('应用','#scope-menu');
   assert.equal(await listRows.count(),0,'Unassigned imported entries are only visible across all groups');
   await p.click('#scope-trigger');await p.check('#scope-menu [value=all]');await click('应用','#scope-menu');
   await action('新建事项');
   await form.waitFor();
   assert.equal(await form.locator('[name=cal-group]:checked').count(),0);
   assert.deepEqual(await form.locator('.cal-types [data-kind]').evaluateAll(items=>items.map(x=>x.dataset.kind).sort()),
    ['activity','ops','other','special','task'],'Urgency belongs to a task, not a separate calendar category');
   await form.locator('[data-kind=task]').click();
   for(const id of ['cal-title','cal-start','cal-end','cal-note'])await p.fill('#'+id,'');
   await pickGroups();
   await modalButton('保存任务');await reload();
   const blank=(await state()).tasks.find(t=>!t.archive);
   assert.equal(blank.status,'待发布');assert.deepEqual(blank.groups,[]);assert.deepEqual(blank.audience,[]);
   assert.equal(blank.start,'');assert.equal(blank.end,'');assert(blank.parts.length>0);
   const untitled=p.locator('#main .tsk-name').filter({hasText:'未命名任务'});
   await untitled.click();await modalButton('删除任务');await modalButton('返回编辑');await reload();
   assert.deepEqual((await state()).tasks.find(t=>t.id===blank.id),blank,'Cancelling deletion leaves all fields unchanged');
   await untitled.click();await modalButton('详情与发布');await click('删除任务','#drawer');await modalButton('确认删除');await reload();
   assert.equal(await untitled.count(),0);
   assert.deepEqual((await state()).tasks.find(t=>t.id===blank.id),{...blank,deleted:true},'Only the deletion flag changes');
   await action('新建事项');await form.locator('[data-kind=task]').click();
   const title='跨群紧急调研',line='模拟业务线';
   await p.fill('#cal-title',title);await p.check('#cal-urgent');
   await p.fill('#cal-owner','模拟');
   await form.locator('#cal-owner-suggestions button').filter({hasText:'模拟联系人'}).click();
   await modalButton('管理');await p.fill('#line-new',line);
   await modalButton('添加');await modalButton('保存选项');
   await p.selectOption('#cal-line',{label:line});
   assert.equal(await p.inputValue('#cal-title'),title);
   assert.equal(await p.inputValue('#cal-owner'),'模拟联系人');assert(await p.isChecked('#cal-urgent'));
   await p.fill('#cal-start','2026-12-17');await p.fill('#cal-end','2026-12-19');
   await p.fill('#cal-note','内部备注');await pickGroups('g1','g2');
   const links={g1:'https://survey.example.test/g1?lang=en&v=1',g2:'https://survey.example.test/g2'};
   await p.fill('#tsk-link-g1',links.g1);await p.fill('#tsk-link-g2',links.g2);
   assert(!(await p.locator('#tsk-link-wa').isVisible()));
   // Stub the on-device translator. Neither model traffic nor a language pack is needed.
   await p.evaluate(()=>{
    window.opsPlatformTranslation=false;
    Object.defineProperty(window,'Translator',{configurable:true,value:{create:async({targetLanguage})=>({
     translate:async text=>text==='请填写问卷'?({en:'Please fill in the survey',id:'Silakan isi survei'})[targetLanguage]:''
    })}});
   });
   const text={zh:'请填写问卷',en:'Please fill in the survey',id:'Silakan isi survei'};
   const marker='\n\n【问卷链接】',language=code=>p.locator('#task-copy-editor .tl-tabs:visible [data-lang="'+code+'"]').click();
   await p.fill('#tsk-text-zh',text.zh+marker);
   for(const kind of ['activity','ops','special','other']){
    await form.locator('[data-kind='+kind+']').click();
    assert.equal(await form.locator('#cal-urgent,#cal-owner,#cal-line,[data-url]').count(),0);
    assert.equal(await p.inputValue('#cal-title'),title);
    assert.equal(await p.inputValue('#cal-note'),'内部备注');
   }
   await form.locator('[data-kind=task]').click();
   assert.equal(await p.inputValue('#tsk-text-zh'),text.zh+marker);
   assert.equal(await p.inputValue('#tsk-link-g1'),links.g1);
   assert.equal(await p.inputValue('#tsk-link-g2'),links.g2);
   await p.click('#task-translate');
   await p.waitForFunction(()=>document.getElementById('task-copy-status').textContent.includes('已生成'));
   assert.equal(translationRequests.length,2,'The local-only sandbox must not contact the model endpoint');
   for(const code of ['zh','en','id']){
    await language(code);
    assert.equal(await p.inputValue('#tsk-text-'+code),text[code]+marker);
   }
   await modalButton('预览公告');
   const preview=p.locator('#task-preview-text');
   assert.equal(await preview.textContent(),text.id+'\n\n'+links.g1);
   await p.click('.tl-preview [data-target=g2]');await language('en');
   assert.equal(await preview.textContent(),text.en+'\n\n'+links.g2);
   await click('继续编辑','.tl-preview');await modalButton('保存任务');await reload();
   const persisted=await state(),urgent=persisted.tasks.find(t=>t.title===title);
   assert(persisted.businessLines.some(row=>row.name===line&&row.enabled));
   assert(urgent?.urgent);assert.equal(urgent.status,'待发布');assert.equal(urgent.owner,'模拟联系人');
   assert.equal(urgent.requesterId,'ou_mock1');assert.equal(urgent.line,line);assert.equal(urgent.note,'内部备注');
   assert.deepEqual(urgent.groups,['g1','g2']);assert.deepEqual(urgent.surveyLinks,links);
   for(const [code,value] of Object.entries(text))assert.equal(urgent.localizations[code].text,value+marker);
   assert.equal(await p.locator('#main .tsk-name').filter({hasText:title}).count(),1);
   await p.locator('#main .tsk-name').filter({hasText:title}).click();
   await modalButton('详情与发布');
   await click('印尼语','#drawer .tl-cards:visible');
   assert.equal(await p.locator('#drawer .tl-card:visible .tsk-note').textContent(),text.id+'\n\n'+links.g1);
   await click('编辑任务','#drawer');
   await pickGroups('g2');await modalButton('保存任务');await reload();
   const edited=(await state()).tasks.find(t=>t.id===urgent.id);
   assert.deepEqual(edited.surveyLinks,{g2:links.g2});
   await action('新建事项');await p.selectOption('#cal-line',{label:line});
   await modalButton('管理');
   await p.locator('.ops-line:has(input[value="'+line+'"])').getByRole('button',{name:'停用'}).click();
   await modalButton('保存选项');
   assert.equal(await p.inputValue('#cal-line'),'');
   await modalButton('取消');await reload();
   assert.equal((await state()).tasks.find(t=>t.id===urgent.id).line,line);
   await p.locator('#main .tsk-name').filter({hasText:title}).click();
   await modalButton('详情与发布');await click('复制任务','#drawer');
   assert.equal(await p.inputValue('#cal-line'),'');
   assert.equal(await p.locator('#cal-line option').filter({hasText:line}).count(),0);
   await modalButton('取消');
   await p.locator('#main .tsk-name').filter({hasText:title}).click();
   assert.equal(await p.inputValue('#cal-line'),line);
   await modalButton('取消');
   assert.deepEqual(edited.notices,{g2:text.en+'\n\n'+links.g2});
   await open('任务日历');
   await p.click('#scope-trigger');await p.check('#scope-menu [value=g1]');await p.check('#scope-menu [value=wa]');
   await click('应用','#scope-menu');await reload();
   assert.equal(new URL(p.url()).searchParams.get('group'),'g1,wa');
   assert.equal(await p.evaluate(id=>calEntries().some(t=>t.id===id),edited.id),false);
   await action('添加排期');
   assert.deepEqual(await form.locator('[name=cal-group]:checked').evaluateAll(boxes=>boxes.map(el=>el.value)),['g1','wa']);
   await form.locator('[data-kind=ops]').click();await p.fill('#cal-title','模拟运营');
   await p.selectOption('#cal-ops-type',{label:'奖励发放'});
   await p.fill('#cal-assignee','模拟');
   await p.locator('#cal-assignee-suggestions button').click();
   assert.equal(await p.inputValue('#cal-assignee'),'模拟联系人');
   await p.fill('#cal-assignee','模拟运营负责人');
   await modalButton('保存排期');await reload();
   const op=(await state()).calendarItems.find(t=>t.title==='模拟运营');
   assert.equal(op.kind,'ops');assert.deepEqual(op.groups,['g1','wa']);
   assert.equal(op.owner,'模拟运营负责人');assert(!op.requesterId);
   assert(!('urgent' in op||'surveyLinks' in op||'localizations' in op));
   await open('运营事项');await kind('运营');await opsSelect.selectOption({label:'奖励发放'});
   assert.equal(await listRows.count(),1,'An explicit operations category survives reload without title keywords');
   await listRows.locator('.tsk-name').click();
   assert.equal(await p.inputValue('#cal-ops-type'),'奖励发放');
   assert.equal(await p.inputValue('#cal-assignee'),'模拟运营负责人');
   await modalButton('取消');
   await host.goto(origin+'/?from-group=annotate');await host.locator('#nav-annotate.nav-item--active').waitFor();assert(await restart.isHidden());
   assert.deepEqual(errors,[]);
   console.log('PASS: platform entry, two-week dashboard, unified operations list, group/date/type filters, operations category edits, 10 page headers, vertical navigation, theme, CSV checks, history, archive, roster, notes, conflict, case screenshot paste and review, draft deletion, contacts, business lines, urgent tasks, localized survey links and legacy navigation')
  }finally{await browser.close()}
 })().catch(e=>{console.error(e.stack);process.exitCode=1})
