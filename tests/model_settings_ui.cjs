/* Browser integration against isolated FastAPI settings routes. Uses the supplied browser runtime. */
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const net = require('node:net');
const {spawn} = require('node:child_process');
const {chromium} = require('playwright');

(async () => {
  const project = path.resolve(__dirname, '..');
  const dataDir = process.env.DATA_DIR;
  assert(dataDir && path.resolve(dataDir).startsWith(project + path.sep), 'Browser test requires an explicit isolated DATA_DIR under this worktree');
  const socket = net.createServer();
  await new Promise(resolve => socket.listen(0,'127.0.0.1',resolve));
  const port = socket.address().port;
  await new Promise(resolve => socket.close(resolve));
  const configFile = path.join(dataDir, 'ui-' + Date.now(), 'models.json');
  const server = spawn('python',['-c',`import uvicorn; from tests.test_llm_model_settings_routes import make_model_settings_ui_app; uvicorn.run(make_model_settings_ui_app(),host='127.0.0.1',port=${port},log_level='error')`],{cwd:project,env:{...process.env,LLM_MODEL_SETTINGS_FILE:configFile,LLM_MODEL_CATALOG_SYNC_FILE:path.join(path.dirname(configFile),'sync.json'),PYTHONIOENCODING:'utf-8',PYTHONDONTWRITEBYTECODE:'1'},windowsHide:true,stdio:['ignore','pipe','pipe']});
  let output=''; server.stdout.on('data',b=>{output+=b.toString();});server.stderr.on('data',b=>{output+=b.toString();});
  let browser;
  const base=`http://127.0.0.1:${port}`;
  try {
    let ready=false;
    for(let i=0;i<80;i++){
      if(server.exitCode!==null)throw new Error('Isolated settings fixture exited: '+output);
      try{const response=await fetch(base+'/api/model-settings');if(response.ok){ready=true;break;}}catch{}
      await new Promise(resolve=>setTimeout(resolve,100));
    }
    assert(ready,'Isolated fixture did not start: '+output);
    const browserPath=process.env.MODEL_TEST_BROWSER;
    browser=await chromium.launch({
      headless:true,
      args:['--disable-background-networking','--proxy-server=http://127.0.0.1:1'],
      ...(browserPath?{executablePath:browserPath}:{}),
    });
    const page=await browser.newPage({viewport:{width:1024,height:1000}});
    page.setDefaultTimeout(5000);
    const errors=[],external=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',route=>{if(route.request().url().startsWith(base+'/'))return route.continue();external.push(route.request().url());return route.abort();});
    const checks=[];
    async function chooseModel(label,id){
      await page.getByRole('combobox',{name:label,exact:true}).click();
      await page.getByRole('combobox',{name:'搜索模型',exact:true}).fill(id);
      await page.locator('[data-ms-option]').filter({has:page.locator('small').filter({hasText:id})}).first().click();
    }

    await page.goto(base);
    await page.getByRole('tab',{name:'模型目录',exact:true}).waitFor();
    const groups = [
      ['问卷分析-数据导入与题型识别', ['问卷文本翻译','题型识别']],
      ['问卷分析-快速总结', ['方案规划','初稿写作','报告内容登记','原意与引用核验','人数范围核验','证据中文翻译','报告追问']],
      ['问卷分析-观点洞察', ['方案规划','主题提炼','逐题主题合并','回答分类','跨题观点筛选','报告写作','证据中文翻译','报告追问']],
      ['问卷分析-统计解读', ['方案规划','主题提炼','逐题主题合并','回答分类','报告写作','证据中文翻译','报告追问']],
      ['访谈报告-V1 直接生成', ['证据归并','报告写作','报告审校','问题修复']],
      ['访谈报告-V2 分组映射', ['证据归属','玩家档案','综合分析','报告写作','报告审校']],
      ['质量标注', ['任务公告规则提取','AI 作答识别','逐题质量标注','中文翻译']],
      ['评论分析', ['相关性筛选','主题提取','主题合并','评论分类','简报写作','原文初筛','原文精选']],
    ];
    assert.deepEqual(await page.locator('#ms-business option').allTextContents(), groups.map(([name])=>name));
    for (const [name, stages] of groups) {
      await page.locator('#ms-business').selectOption({label:name});
      assert.deepEqual(await page.locator('[data-ms-task] strong').allTextContents(), stages, name);
    }
    checks.push('8 个业务下拉名称及顺序、44 个环节名称及组内顺序与原型一致');
    assert.match(await page.locator('#model-settings-root').innerText(),/发布后用于新任务/);
    assert.match(await page.locator('#model-settings-root').innerText(),/接口未提供的容量可留空/);
    assert(!fs.existsSync(configFile),'Reading settings must not create configuration');
    await page.getByRole('tab',{name:'模型目录',exact:true}).click();
    await page.getByRole('button',{name:'＋ 新增模型',exact:true}).click();
    await page.getByRole('textbox',{name:'模型标识',exact:true}).fill('ui-model-test');
    await page.getByRole('textbox',{name:'显示名称',exact:true}).fill('界面合成模型');
    await page.getByRole('spinbutton',{name:'上下文容量',exact:true}).fill('1000000');
    await page.getByRole('spinbutton',{name:'模型最大输出',exact:true}).fill('64000');
    await page.getByRole('textbox',{name:'支持的推理选项',exact:true}).fill('default, medium, high');
    await page.getByRole('checkbox').check();
    await page.getByRole('textbox',{name:'核实依据',exact:true}).fill('合成测试能力声明，不代表真实服务');
    await page.getByRole('tab',{name:'业务配置',exact:true}).click();
    await page.getByRole('tab',{name:'模型目录',exact:true}).click();
    assert.equal(await page.getByRole('textbox',{name:'模型标识',exact:true}).inputValue(),'ui-model-test');
    await page.getByRole('button',{name:'保存到草稿',exact:true}).click();
    await page.getByRole('button',{name:'＋ 新增模型',exact:true}).click();
    await page.getByRole('textbox',{name:'模型标识',exact:true}).fill('ui-unknown-capacity');
    await page.getByRole('textbox',{name:'显示名称',exact:true}).fill('容量未知的合成模型');
    await page.getByRole('checkbox').check();
    await page.getByRole('button',{name:'保存到草稿',exact:true}).click();
    assert.match(await page.locator('#ms-model-error').innerText(),/标记已核实前，请填写核实依据/);
    await page.getByRole('textbox',{name:'核实依据',exact:true}).fill('合成来源已确认，容量未知');
    await page.getByRole('button',{name:'保存到草稿',exact:true}).click();
    assert.equal(await page.locator('#ms-model-form').count(),0);
    assert.match(await page.locator('[data-ms-catalog-id="ui-unknown-capacity"]').innerText(),/管理员已核实/);
    checks.push('已核实模型只要求依据：缺依据拦截，容量未知可保存，手动来源标签正确');
    for(const id of ['gpt-5.6-sol','claude-sonnet-5']){
      await page.locator(`[data-ms-model="${id}"]`).click();
      await page.getByRole('spinbutton',{name:'上下文容量',exact:true}).fill('1000000');
      await page.getByRole('spinbutton',{name:'模型最大输出',exact:true}).fill('100000');
      await page.getByRole('textbox',{name:'支持的推理选项',exact:true}).fill('default, medium, high');
      await page.getByRole('checkbox').check();
      await page.getByRole('textbox',{name:'核实依据',exact:true}).fill('仅用于合成界面验证');
      await page.getByRole('button',{name:'保存到草稿',exact:true}).click();
    }
    await page.getByRole('tab',{name:'业务配置',exact:true}).click();
    await page.locator('#ms-business').selectOption({label:'问卷分析-快速总结'});
    await page.getByRole('button',{name:/初稿写作/}).click();
    await chooseModel('主模型','ui-model-test');
    await page.getByRole('combobox',{name:'主模型推理程度',exact:true}).selectOption('high');
    await page.getByRole('button',{name:'＋ 添加备用',exact:true}).click();
    await chooseModel('备用模型 1','claude-sonnet-5');
    await page.getByRole('combobox',{name:'备用模型 1推理程度',exact:true}).selectOption('medium');
    await page.getByRole('button',{name:'＋ 添加备用',exact:true}).click();
    await chooseModel('备用模型 2','gpt-5.6-sol');
    await page.getByRole('combobox',{name:'备用模型 2推理程度',exact:true}).selectOption('high');
    await page.getByRole('button',{name:'上移备用 2',exact:true}).click();
    assert.match(await page.getByRole('combobox',{name:'备用模型 1',exact:true}).innerText(),/gpt-5.6-sol/);
    assert.equal(await page.getByRole('combobox',{name:'备用模型 1推理程度',exact:true}).inputValue(),'high');
    await page.locator('[data-ms-advanced] summary').click();
    await page.getByRole('spinbutton',{name:'真实请求上限',exact:true}).fill('3');
    await page.getByRole('spinbutton',{name:'真实请求上限',exact:true}).press('Tab');
    await chooseModel('备用模型 1','ui-model-test');
    await page.getByRole('button',{name:'预览发布',exact:true}).click();
    await page.getByRole('alert').filter({hasText:'主模型与备用模型不能重复'}).waitFor();
    assert.equal(await page.getByRole('button',{name:'发布配置版本',exact:true}).count(),0);
    await chooseModel('备用模型 1','gpt-5.6-sol');
    await page.getByRole('spinbutton',{name:'主模型最大输出',exact:true}).fill('80000');
    await page.getByRole('spinbutton',{name:'主模型最大输出',exact:true}).press('Tab');
    await page.getByRole('button',{name:'预览发布',exact:true}).click();
    await page.getByRole('alert').filter({hasText:'输出长度超过'}).waitFor();
    await page.getByRole('spinbutton',{name:'主模型最大输出',exact:true}).fill('64000');
    await page.getByRole('spinbutton',{name:'主模型最大输出',exact:true}).press('Tab');
    checks.push('备用排序保留独立参数，重复模型与输出超限不能发布');
    await page.getByRole('button',{name:'预览发布',exact:true}).click();
    await page.getByRole('button',{name:'发布配置版本',exact:true}).waitFor();
    assert.match(await page.locator('.model-settings-review').innerText(),/ui-model-test/);
    const preview=await page.locator('.model-settings-review').innerText();
    assert.match(preview,/发布后，新任务使用新版本/);
    assert.match(preview,/进行中的任务及从检查点恢复的任务沿用各自原有快照/);
    assert.match(preview,/换模型可能影响准确性、信息完整性与引用可靠性/);
    assert.match(preview,/推理程度和备用尝试可能增加等待及费用/);
    assert.match(preview,/保存配置本身不调用模型/);
    assert.doesNotMatch(preview,/尚不改变任何业务模型|业务接入后|后续启用这些配置时/);
    await page.locator('#ms-note').fill('第一版浏览器验收');
    await page.getByRole('button',{name:'发布配置版本',exact:true}).click();
    await page.getByText('最新保存 v1',{exact:true}).waitFor();
    assert(fs.existsSync(configFile));
    const first=JSON.parse(fs.readFileSync(configFile,'utf8'));
    assert.equal(first.current.configuration.tasks['insight.writer'].primary.reasoning,'high');
    assert.equal(first.current.actor_name,'界面验证管理员');
    checks.push('新增目录、跨页草稿、真实设置接口检查与发布 v1');
    await page.getByRole('combobox',{name:'主模型推理程度',exact:true}).selectOption('medium');
    // A second administrator changes the same field and another business stage.
    const latest=await (await fetch(base+'/api/model-settings')).json();
    latest.configuration.tasks['insight.writer'].primary.reasoning='default';
    latest.configuration.tasks['survey.columns'].timeout_seconds=120;
    const remote=await fetch(base+'/api/model-settings/publish',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({expected_revision:latest.revision,configuration:latest.configuration,note:'并发测试'})});
    assert.equal(remote.status,200);
    await page.getByRole('button',{name:'预览发布',exact:true}).click();
    await page.getByRole('button',{name:'加载最新版本并核对',exact:true}).waitFor();
    await page.getByRole('button',{name:'加载最新版本并核对',exact:true}).click();
    await page.getByRole('button',{name:'保留我的修改',exact:true}).waitFor();
    await page.getByRole('button',{name:'保留我的修改',exact:true}).click();
    assert.equal(await page.getByRole('combobox',{name:'主模型推理程度',exact:true}).inputValue(),'medium');
    await page.getByRole('button',{name:'预览发布',exact:true}).click();
    await page.getByRole('button',{name:'发布配置版本',exact:true}).click();
    await page.getByText('最新保存 v3',{exact:true}).waitFor();
    const merged=JSON.parse(fs.readFileSync(configFile,'utf8')).current.configuration;
    assert.equal(merged.tasks['insight.writer'].primary.reasoning,'medium');
    assert.equal(merged.tasks['survey.columns'].timeout_seconds,120);
    checks.push('并发冲突保留草稿、逐项选择、保留其他管理员独立修改');
    await page.getByRole('tab',{name:'版本历史',exact:true}).click();
    await page.locator('[data-ms-restore="1"]').click();
    await page.getByText('已恢复 v1 为草稿，尚未发布。',{exact:true}).waitFor();
    assert.match(await page.locator('#model-settings-root').innerText(),/已恢复 v1 为草稿/);
    await page.getByRole('button',{name:'预览发布',exact:true}).click();
    await page.getByRole('button',{name:'发布配置版本',exact:true}).click();
    await page.getByText('最新保存 v4',{exact:true}).waitFor();
    assert.equal(JSON.parse(fs.readFileSync(configFile,'utf8')).current.restored_from,1);
    checks.push('旧版本恢复为草稿，保存为 v4 而非覆盖历史');
    const readSaved=()=>JSON.parse(fs.readFileSync(configFile,'utf8'));
    const dialogAnswer=async accept=>{
      const dialog=page.getByRole('dialog',{name:'确认当前操作'});
      await dialog.locator(accept?'[data-answer="continue"]':'[data-answer="stay"]').click();
      await dialog.waitFor({state:'detached'});
    };
    const publishUi=async()=>{
      const next=readSaved().current.version+1;
      await page.getByRole('button',{name:'预览发布',exact:true}).click();
      await page.getByRole('button',{name:'发布配置版本',exact:true}).click();
      await page.getByText('最新保存 v'+next,{exact:true}).waitFor();
    };
    const deleteDraft=async id=>{
      await page.locator(`[data-ms-delete-model="${id}"]`).click();
      await dialogAnswer(true);
      await page.locator(`[data-ms-delete-model="${id}"]`).waitFor({state:'detached'});
    };
    const remoteEdit=async edit=>{
      const state=await (await fetch(base+'/api/model-settings')).json();edit(state.configuration);
      const response=await fetch(base+'/api/model-settings/publish',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({expected_revision:state.revision,configuration:state.configuration,note:'删除并发合成验证'})});
      assert.equal(response.status,200,await response.text());
    };
    const reconcileUi=async()=>{
      await page.getByRole('button',{name:'预览发布',exact:true}).click();
      await page.getByRole('button',{name:'加载最新版本并核对',exact:true}).click();
      await page.getByRole('status').filter({hasText:/已保留你的修改，并载入|请逐项选择如何处理/}).waitFor();
    };
    await page.getByRole('tab',{name:'模型目录',exact:true}).click();
    for(const id of ['delete-unused-a','delete-unused-b','delete-unused-c','delete-unused-d']){
      await page.getByRole('button',{name:'＋ 新增模型',exact:true}).click();
      await page.getByRole('textbox',{name:'模型标识',exact:true}).fill(id);
      await page.getByRole('textbox',{name:'显示名称',exact:true}).fill(id);
      await page.getByRole('button',{name:'保存到草稿',exact:true}).click();
    }
    await publishUi();
    const beforeDelete=readSaved().current.version;
    await page.locator('[data-ms-model="delete-unused-a"]').click();
    await page.getByRole('textbox',{name:'显示名称',exact:true}).fill('未保存模型编辑');
    await page.locator('[data-ms-delete-model="delete-unused-b"]').click();
    assert.match(await page.getByRole('status').innerText(),/请先保存到草稿或取消正在编辑/);
    assert.equal(await page.getByRole('textbox',{name:'显示名称',exact:true}).inputValue(),'未保存模型编辑');
    assert.equal(await page.getByRole('dialog').count(),0);
    await page.getByRole('button',{name:'取消',exact:true}).click();
    await page.locator('[data-ms-delete-model="ui-model-test"]').click();
    assert.match(await page.getByRole('alert').innerText(),/初稿写作（主模型）/);
    assert.equal(await page.getByRole('dialog').count(),0);
    await page.locator('[data-ms-delete-model="gpt-5.6-sol"]').click();
    assert.match(await page.getByRole('alert').innerText(),/备用模型/);
    assert.equal(await page.getByRole('dialog').count(),0);
    await page.locator('[data-ms-delete-model="delete-unused-a"]').click();await dialogAnswer(false);
    assert.equal(await page.locator('[data-ms-delete-model="delete-unused-a"]').count(),1);
    await deleteDraft('delete-unused-a');
    assert(readSaved().current.configuration.models.some(m=>m.id==='delete-unused-a'),'draft deletion does not change saved configuration');
    await page.getByRole('button',{name:'预览发布',exact:true}).click();
    assert.match(await page.locator('.model-settings-review').innerText(),/删除模型：delete-unused-a/);
    await page.getByRole('button',{name:'继续编辑',exact:true}).click();
    await page.getByRole('button',{name:'撤销全部修改',exact:true}).click();await dialogAnswer(true);
    await page.locator('[data-ms-delete-model="delete-unused-a"]').waitFor({state:'visible'});
    checks.push('主备模型引用阻止删除并列出环节，取消不删除，草稿/预览/撤销不改已发布版本');
    await deleteDraft('delete-unused-a');
    await remoteEdit(cfg=>{cfg.tasks['survey.columns'].timeout_seconds=121;});
    await reconcileUi();
    await page.getByRole('button',{name:'预览发布',exact:true}).waitFor({state:'visible'});
    assert.equal(await page.locator('.model-settings-conflict').count(),0);
    assert.equal(await page.locator('[data-ms-delete-model="delete-unused-a"]').count(),0,'independent concurrent changes must not resurrect deletion');
    await publishUi();
    assert.equal(readSaved().current.configuration.tasks['survey.columns'].timeout_seconds,121);
    assert(readSaved().history.find(v=>v.version===beforeDelete).configuration.models.some(m=>m.id==='delete-unused-a'));
    await deleteDraft('delete-unused-b');
    await remoteEdit(cfg=>{cfg.models.find(m=>m.id==='delete-unused-b').name='远端修改 B';});
    await reconcileUi();
    await page.locator('.model-settings-conflict').waitFor();
    assert.match(await page.locator('.model-settings-conflict').innerText(),/已删除模型条目/);
    await page.getByRole('button',{name:'采用最新修改',exact:true}).click();
    assert.equal(await page.locator('[data-ms-delete-model="delete-unused-b"]').count(),1);
    await deleteDraft('delete-unused-b');
    await remoteEdit(cfg=>{cfg.models.find(m=>m.id==='delete-unused-b').name='远端再次修改 B';});
    await reconcileUi();
    await page.getByRole('button',{name:'保留我的修改',exact:true}).click();
    await publishUi();
    assert(!readSaved().current.configuration.models.some(m=>m.id==='delete-unused-b'));
    checks.push('本地删除与远端独立修改合并保留删除；远端编辑同模型时可选择保留或撤销删除');
    await page.locator('[data-ms-model="delete-unused-c"]').click();
    await page.getByRole('textbox',{name:'显示名称',exact:true}).fill('本地编辑 C');
    await page.getByRole('button',{name:'保存到草稿',exact:true}).click();
    await remoteEdit(cfg=>{cfg.models=cfg.models.filter(m=>m.id!=='delete-unused-c');});
    await reconcileUi();
    await page.getByRole('button',{name:'采用最新修改',exact:true}).click();
    assert.equal(await page.locator('[data-ms-model="delete-unused-c"]').count(),0);
    await deleteDraft('delete-unused-d');
    await remoteEdit(cfg=>{cfg.models=cfg.models.filter(m=>m.id!=='delete-unused-d');});
    await reconcileUi();
    assert.equal(await page.locator('.model-settings-conflict').count(),0);
    assert.equal(await page.locator('[data-ms-model="delete-unused-d"]').count(),0);
    await page.getByRole('tab',{name:'版本历史',exact:true}).click();
    await page.locator(`[data-ms-restore="${beforeDelete}"]`).click();
    await publishUi();
    for(const id of ['delete-unused-a','delete-unused-b','delete-unused-c','delete-unused-d'])assert(readSaved().current.configuration.models.some(m=>m.id===id));
    checks.push('远端删除冲突与双方同时删除均正确；历史恢复能找回已删除目录且保留历史版本');
    await page.getByRole('tab',{name:'业务配置',exact:true}).click();
    for (const name of ['问卷分析-快速总结','问卷分析-观点洞察']) {
      await page.locator('#ms-business').selectOption({label:name});
      await page.getByRole('button',{name:/方案规划/}).click();
      const advanced = page.locator('[data-ms-advanced]');
      if ((await advanced.getAttribute('open')) === null) await advanced.locator('summary').click();
      await page.getByRole('spinbutton',{name:'单次最长等待',exact:true}).fill('41');
      await page.getByRole('spinbutton',{name:'单次最长等待',exact:true}).press('Tab');
    }
    await remoteEdit(cfg=>{
      cfg.tasks['quick.plan'].timeout_seconds=51;
      cfg.tasks['survey.plan'].timeout_seconds=61;
    });
    await reconcileUi();
    const conflicts = page.locator('.model-settings-conflict strong');
    assert.deepEqual(await conflicts.allTextContents(), [
      '问卷分析-快速总结 / 方案规划：双方均已修改',
      '问卷分析-观点洞察 / 方案规划：双方均已修改',
    ]);
    await page.locator('.model-settings-conflict').first().getByRole('button',{name:'保留我的修改'}).click();
    await page.locator('.model-settings-conflict').first().getByRole('button',{name:'采用最新修改'}).click();
    await publishUi();
    const planTasks = readSaved().current.configuration.tasks;
    assert.equal(planTasks['quick.plan'].timeout_seconds,41);
    assert.equal(planTasks['survey.plan'].timeout_seconds,61);
    checks.push('两个同名方案规划的冲突显示业务与环节全称，各自选择后独立发布');
    for(const width of [1024,736,390,320]){
      await page.setViewportSize({width,height:1000});
      for(const label of ['业务配置','模型目录','版本历史']){
        await page.getByRole('tab',{name:label,exact:true}).click();
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`${width}px ${label} overflow`);
      }
    }
    await page.evaluate(()=>document.documentElement.dataset.theme='dark');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    checks.push('1024/736/390/320px 三页无横向溢出，深色主题');
    if(process.env.MODEL_TEST_CAPTURE==='1'){
      await page.getByRole('tab',{name:'模型目录',exact:true}).click();
      await page.setViewportSize({width:1024,height:1000});
      await page.evaluate(()=>document.documentElement.dataset.theme='light');
      await page.screenshot({path:path.join(dataDir,'ui-desktop.png'),fullPage:true});
      await page.setViewportSize({width:390,height:1000});
      await page.screenshot({path:path.join(dataDir,'ui-narrow.png'),fullPage:true});
      await page.evaluate(()=>document.documentElement.dataset.theme='dark');
      await page.waitForFunction(()=>getComputedStyle(document.body).color==='rgb(226, 232, 240)');
      await page.setViewportSize({width:1024,height:1000});
      await page.screenshot({path:path.join(dataDir,'ui-dark.png'),fullPage:true});
    }
    assert.deepEqual(errors,[]);
    assert.deepEqual(external,[]);
    console.log(JSON.stringify({passed:true,checks,pageErrors:errors,externalRequests:external},null,2));
  } finally {
    if(browser)await browser.close();
    server.kill();
    await new Promise(resolve=>server.exitCode!==null?resolve():server.once('exit',resolve));
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
