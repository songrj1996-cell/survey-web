/* Offline browser acceptance against real settings routes and a mocked catalog transport. */
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const net = require('node:net');
const {spawn} = require('node:child_process');
const {chromium} = require('playwright');

(async()=>{
  const project=path.resolve(__dirname,'..'),dataDir=process.env.DATA_DIR;
  assert(dataDir&&path.resolve(dataDir).startsWith(project+path.sep),'Explicit isolated DATA_DIR required');
  const socket=net.createServer();await new Promise(r=>socket.listen(0,'127.0.0.1',r));
  const port=socket.address().port;await new Promise(r=>socket.close(r));
  const runDir=path.join(dataDir,'catalog-ui-'+Date.now());fs.mkdirSync(runDir,{recursive:true});
  const env={...process.env,PYTHONPATH:project,DATA_DIR:runDir,LLM_MODEL_SETTINGS_FILE:path.join(runDir,'models.json'),
    LLM_MODEL_CATALOG_SYNC_FILE:path.join(runDir,'sync.json'),PYTHON_DOTENV_DISABLED:'1',PYTHONIOENCODING:'utf-8',PYTHONDONTWRITEBYTECODE:'1'};
  const server=spawn('python',['-c',`import uvicorn; from tests.test_llm_model_catalog_sync import make_catalog_ui_app; uvicorn.run(make_catalog_ui_app(),host='127.0.0.1',port=${port},log_level='error')`],{cwd:runDir,env,windowsHide:true,stdio:['ignore','pipe','pipe']});
  let output='',browser;server.stdout.on('data',b=>output+=b);server.stderr.on('data',b=>output+=b);
  const base=`http://127.0.0.1:${port}`,checks=[];
  try{
    let ready=false;for(let i=0;i<80;i++){if(server.exitCode!==null)throw Error(output);try{if((await fetch(base+'/api/model-settings')).ok){ready=true;break;}}catch{}await new Promise(r=>setTimeout(r,100));}
    assert(ready,'Fixture failed: '+output);
    browser=await chromium.launch({headless:true,...(process.env.MODEL_TEST_BROWSER?{executablePath:process.env.MODEL_TEST_BROWSER}:{})});
    const page=await browser.newPage({viewport:{width:1024,height:1000}}),errors=[],external=[];
    page.setDefaultTimeout(7000);page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',r=>r.request().url().startsWith(base+'/')?r.continue():(external.push(r.request().url()),r.abort()));
    await page.goto(base);await page.getByRole('tab',{name:'模型目录',exact:true}).click();
    await page.getByRole('button',{name:'立即同步',exact:true}).click();
    const dialog=page.getByRole('dialog');await dialog.waitFor();
    assert.match(await dialog.innerText(),/有变化会直接发布新的配置版本/);
    await dialog.getByRole('button',{name:'同步模型目录',exact:true}).click();
    await page.getByText('最新保存 v2',{exact:true}).waitFor();
    await page.getByText('模型目录同步完成，请核对同步报告。',{exact:true}).waitFor();
    const report = page.locator('.ms-sync-report');
    const reportToggle = page.locator('[data-ms="toggle-sync-report"]');
    assert.equal(await page.locator('[data-ms-catalog-id]').count(),100);
    assert.equal(await reportToggle.getAttribute('aria-expanded'),'false');
    assert.equal(await report.isVisible(),false);
    assert.match(await page.locator('.ms-sync-summary').innerText(),/已新增 99/);
    assert.match(await page.locator('.ms-sync-summary').innerText(),/其余 \d+ 类无变化/);
    assert.doesNotMatch(await page.locator('.ms-sync-summary').innerText(),/已保留手动值 0/);
    await reportToggle.click();
    const shown = await report.locator('section:visible').count();
    assert(shown > 0 && shown < 9);
    assert.doesNotMatch(await report.innerText(),/（0）/);
    const showZero = report.getByRole('checkbox',{name:'显示无变化的 0 项分类'});
    await showZero.check();
    assert.equal(await report.locator('section:visible').count(),9);
    await showZero.uncheck();
    assert.equal(await report.locator('section:visible').count(),shown);
    assert.match(await report.innerText(),/100000000 → 1000000/);
    assert.match(await page.locator('.ms-sync-report').innerText(),/64000.*128000/);
    assert.match(await page.locator('.ms-sync-report').innerText(),/已将.*输出长度从 65536 调到 32768/);
    assert.match(await page.locator('[data-ms-catalog-id="unknown"]').innerText(),/接口已确认/);
    checks.push('同步确认、真实路由发布新版本、100 模型、默认折叠与九类报告切换');
    const afterSync = await (await fetch(base+'/api/model-settings')).json();
    const usedIds = new Set(Object.values(afterSync.configuration.tasks).flatMap(route => [route.primary,...route.fallbacks].map(c=>c.model)));
    const expectedFilters = {
      all: afterSync.configuration.models,
      verified: afterSync.configuration.models.filter(m=>m.verified),
      unverified: afterSync.configuration.models.filter(m=>!m.verified),
      issues: afterSync.configuration.models.filter(m=>afterSync.sync.models[m.id]?.deprecated_at || afterSync.sync.models[m.id]?.missing_since),
      used: afterSync.configuration.models.filter(m=>usedIds.has(m.id)),
    };
    for (const [filter,expected] of Object.entries(expectedFilters)) {
      const pill=page.locator(`[data-ms-catalog-filter="${filter}"]`);
      assert.match(await pill.innerText(),new RegExp(`\\(${expected.length}\\)`));
      await pill.click();
      assert.deepEqual(await page.locator('[data-ms-catalog-id]').evaluateAll(cards=>cards.map(card=>card.dataset.msCatalogId)),expected.map(m=>m.id));
    }
    await page.locator('[data-ms-catalog-filter="all"]').click();
    await page.locator('[data-ms-usage="existing"]').click();
    assert.equal(await page.locator('#ms-task-search').inputValue(),'existing');
    assert.equal(await page.locator('[data-ms-task]').count(),afterSync.tasks.length);
    assert.equal(await page.locator('.ms-stage-group-hdr').count(),new Set(afterSync.tasks.map(t=>t.business)).size);
    await page.getByRole('tab',{name:'模型目录',exact:true}).click();
    checks.push('五种目录筛选计数与实际条目一致，模型引用可跳转到跨业务环节');
    const search=page.getByRole('textbox',{name:'搜索模型目录',exact:true});
    await search.fill('GPT');assert.equal(await page.locator('[data-ms-catalog-id]:visible').count(),1);
    assert.match(await page.locator('[data-ms-catalog-filter="all"]').innerText(),/全部 \(100\)/);
    await search.fill('已有');assert.equal(await page.locator('[data-ms-catalog-id]:visible').count(),1);
    await search.fill('');
    await page.locator('[data-ms-model="existing"]').click();
    await page.getByRole('spinbutton',{name:'上下文容量',exact:true}).fill('2000000');
    assert(await page.locator('[data-ms="sync"]').isDisabled());
    await page.getByRole('button',{name:'上下文恢复为接口值',exact:true}).click();
    assert.equal(await page.getByRole('spinbutton',{name:'上下文容量',exact:true}).inputValue(),'1000000');
    const before=(await (await fetch(base+'/api/model-settings')).json()).version;
    await page.getByRole('spinbutton',{name:'手动价格',exact:true}).fill('12.5');
    await page.getByRole('textbox',{name:'价格备注',exact:true}).fill('合成价格');
    await page.getByRole('button',{name:'保存价格',exact:true}).click();
    await page.getByText('显示价格已保存，配置版本未改变。',{exact:true}).waitFor();
    assert.equal((await (await fetch(base+'/api/model-settings')).json()).version,before);
    assert.match(await page.locator('.ms-price').innerText(),/12.5（手动）/);
    await page.getByRole('spinbutton',{name:'手动价格',exact:true}).fill('');
    await page.getByRole('button',{name:'保存价格',exact:true}).click();
    await page.getByText('当前显示：9.949333',{exact:true}).waitFor();
    await page.getByRole('button',{name:'保存到草稿',exact:true}).click();
    checks.push('目录按名称/id 搜索、草稿禁同步、恢复接口容量、价格保存和清除不发布版本');
    await page.getByRole('tab',{name:'业务配置',exact:true}).click();
    await page.getByRole('combobox',{name:'主模型',exact:true}).click();
    const picker=page.getByRole('combobox',{name:'搜索模型',exact:true});
    await picker.fill('GpT');assert.equal(await page.locator('#ms-picker-list').getByRole('option').count(),1);
    assert.match(await page.locator('#ms-picker-list').getByRole('option').innerText(),/支持图片/);
    await picker.press('ArrowDown');await picker.press('Enter');
    assert.match(await page.getByRole('combobox',{name:'主模型',exact:true}).innerText(),/gpt-test/);
    await page.getByRole('combobox',{name:'主模型',exact:true}).click();
    await picker.fill('retired');assert(await page.locator('#ms-picker-list').getByRole('option').isDisabled());
    assert.match(await page.locator('#ms-picker-list').getByRole('option').innerText(),/已下线，不可新选/);
    await picker.fill('unknown');assert.equal(await page.locator('#ms-picker-list').getByRole('option').isDisabled(),false);
    await picker.press('ArrowDown');await picker.press('Enter');
    assert.match(await page.getByRole('combobox',{name:'主模型',exact:true}).innerText(),/unknown/);
    await page.getByRole('combobox',{name:'主模型',exact:true}).click();
    await picker.press('Escape');assert.equal(await page.locator('.ms-picker-panel').count(),0);
    await page.getByRole('combobox',{name:'主模型',exact:true}).click();await picker.fill('已有');
    assert.equal(await page.locator('#ms-picker-list').getByRole('option').count(),1);await picker.press('ArrowUp');await picker.press('Enter');
    checks.push('主模型子串/大小写/名称搜索、图片标记、键盘选择和退出、下线禁选、接口缺容量模型可选');
    await page.getByRole('tab',{name:'模型目录',exact:true}).click();
    await page.getByRole('button',{name:'立即同步',exact:true}).click();await dialog.getByRole('button',{name:'同步模型目录',exact:true}).click();
    await page.getByText('无配置变化',{exact:true}).waitFor();
    assert.equal((await (await fetch(base+'/api/model-settings')).json()).version,before);
    checks.push('重复同步无空版本');
    // Route interception tests untrusted report text at the presentation boundary.
    let selectedOverride='',unverifiedOverride=false,v0Override=false;
    await page.route('**/api/model-settings',async route=>{
      const response=await route.fetch(),data=await response.json();
      for(const [id,status] of [['existing','green'],['unknown','gray'],['retired','red']]) data.sync.models[id].health_status=status;
      data.sync.last_report.invalid_records=[{id:'safe',reason:'<img src=x onerror="window.badMarkup=true">'}];
      data.sync.last_report.adjusted_tasks=[{task_label:'<img src=x onerror="window.badMarkup=true">',candidate:'主模型',model:'safe',old_max_tokens:65536,new_max_tokens:32768}];
      if(selectedOverride)data.configuration.tasks[data.tasks[0].key].primary.model=selectedOverride;
      if(unverifiedOverride){const m=data.configuration.models.find(m=>m.id==='gpt-test');m.verified=false;m.verification_note='';}
      if(v0Override){data.version=0;data.sync.enabled=true;data.sync.auto_blocked_reason='尚未保存模型配置，自动同步已跳过；请管理员先手动同步一次';}
      await route.fulfill({response,json:data});
    });
    await page.reload();await page.getByRole('tab',{name:'模型目录',exact:true}).click();
    assert.equal(await report.isVisible(),false);
    await reportToggle.click();
    assert.match(await report.innerText(),/<img src=x/);
    for(const [id,color,label] of [['existing','green','健康'],['unknown','gray','状态未知'],['retired','red','异常']]){
      const card=page.locator(`[data-ms-catalog-id="${id}"]`);
      assert.equal(await card.locator(`.ms-dot--${color}`).count(),1);
      assert.equal(await card.locator(`.ms-dot--${color}`).locator('..').innerText(),label);
    }
    checks.push('接口绿、灰、红状态显示对应色点和中文状态');
    assert.equal(await page.locator('.ms-sync-report img').count(),0);
    assert.equal(await page.evaluate(()=>!!window.badMarkup),false);
    checks.push('同步报告转义，接口文本不能注入 HTML');
    for(const width of [1024,736,390,320]){
      await page.setViewportSize({width,height:1000});
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`${width}px catalog overflow`);
      await page.getByRole('tab',{name:'业务配置',exact:true}).click();
      await page.getByRole('combobox',{name:'主模型',exact:true}).click();
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`${width}px picker overflow`);
      await picker.press('Escape');await page.getByRole('tab',{name:'模型目录',exact:true}).click();
    }
    const evidence=path.join(project,'.test-artifacts','model-catalog-sync');fs.mkdirSync(evidence,{recursive:true});
    await page.setViewportSize({width:1024,height:1000});await page.screenshot({path:path.join(evidence,'catalog-desktop.png')});
    await page.setViewportSize({width:390,height:1000});await page.screenshot({path:path.join(evidence,'catalog-narrow.png')});
    await page.evaluate(()=>document.documentElement.dataset.theme='dark');
    await page.waitForFunction(()=>getComputedStyle(document.body).color==='rgb(226, 232, 240)');
    await page.screenshot({path:path.join(evidence,'catalog-dark.png')});
    selectedOverride='retired';await page.reload();
    await page.getByRole('combobox',{name:'主模型',exact:true}).waitFor();
    assert.match(await page.locator('[data-ms-picker="-1"]').locator('..').innerText(),/已下线/);
    selectedOverride='catalog-missing';await page.reload();
    assert.match(await page.getByRole('combobox',{name:'主模型',exact:true}).innerText(),/catalog-missing（目录缺失）/);
    checks.push('当前已选的下线模型保持显示；旧值目录缺失时保留提示');
    selectedOverride='';unverifiedOverride=true;await page.reload();
    await page.getByRole('combobox',{name:'主模型',exact:true}).click();await picker.fill('gpt-test');
    assert(await page.locator('#ms-picker-list').getByRole('option').isDisabled());
    assert.match(await page.locator('#ms-picker-list').getByRole('option').innerText(),/未核实，请先填写核实依据/);
    await picker.press('Escape');
    v0Override=true;await page.reload();await page.getByRole('tab',{name:'模型目录',exact:true}).click();
    assert.match(await page.locator('.ms-sync-bar').innerText(),/尚未保存模型配置，自动同步已跳过/);
    assert.match(await page.locator('.ms-sync-bar').innerText(),/等待管理员手动初始化/);
    assert.equal(await page.getByRole('button',{name:'立即同步',exact:true}).isDisabled(),false);
    checks.push('手动未核实模型仍禁选；v0 自动阻止提示不阻止手动同步');
    assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
    console.log(JSON.stringify({passed:true,checks,pageErrors:errors,externalRequests:external},null,2));
  }finally{if(browser)await browser.close();server.kill();await new Promise(r=>server.exitCode!==null?r():server.once('exit',r));}
})().catch(e=>{console.error(e);process.exitCode=1;});
