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
  const runDir = fs.mkdtempSync(path.join(dataDir, 'ui-'));
  const configFile = path.join(runDir, 'models.json');
  const server = spawn('python',['-c',`import uvicorn; from tests.test_llm_model_settings_routes import make_model_settings_ui_app; uvicorn.run(make_model_settings_ui_app(),host='127.0.0.1',port=${port},log_level='error')`],{cwd:runDir,env:{...process.env,PYTHONPATH:project,DATA_DIR:runDir,LLM_MODEL_SETTINGS_FILE:configFile,LLM_MODEL_CATALOG_SYNC_FILE:path.join(runDir,'sync.json'),PYTHON_DOTENV_DISABLED:'1',PYTHONIOENCODING:'utf-8',PYTHONDONTWRITEBYTECODE:'1'},windowsHide:true,stdio:['ignore','pipe','pipe']});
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
    const modelDialog = page.locator('.ms-modal-dialog');
    const verifiedCheckbox = modelDialog.getByRole('checkbox',{name:/已按实际模型服务资料核实/});
    const visionCheckbox = modelDialog.getByRole('checkbox',{name:'支持图片识别（多模态）'});
    const reviewDialog = page.locator('.ms-review-dialog');
    const businessTab = page.getByRole('tab',{name:'业务配置',exact:true});
    const catalogTab = page.getByRole('tab',{name:'模型目录',exact:true});
    const historyTab = page.getByRole('tab',{name:'版本历史',exact:true});
    const readGeometry = locator => locator.evaluateAll(elements =>
      elements.map(element => {
        const {top,height,bottom} = element.getBoundingClientRect();
        return {top,height,bottom};
      })
    );
    async function assertAligned(locator, count) {
      const controls = await readGeometry(locator);
      assert.equal(controls.length, count);
      assert(controls.every(control => Math.abs(control.top-controls[0].top) <= 1 && control.height === 38), JSON.stringify(controls));
    }
    async function assertDialogFits(dialog) {
      assert(await dialog.evaluate(el => {
        const rect = el.getBoundingClientRect();
        return el.open && rect.left >= 0 && rect.right <= innerWidth && el.scrollWidth <= el.clientWidth;
      }));
    }
    async function chooseModel(label,id){
      await page.getByRole('combobox',{name:label,exact:true}).click();
      await page.getByRole('combobox',{name:'搜索模型',exact:true}).fill(id);
      await page.locator('[data-ms-option]').filter({has:page.locator('small').filter({hasText:id})}).first().click();
    }

    await page.goto(base);
    await page.getByRole('tab',{name:'模型目录',exact:true}).waitFor();
    const groups = [
      ['问卷分析-数据导入与题型识别', ['问卷文本翻译','题型识别']],
      ['问卷分析-快速总结', ['方案规划','初稿写作','报告内容登记','原意与引用核验','人数范围核验','玩家原文翻译','报告追问']],
      ['问卷分析-观点洞察', ['方案规划','主题提炼','逐题主题合并','回答分类','跨题观点筛选','报告写作','玩家原文翻译','报告追问']],
      ['问卷分析-统计解读', ['方案规划','主题提炼','逐题主题合并','回答分类','报告写作','玩家原文翻译','报告追问']],
      ['访谈报告-V1 直接生成', ['证据归并','报告写作','报告审校','问题修复']],
      ['访谈报告-V2 分组映射', ['证据归属','玩家档案','综合分析','报告写作','报告审校']],
      ['群组管理-质量标注', ['任务公告规则提取','AI 作答识别','逐题质量标注','中文翻译']],
      ['群组管理-公告翻译', ['公告翻译']],
      ['评论分析', ['相关性筛选','主题提取','主题合并','评论分类','简报写作','原文初筛','原文精选']],
    ];
    assert.deepEqual(await page.locator('#ms-business option').allTextContents(), groups.map(([name])=>name));
    for (const [name, stages] of groups) {
      await page.locator('#ms-business').selectOption({label:name});
      assert.deepEqual(await page.locator('[data-ms-task] strong').allTextContents(), stages, name);
      const badge = page.locator('[data-ms-task]').getByText('需识图',{exact:true});
      assert.equal(await badge.count(), stages.includes('报告追问') ? 1 : 0);
      if (stages.includes('报告追问')) {
        await badge.click();
        assert.match(await page.locator('.ms-vision-info').innerText(), /主模型与备用模型/);
        const warning = await page.locator('.model-settings-editor .ms-vision-warning').innerText();
        assert.match(warning, /主模型 /);
        assert.match(warning, /备用模型 1 /);
      }
    }
    await page.locator('#ms-task-search').fill('群组管理');
    assert.deepEqual(await page.locator('.ms-stage-group-hdr').allTextContents(),['群组管理-质量标注','群组管理-公告翻译']);
    assert.equal(await page.locator('[data-ms-task]').count(),5);
    for(const [key,label] of [['annotate.translation','群组管理-质量标注'],['group_operations.announcement_translation','群组管理-公告翻译']]){
      await page.locator('[data-ms-task="'+key+'"]').click();
      assert.equal(await page.locator('#ms-business').inputValue(),label);
    }
    await page.locator('#ms-task-search').fill('');
    assert.deepEqual(await page.locator('[data-ms-task] strong').allTextContents(),['公告翻译']);
    checks.push('9 个业务中群组管理-质量标注和群组管理-公告翻译相邻，搜索可定位 5 个环节，评论分析独立');
    assert.match(await page.locator('#model-settings-root').innerText(),/发布后用于新任务/);
    assert.match(await page.locator('#model-settings-root').innerText(),/接口未提供的容量可留空/);
    assert(!fs.existsSync(configFile),'Reading settings must not create configuration');
    await page.getByRole('button', {name: '导出配置', exact: true}).click();
    const defaultExport = page.getByRole('dialog', {name: '导出模型配置'});
    assert(await defaultExport.getByRole('radio', {name: '当前环境默认配置'}).isChecked());
    const announcementKey='group_operations.announcement_translation';
    const defaults=JSON.parse(await defaultExport.getByRole('textbox', {name: 'JSON 预览'}).inputValue());
    assert.equal(defaults.source_version,0);
    assert(defaults.configuration.tasks[announcementKey]?.primary.model);
    await defaultExport.getByRole('button', {name: '关闭'}).click();
    await page.locator('.ms-transfer-dialog').waitFor({state: 'detached'});
    assert(!fs.existsSync(configFile),'Exporting settings must not create configuration');
    await page.getByRole('tab',{name:'模型目录',exact:true}).click();
    await page.getByRole('button',{name:'＋ 新增模型',exact:true}).click();
    assert(await page.locator('[data-ms="open-import"]').isDisabled());
    await page.getByRole('textbox',{name:'模型标识',exact:true}).fill('ui-model-test');
    await page.getByRole('textbox',{name:'显示名称',exact:true}).fill('界面合成模型');
    await page.getByRole('spinbutton',{name:'上下文容量',exact:true}).fill('1000000');
    await page.getByRole('spinbutton',{name:'模型最大输出',exact:true}).fill('64000');
    await page.getByRole('textbox',{name:'支持的推理选项',exact:true}).fill('default, medium, high');
    await visionCheckbox.check();
    await verifiedCheckbox.check();
    await page.getByRole('textbox',{name:'核实依据',exact:true}).fill('合成测试能力声明，不代表真实服务');
    await page.getByRole('button',{name:'保存到草稿',exact:true}).click();
    await modelDialog.waitFor({state:'detached'});
    await businessTab.click();
    await catalogTab.click();
    await page.locator('[data-ms-model="ui-model-test"]').click();
    assert.equal(await modelDialog.getByRole('textbox',{name:'模型标识',exact:true}).inputValue(),'ui-model-test');
    assert.equal(await modelDialog.getByRole('textbox',{name:'显示名称',exact:true}).inputValue(),'界面合成模型');
    assert.equal(await modelDialog.getByRole('spinbutton',{name:'模型最大输出',exact:true}).inputValue(),'64000');
    assert(await visionCheckbox.isChecked());
    await page.keyboard.press('Escape');
    await modelDialog.waitFor({state:'detached'});
    await page.getByRole('button',{name:'＋ 新增模型',exact:true}).click();
    await page.getByRole('textbox',{name:'模型标识',exact:true}).fill('ui-unknown-capacity');
    await page.getByRole('textbox',{name:'显示名称',exact:true}).fill('容量未知的合成模型');
    await verifiedCheckbox.check();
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
      await verifiedCheckbox.check();
      await page.getByRole('textbox',{name:'核实依据',exact:true}).fill('仅用于合成界面验证');
      await page.getByRole('button',{name:'保存到草稿',exact:true}).click();
    }
    await page.getByRole('tab',{name:'业务配置',exact:true}).click();
    await page.locator('#ms-business').selectOption({label:'问卷分析-快速总结'});
    const addFallback = page.getByRole('button',{name:'＋ 添加备用',exact:true});
    const attemptLimit = page.locator('[data-ms-route="max_http_attempts"]');
    const setAttemptLimit = async value => {
      await attemptLimit.fill(value);
      await attemptLimit.press('Tab');
    };
    await page.locator('[data-ms-advanced] summary').click();
    await addFallback.click();
    assert.equal(await attemptLimit.inputValue(), '', '方案规划保持原请求规则');
    await page.locator('[data-ms="discard-task"]').click();
    for (const key of ['insight.registry','insight.meaning','insight.quantity']) {
      await page.locator(`[data-ms-task="${key}"]`).click();
      assert.equal(await attemptLimit.inputValue(),'1');
      for (const expected of ['2','3','4']) {
        await addFallback.click();
        assert.equal(await attemptLimit.inputValue(),expected);
      }
      for (const expected of ['3','2','1']) {
        await page.locator('[data-ms-remove="0"]').click();
        assert.equal(await attemptLimit.inputValue(),expected);
      }
      assert.equal(await page.locator('[data-ms="discard-task"]').count(),0);
    }
    await setAttemptLimit('6');
    await addFallback.click();
    assert.equal(await attemptLimit.inputValue(),'6');
    await page.locator('[data-ms-remove="0"]').click();
    assert.equal(await attemptLimit.inputValue(),'6');
    await setAttemptLimit('');
    await addFallback.click();
    await addFallback.click();
    assert.equal(await attemptLimit.inputValue(),'');
    assert.match(await page.locator('[data-ms-advanced] summary').innerText(),/自动 3 次/);
    await page.getByRole('button',{name:'预览发布',exact:true}).click();
    await reviewDialog.waitFor();
    assert.match(await reviewDialog.locator('.ms-vision-warning').innerText(), /未标记支持图片识别/);
    assert.match(await reviewDialog.locator('.ms-diff-box').innerText(), /图片识别（多模态）/);
    assert(await reviewDialog.getByRole('button',{name:'发布配置版本',exact:true}).isEnabled());
    checks.push('三个追问环节的识图提示、目录勾选回显、预览差异与非阻断提醒');
    const automaticLimit = reviewDialog.locator('.ms-diff-row').filter({hasText:'真实请求上限'});
    assert.equal(await automaticLimit.locator('.ms-diff-new').innerText(),'自动 3 次');
    await page.keyboard.press('Escape');
    await reviewDialog.waitFor({state:'detached'});
    await setAttemptLimit('2');
    assert.match(await page.locator('.model-settings-editor .ms-warning').innerText(),/至少 3 次/);
    await setAttemptLimit('1');
    await page.getByRole('button',{name:'预览发布',exact:true}).click();
    await page.locator('.model-settings-error').filter({hasText:'请求上限只有 1 次'}).waitFor();
    assert.equal(await page.getByRole('button',{name:'发布配置版本',exact:true}).count(),0);
    await page.locator('[data-ms="discard-task"]').click();
    checks.push('快速总结登记及两种核验支持增删三档备用，保留较高上限、留空自动计算、次数不足提示，方案规划不变');
    await page.getByRole('button',{name:/初稿写作/}).click();
    await assertAligned(page.locator('.ms-primary-grid :is([data-ms-picker],select)'),2);
    await page.getByRole('combobox',{name:'主模型',exact:true}).click();
    const [control,panel] = await readGeometry(page.locator('.ms-primary-grid :is([data-ms-picker],.ms-picker-panel)'));
    assert(panel.top-control.bottom >= 2 && panel.top-control.bottom <= 8);
    await page.keyboard.press('Escape');
    await chooseModel('主模型','ui-model-test');
    await page.getByRole('combobox',{name:'主模型推理程度',exact:true}).selectOption('high');
    await addFallback.click();
    assert.equal(await attemptLimit.inputValue(),'2');
    await chooseModel('备用模型 1','claude-sonnet-5');
    await page.getByRole('combobox',{name:'备用模型 1推理程度',exact:true}).selectOption('medium');
    await addFallback.click();
    assert.equal(await attemptLimit.inputValue(),'3');
    await chooseModel('备用模型 2','gpt-5.6-sol');
    await page.getByRole('combobox',{name:'备用模型 2推理程度',exact:true}).selectOption('high');
    await page.getByRole('button',{name:'上移备用 2',exact:true}).click();
    assert.match(await page.getByRole('combobox',{name:'备用模型 1',exact:true}).innerText(),/gpt-5.6-sol/);
    assert.equal(await page.getByRole('combobox',{name:'备用模型 1推理程度',exact:true}).inputValue(),'high');
    await assertAligned(page.locator('.ms-adv-grid input'),3);
    await assertAligned(page.locator('.ms-fallback-grid').first().locator(':is([data-ms-picker],select,input)'),3);
    checks.push('桌面主模型、高级设置和备用模型同列控件等高对齐，模型选择面板贴合按钮');
    await page.getByRole('combobox',{name:'备用模型 1',exact:true}).click();
    for (const [id, usedAs] of [['ui-model-test','主模型'], ['claude-sonnet-5','备用模型 2']]) {
      const option = page.locator(`[data-ms-option="${id}"]`);
      assert(await option.isDisabled());
      assert((await option.innerText()).includes('已用作'+usedAs));
    }
    await page.locator('#ms-picker-search').fill('ui-model-test');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Enter');
    assert.match(await page.getByRole('combobox',{name:'备用模型 1',exact:true}).innerText(),/gpt-5.6-sol/);
    await page.keyboard.press('Escape');
    await page.getByRole('combobox',{name:'主模型',exact:true}).click();
    assert(await page.locator('[data-ms-option="gpt-5.6-sol"]').isDisabled());
    await page.keyboard.press('Escape');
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
    assert(await reviewDialog.evaluate(el => el.matches(':modal')));
    const preview=await page.locator('.model-settings-review').innerText();
    const previewRow = reviewDialog.locator('.ms-diff-row').filter({hasText:'真实请求上限'});
    assert.equal(await previewRow.locator('.ms-diff-old').innerText(),'1 次');
    assert.equal(await previewRow.locator('.ms-diff-new').innerText(),'3 次');
    await page.keyboard.press('Escape');
    await reviewDialog.waitFor({state:'detached'});
    assert(await page.locator('[data-ms="preview"]').evaluate(el=>el===document.activeElement));
    await page.getByRole('button',{name:'预览发布',exact:true}).click();
    await reviewDialog.waitFor();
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
    assert.equal(first.current.configuration.tasks['insight.writer'].max_http_attempts,3);
    assert.deepEqual(first.current.configuration.tasks['insight.writer'].fallbacks.map(c => c.model),['gpt-5.6-sol','claude-sonnet-5']);
    assert.equal(first.current.actor_name,'界面验证管理员');
    assert.equal(await historyTab.getAttribute('aria-selected'),'true');
    assert(await page.locator('#ms-history-1').isVisible());
    checks.push('新增目录、跨页草稿、真实设置接口检查与发布 v1');
    await businessTab.click();
    await page.locator('[data-ms-remove="0"]').click();
    await page.locator('[data-ms-remove="0"]').click();
    assert.equal(await attemptLimit.inputValue(),'1','删除已发布的全部自动配置备用后恢复单次请求');
    await page.locator('[data-ms="discard-task"]').click();
    assert.equal(await attemptLimit.inputValue(),'3');
    const taskSearch = page.locator('#ms-task-search');
    const referenceId = 'gpt-5.6-sol';
    const taskData = await (await fetch(base+'/api/model-settings')).json();
    const matching = taskData.tasks.filter(({key,business,label}) => {
      const route = taskData.configuration.tasks[key];
      return [business,label,route.primary.model,...route.fallbacks.map(item=>item.model)]
        .some(value => String(value ?? '').includes(referenceId));
    });
    await taskSearch.fill(referenceId);
    assert(matching.length > 1);
    assert.equal(await page.locator('.ms-stage-group-hdr').count(),new Set(matching.map(task=>task.business)).size);
    assert.deepEqual(await page.locator('[data-ms-task]').evaluateAll(items=>items.map(el=>el.dataset.msTask)),matching.map(task=>task.key));
    await page.locator('[data-ms-task="insight.writer"]').click();
    await taskSearch.fill('');
    const warningKeys = taskData.tasks.filter(({key}) => {
      const route = taskData.configuration.tasks[key];
      return [route.primary, ...route.fallbacks].some(({model:id}) => {
        const data = taskData.sync.models?.[id];
        return id && (!taskData.configuration.models.find(m=>m.id===id)?.verified || data?.deprecated_at || data?.missing_since);
      });
    }).map(task=>task.key);
    await page.locator('[data-ms-task-filter="warning"]').click();
    assert.deepEqual(await page.locator('[data-ms-task]').evaluateAll(items=>items.map(el=>el.dataset.msTask)),warningKeys);
    await page.locator('[data-ms-task-filter="all"]').click();
    await page.getByRole('combobox',{name:'主模型推理程度',exact:true}).selectOption('medium');
    await page.locator('#ms-business').selectOption({label:'问卷分析-数据导入与题型识别'});
    await page.locator('[data-ms-task="survey.columns"]').click();
    const timeout = page.getByRole('spinbutton',{name:'单次最长等待',exact:true});
    await timeout.fill('113');
    await timeout.press('Tab');
    await page.getByRole('button',{name:'定位已改环节'}).click();
    assert.deepEqual(await page.locator('[data-ms-task]').evaluateAll(items=>items.map(el=>el.dataset.msTask)),['survey.columns','insight.writer']);
    await page.locator('[data-ms-task="survey.columns"]').click();
    await page.getByRole('button',{name:'撤销本环节修改'}).click();
    assert.deepEqual(await page.locator('[data-ms-task]').evaluateAll(items=>items.map(el=>el.dataset.msTask)),['insight.writer']);
    await page.locator('[data-ms-task="insight.writer"]').click();
    assert.equal(await page.getByRole('combobox',{name:'主模型推理程度',exact:true}).inputValue(),'medium');
    await page.locator('[data-ms-task-filter="all"]').click();
    checks.push('跨业务匹配、异常引用筛选、定位改动及撤销单环节均符合配置');
    await page.getByRole('button',{name:'预览发布',exact:true}).click();
    await reviewDialog.waitFor();
    // A second administrator publishes while the preview is already open.
    const latest=await (await fetch(base+'/api/model-settings')).json();
    latest.configuration.tasks['insight.writer'].primary.reasoning='default';
    latest.configuration.tasks['survey.columns'].timeout_seconds=120;
    const remote=await fetch(base+'/api/model-settings/publish',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({expected_revision:latest.revision,configuration:latest.configuration,note:''})});
    assert.equal(remote.status,200);
    await reviewDialog.getByRole('button',{name:'发布配置版本',exact:true}).click();
    await reviewDialog.waitFor({state:'detached'});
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
    checks.push('发布预览内遇到并发冲突时关闭弹窗，草稿可逐项核对并保留其他管理员独立修改');
    await historyTab.click();
    const historyCard = version => page.locator('.model-settings-history').filter({has:page.locator(`[data-ms-history="${version}"]`)});
    assert.match(await historyCard(2).innerText(),/业务环节改 2 项/);
    assert.doesNotMatch(await historyCard(2).innerText(),/未填写修改说明/);
    assert.equal(await historyCard(2).locator('.ms-history-note').count(),0);
    assert(await historyCard(3).locator('.ms-diff-box').isVisible());
    await historyCard(2).locator('[data-ms-history="2"]').click();
    const waitChange = historyCard(2).locator('.ms-diff-row').filter({hasText:'单次最长等待'});
    assert.equal(await waitChange.locator('.ms-diff-old').innerText(),'原规则');
    assert.equal(await waitChange.locator('.ms-diff-new').innerText(),'120 秒');
    await historyCard(2).getByRole('button',{name:/与当前 v3 的差异/}).click();
    const effortChange = historyCard(2).locator('.ms-diff-row').filter({hasText:'主模型推理'});
    assert.equal(await effortChange.locator('.ms-diff-old').innerText(),'中');
    assert.equal(await effortChange.locator('.ms-diff-new').innerText(),'模型默认');
    await historyCard(1).locator('[data-ms-history="1"]').click();
    assert.match(await historyCard(1).innerText(),/最早保留版本.*|与当前 v3 的差异/);
    const oldestWait = historyCard(1).locator('.ms-diff-row').filter({hasText:'单次最长等待'});
    assert.equal(await oldestWait.locator('.ms-diff-old').innerText(),'120 秒');
    assert.equal(await oldestWait.locator('.ms-diff-new').innerText(),'原规则');
    checks.push('无备注自动摘要、上一版及恢复到历史版本的字段旧值和新值');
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
      const selectedTab=await page.locator('.model-settings-tabs [aria-selected="true"]').getAttribute('data-ms-tab');
      const next=readSaved().current.version+1;
      await page.getByRole('button',{name:'预览发布',exact:true}).click();
      await page.getByRole('button',{name:'发布配置版本',exact:true}).click();
      await page.getByText('最新保存 v'+next,{exact:true}).waitFor();
      assert.equal(await historyTab.getAttribute('aria-selected'),'true');
      assert(await page.locator(`#ms-history-${next}`).isVisible());
      if(selectedTab!=='history')await page.locator(`[data-ms-tab="${selectedTab}"]`).click();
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
    assert(await modelDialog.evaluate(el => el.matches(':modal')));
    assert(await page.locator('[data-ms-delete-model="delete-unused-b"]').evaluate(el => {
      el.focus();
      return document.activeElement !== el;
    }));
    assert.equal(await modelDialog.getByRole('textbox',{name:'显示名称',exact:true}).inputValue(),'未保存模型编辑');
    assert.equal(readSaved().current.version,beforeDelete);
    await modelDialog.getByRole('button',{name:'取消',exact:true}).click();
    assert.equal(await page.locator('[data-ms-delete-model="delete-unused-b"]').count(),1);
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
    const openExport = page.getByRole('button', {name: '导出配置', exact: true});
    const openImport = page.getByRole('button', {name: '导入配置', exact: true});
    const exportDialog = page.getByRole('dialog', {name: '导出模型配置'});
    const importDialog = page.getByRole('dialog', {name: '导入模型配置'});
    const previewJson = exportDialog.getByRole('textbox', {name: 'JSON 预览'});
    const importJson = importDialog.getByRole('textbox', {name: '或粘贴 JSON'});
    const uploadJson = importDialog.getByLabel('选择 .json 文件');
    const importSubmit = importDialog.getByRole('button', {name: '校验并载入草稿'});
    const importError = importDialog.getByRole('alert');
    const closeWithEscape = async dialog => {
      await page.keyboard.press('Escape');
      await dialog.waitFor({state: 'detached'});
    };
    const beforeImport = readSaved();
    await openExport.click();
    const exportedText = await previewJson.inputValue();
    const exported = JSON.parse(exportedText);
    assert.deepEqual(Object.keys(exported), ['export_format', 'exported_at', 'source_version', 'configuration']);
    assert.equal(exported.export_format, 'survey_model_settings_v1');
    assert.equal(exported.source_version, beforeImport.current.version);
    assert.deepEqual(exported.configuration, beforeImport.current.configuration);
    assert.doesNotMatch(exportedText, /"(api_key|secret|token|history|actor_name|sync|revision)"\s*:/);
    assert(await exportDialog.getByRole('radio', {name: '当前草稿'}).isDisabled());
    await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], {origin: base});
    await exportDialog.getByRole('button', {name: '复制 JSON'}).click();
    await exportDialog.getByText('已复制 JSON。', {exact: true}).waitFor();
    const clipboardText = await page.evaluate(() => navigator.clipboard.readText());
    assert(clipboardText.replace(/\r\n/g, '\n') === exportedText, 'Clipboard JSON matches the preview');
    const downloadPromise = page.waitForEvent('download');
    await exportDialog.getByRole('button', {name: '下载 .json 文件'}).click();
    const download = await downloadPromise;
    assert.match(download.suggestedFilename(), new RegExp('^model-settings-v' + exported.source_version + '-[0-9]{8}\\.json$'));
    const downloadedPath = await download.path();
    assert.equal(fs.readFileSync(downloadedPath, 'utf8'), exportedText);
    await closeWithEscape(exportDialog);
    assert(await openExport.evaluate(el => el === document.activeElement));
    checks.push('已发布配置 JSON 按格式导出，复制和下载内容一致，Esc 关闭后焦点回到入口');

    await openImport.click();
    await uploadJson.setInputFiles(downloadedPath);
    await page.waitForFunction(text => document.querySelector('#ms-import-json').value === text, exportedText);
    await importSubmit.click();
    await importDialog.waitFor({state: 'detached'});
    await page.getByRole('status').filter({hasText: '导入配置与当前已发布版本完全一致，无需更新'}).waitFor();
    assert.equal(await page.getByRole('region', {name: '发布预览'}).count(), 0);
    assert.deepEqual(readSaved(), beforeImport);

    await openImport.click();
    await importJson.fill('{');
    await importSubmit.click();
    assert.match(await importError.innerText(), /JSON 格式不正确/);
    await uploadJson.setInputFiles({name: 'oversized.json', mimeType: 'application/json', buffer: Buffer.alloc(2 * 1024 * 1024 + 1)});
    assert.match(await importError.innerText(), /文件超过 2 MB/);
    assert.equal(await importJson.inputValue(), '{');
    const bad = structuredClone(exported);
    bad.configuration.tasks['unknown.stage'] = bad.configuration.tasks['survey.plan'];
    await importJson.fill(JSON.stringify(bad));
    await importSubmit.click();
    await importError.filter({hasText: 'unknown.stage'}).waitFor();
    assert.match(await importError.innerText(), /HTTP 422/);
    assert.equal(await importJson.inputValue(), JSON.stringify(bad));
    assert.deepEqual(readSaved(), beforeImport);
    await closeWithEscape(importDialog);

    const changed = structuredClone(exported);
    changed.source_version = 90;
    changed.configuration.tasks['survey.plan'].timeout_seconds = 83;
    changed.configuration.models[0].name += '（从另一环境导入）';
    changed.configuration.tasks['quick.summary'] = changed.configuration.tasks['survey.plan'];
    delete changed.configuration.tasks['survey.columns'];
    const loadImport = async (payload, tasksOnly = false) => {
      await openImport.click();
      if (tasksOnly) await importDialog.getByRole('radio', {name: /仅导入业务环节/}).check();
      await importJson.fill(JSON.stringify(payload));
      await importSubmit.click();
      await importDialog.waitFor({state: 'detached'});
      await page.getByRole('region', {name: '发布预览'}).waitFor();
    };
    await loadImport(changed);
    const importPreview = page.getByRole('region', {name: '发布预览'});
    assert(await page.locator('[data-ms="open-import"]').isDisabled());
    assert.match(await importPreview.innerText(), /已忽略停用环节.*quick.summary/);
    assert.match(await importPreview.innerText(), /已保留当前环境配置/);
    assert.equal(await importPreview.locator('.ms-diff-row').filter({hasText:'单次最长等待'}).locator('.ms-diff-new').innerText(),'83 秒');
    assert.match(await importPreview.locator('.ms-diff-row').filter({hasText:'显示名称'}).locator('.ms-diff-new').innerText(),/（从另一环境导入）/);
    assert.equal(await page.locator('#ms-note').inputValue(), '导入自本地配置 v90');
    assert.deepEqual(readSaved(), beforeImport);
    await importPreview.getByRole('button',{name:'继续编辑',exact:true}).click();
    await reviewDialog.waitFor({state:'detached'});
    await openExport.click();
    assert.deepEqual(JSON.parse(await previewJson.inputValue()).configuration, beforeImport.current.configuration);
    await exportDialog.getByRole('radio', {name: '当前草稿'}).check();
    const draftExport = JSON.parse(await previewJson.inputValue());
    assert.equal(draftExport.from_draft, true);
    assert.equal(draftExport.source_version, beforeImport.current.version);
    assert.equal(draftExport.configuration.tasks['survey.plan'].timeout_seconds, 83);
    assert.equal(draftExport.configuration.models[0].name, changed.configuration.models[0].name);
    await closeWithEscape(exportDialog);
    await page.getByRole('button', {name: '撤销全部修改', exact: true}).click();
    await dialogAnswer(true);
    await page.getByRole('status').filter({hasText: '已撤销全部草稿修改。'}).waitFor();
    assert(await openImport.isEnabled());
    assert.equal(await importPreview.count(), 0);
    assert.deepEqual(readSaved(), beforeImport);

    changed.source_version = 91;
    await loadImport(changed, true);
    assert.equal(await page.locator('#ms-note').inputValue(), '导入自本地配置 v91');
    await page.locator('#ms-note').fill('导入自本地配置 v91，已核对任务范围');
    await page.getByRole('button', {name: '发布配置版本', exact: true}).click();
    await page.getByText('最新保存 v' + (beforeImport.current.version + 1), {exact: true}).waitFor();
    const afterImport = readSaved();
    assert.deepEqual(afterImport.current.configuration.models, beforeImport.current.configuration.models);
    assert.equal(afterImport.current.configuration.tasks['survey.plan'].timeout_seconds, 83);
    assert.equal(afterImport.current.note, '导入自本地配置 v91，已核对任务范围');
    assert.deepEqual(afterImport.history[0], beforeImport.current);
    assert.equal(await importPreview.count(), 0);
    assert(await openImport.isEnabled());
    checks.push('上传同配置、粘贴错误、2 MB 文件限制、导入预览、草稿导出、撤销和仅导入环节发布均已验证');

    await openImport.click();
    await importJson.fill(JSON.stringify(changed));
    await remoteEdit(cfg => {cfg.tasks['survey.plan'].timeout_seconds = 84;});
    const newerVersion = readSaved();
    await importSubmit.click();
    await importError.filter({hasText: 'HTTP 409'}).waitFor();
    assert.equal(await importJson.inputValue(), JSON.stringify(changed));
    await closeWithEscape(importDialog);
    assert.equal(await importPreview.count(), 0);
    assert.deepEqual(readSaved(), newerVersion);
    await page.reload();
    await page.getByText('最新保存 v' + newerVersion.current.version, {exact: true}).waitFor();
    checks.push('并发发布后旧页面导入返回 409，保留输入和已发布新版本');

    // Simulate an older installation using only the private, synthetic settings fixture.
    const legacy=readSaved();
    for(const version of [legacy.current,...legacy.history])delete version.configuration.tasks[announcementKey];
    fs.writeFileSync(configFile,JSON.stringify(legacy));
    await page.reload();
    await page.locator('#ms-business').selectOption({label:'群组管理-公告翻译'});
    const announcement=page.locator('[data-ms-task="'+announcementKey+'"]');
    assert.equal(await announcement.getAttribute('aria-pressed'),'true');
    assert.match(await page.locator('.ms-editor-head').innerText(), /下次翻译生效，已有译文和质量标注保持不变/);
    assert.match(await page.locator('[data-ms-advanced] summary').innerText(), /等待 120 秒 · 请求 2 次/);
    assert.equal(await announcement.locator('.ms-stage-model').innerText(),defaults.configuration.tasks[announcementKey].primary.model);
    assert.deepEqual(readSaved(),legacy,'Opening an old version must not rewrite it');
    const projected=await (await fetch(base+'/api/model-settings')).json();
    assert.equal(projected.tasks.find(s=>s.key===announcementKey).default_group,'LLM_GROUP_OPS_TRANSLATION');
    assert(projected.history.every(v=>v.configuration.tasks[announcementKey]));
    await chooseModel('主模型','ui-model-test');
    await page.getByRole('combobox',{name:'主模型推理程度',exact:true}).selectOption('high');
    await page.locator('[data-ms-advanced] summary').click();
    for(const [name,value] of [['主模型最大输出','8192'],['真实请求上限','2']]){
      const field=page.getByRole('spinbutton',{name,exact:true});
      await field.fill(value);await field.press('Tab');
    }
    for(let i=0;i<projected.configuration.tasks[announcementKey].fallbacks.length;i++){
      await page.getByRole('button',{name:'移除备用 1',exact:true}).click();
    }
    await page.getByRole('button',{name:'＋ 添加备用',exact:true}).click();
    await chooseModel('备用模型 1','claude-sonnet-5');
    await page.getByRole('combobox',{name:'备用模型 1推理程度',exact:true}).selectOption('medium');
    await page.getByRole('button',{name:'预览发布',exact:true}).click();
    const announcementDiff=container=>container.locator('.ms-diff-item').filter({hasText:'群组管理-公告翻译 / 公告翻译'});
    assert.match(await announcementDiff(reviewDialog).innerText(),/ui-model-test/);
    assert.deepEqual(readSaved(),legacy,'Checking the announcement draft must not save it');
    await reviewDialog.getByRole('button',{name:'发布配置版本',exact:true}).click();
    const nextVersion=legacy.current.version+1;
    const publishedDiff=announcementDiff(page.locator('#ms-history-'+nextVersion));
    assert.match(await publishedDiff.innerText(),/claude-sonnet-5（中/);
    const savedTasks=readSaved().current.configuration.tasks;
    assert.equal(savedTasks[announcementKey].primary.model,'ui-model-test');
    assert.equal(savedTasks[announcementKey].primary.reasoning,'high');
    assert.equal(savedTasks[announcementKey].primary.max_tokens,8192);
    assert.equal(savedTasks[announcementKey].max_http_attempts,2);
    assert.deepEqual(savedTasks[announcementKey].fallbacks.map(c=>[c.model,c.reasoning]),[['claude-sonnet-5','medium']]);
    assert.deepEqual(savedTasks,{...projected.configuration.tasks,[announcementKey]:savedTasks[announcementKey]});
    await page.reload();
    await page.locator('#ms-business').selectOption({label:'群组管理-公告翻译'});
    assert.equal(await announcement.locator('.ms-stage-model').innerText(),'ui-model-test');
    assert.equal(await page.getByRole('combobox',{name:'备用模型 1推理程度',exact:true}).inputValue(),'medium');
    checks.push('旧版补齐群组管理公告翻译，单独配置主备和推理、检查、发布、版本比较及重载均不影响质量标注');

    await businessTab.click();
    await page.locator('#ms-business').selectOption({label:'问卷分析-观点洞察'});
    await page.locator('[data-ms-task="survey.plan"]').click();
    const advanced = page.locator('[data-ms-advanced]');
    if ((await advanced.getAttribute('open')) === null) await advanced.locator('summary').click();
    const acceptanceTimeout = page.getByRole('spinbutton',{name:'单次最长等待',exact:true});
    await acceptanceTimeout.fill('85');
    await acceptanceTimeout.press('Tab');

    for(const theme of ['light','dark']){
      await page.evaluate(value=>document.documentElement.dataset.theme=value,theme);
      const surface=await page.locator('.model-settings').evaluate(el=>getComputedStyle(el).getPropertyValue('--ms-surface').trim());
      assert.equal(surface,theme==='light'?'#ffffff':'#171f33');
      for(const width of [1024,736,390,320]){
        await page.setViewportSize({width,height:1000});
        for(const label of ['业务配置','模型目录','版本历史']){
          await page.getByRole('tab',{name:label,exact:true}).click();
          assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`${theme} ${width}px ${label} overflow`);
        }
        await catalogTab.click();
        await page.locator('[data-ms="new-model"]').click();
        await assertDialogFits(modelDialog);
        await closeWithEscape(modelDialog);
        await page.locator('[data-ms="preview"]').click();
        await assertDialogFits(reviewDialog);
        await closeWithEscape(reviewDialog);
      }
    }
    await openExport.click();
    await assertDialogFits(exportDialog);
    await closeWithEscape(exportDialog);
    await page.locator('[data-ms="discard"]').click();
    await dialogAnswer(true);
    await openImport.click();
    await assertDialogFits(importDialog);
    await closeWithEscape(importDialog);
    checks.push('双主题下四种宽度的三个页签、模型编辑及发布预览均无横向溢出，导入导出弹窗兼容窄屏');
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
