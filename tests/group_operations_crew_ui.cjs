// Use only with a fresh synthetic server started by scripts/run_group_operations.py.
// node tests/group_operations_crew_ui.cjs <port>
const assert = require('node:assert/strict');
const {chromium} = require('playwright');

async function main() {
  const port = Number(process.argv[2]);
  assert(Number.isInteger(port) && port >= 1024 && port <= 65535, 'Provide an isolated test server port');
  const origin = 'http://127.0.0.1:' + port;
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.GROUP_OPS_TEST_BROWSER || process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || undefined,
    args: ['--disable-background-networking'],
  });
  try {
    const ctx = await browser.newContext({timezoneId:'Asia/Shanghai',locale:'zh-CN'});
    await ctx.route(/^https?:/, route => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort());
    const page = require('./group_platform_page.cjs')(await ctx.newPage());
    page.setDefaultTimeout(7500);
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    page.on('response', res => {
      if (!res.ok() && res.status() !== 304) errors.push(res.status() + ' ' + new URL(res.url()).pathname);
    });
    const initial = await (await page.request.get(origin+'/api/group-operations', {maxRedirects:0})).json();
    assert(initial.sandbox && initial.version === 1 && initial.state.players.length === 949 &&
      initial.state.players.every(p => p.name.startsWith('测试玩家 ')), 'Requires a fresh, synthetic sandbox');
    const ready = async () => page.waitForFunction(() => window.opsSandbox === true && opsReady);
    const save = async () => {
      await page.waitForFunction(() => opsStopped || (!opsSaving && !opsPending.length && !opsMessages.length));
      const problem = await page.evaluate(() => opsStopped && byId('ops-error').textContent);
      assert.equal(problem, false, 'Autosave failed: ' + problem);
      assert.deepEqual(errors, []);
    };
    const refresh = async () => { await save(); await page.reload(); await ready(); };
    const click = (scope,name) => page.locator(scope).getByRole('button',{name,exact:true}).first().click();
    const nav = name => page.nav(name);
    const button = name => click('#main',name);
    const confirm = name => click('#modal',name);
    const drawer = name => click('#drawer',name);
    const close = () => page.keyboard.press('Escape');
    const members = () => page.evaluate(() => db.players.filter(p => p.active && p.groups.includes('g1')).length);
    const select = async () => {
      await page.locator('.pl-search input').fill('运营测试成员');
      await page.locator('#main tbody input[type=checkbox]').first().check();
    };
    const exportCsv = async (action, n) => {
      await drawer('导出 CSV');
      const event = page.waitForEvent('download');
      await confirm(action + ' ' + n + ' 条');
      const stream = await (await event).createReadStream();
      const parts = [];
      for await (const chunk of stream) parts.push(chunk);
      const text = Buffer.concat(parts).toString('utf8');
      assert(text.startsWith('\ufeff') && text.includes('跟进状态'));
      assert.equal(text.trimEnd().split('\r\n').length,n+1);
      return text;
    };
    await page.goto(origin+'/static/group-operations.html#players');
    await ready();
    const firstBox = page.locator('#pl-results tbody input[type=checkbox]').first();
    const headers=await page.locator('.pl-table th').allTextContents();
    assert.deepEqual(headers.slice(2,4),['正式服 ID','测试服 ID']);
    assert(!headers.includes('测试服'));
    assert(headers.some(h=>h.includes('最近登记'))&&headers.some(h=>h.includes('周期未记录')));
    const firstRow=page.locator('.pl-table tbody tr').first();
    assert.deepEqual(await firstRow.locator('.pl-game-id').allTextContents(),[initial.state.players[0].ori,'—']);
    await firstRow.locator('.pl-person').click();
    const metrics=page.locator('#drawer .pl-roster');
    assert.match(await metrics.innerText(),/登记日期未知/);
    assert.match(await metrics.innerText(),/未记录统计起止日期/);
    assert.match(await metrics.locator('.pl-metrics').innerText(),/资料已更新\s*否/);
    assert.equal(await page.evaluate(()=>player('P0001').rosterRecordedOn),undefined);
    await close();
    const activeIds = initial.state.players.filter(p=>p.active).map(p=>p.id);
    await firstBox.check();
    await page.locator('.pl-bottom button').last().click();
    await firstBox.check();
    await click('#top .page-actions','导出名单');
    assert(await page.locator('#pl-export input[value=selected]').isChecked());
    const [req,download] = await Promise.all([
      page.waitForRequest(r=>r.url().endsWith('/players/export')),
      page.waitForEvent('download'),
      confirm('导出 Excel')
    ]);
    assert.deepEqual(req.postDataJSON().player_ids,[activeIds[0],activeIds[12]]);
    assert.equal(await download.failure(),null);
    await button('清空选择');
    await page.locator('.pl-bottom button').first().click();
    await click('#top .page-actions','添加成员');
    await page.locator('input[name=pl-gids][value=g1]').check();
    await page.fill('#pl-name','运营测试成员');
    await page.fill('#pl-channel','test-dc-actor');
    await page.fill('#pl-ori','6010001(3018)');
    await page.fill('#pl-test','00071234567890123456');
    await page.fill('#pl-lane','发育路');
    await page.fill('#pl-wa','test-wa-actor');
    await page.fill('#pl-joined','2020-01-01');
    await confirm('保存');
    await refresh();
    const pid = await page.evaluate(() => db.players.find(p => p.name === '运营测试成员').id);
    assert.equal(await members(),118);
    const today=await page.evaluate(()=>TODAY);
    await page.fill('.pl-search input','00071234567890123456');
    assert.equal(await page.locator('.pl-table tbody tr').count(),1);
    assert.deepEqual(await firstRow.locator('.pl-game-id').allTextContents(),['6010001(3018)','00071234567890123456']);
    await firstRow.locator('.pl-person').click();
    assert((await page.locator('#drawer .pl-info').first().innerText()).includes('00071234567890123456'));
    assert((await metrics.locator('.pl-metrics').innerText()).includes(today+' 登记'));
    assert.deepEqual(await page.evaluate(id=>player(id).rosterRecordedOn,pid),{lane:today});
    await close();
    await select();
    await button('批量加群');
    await page.selectOption('#pl-target','g2');
    await confirm('确认加群');
    await save();

    // Preview never mutates the roster. A selection restricts writes even after clearing search.
    const bulkProfile = () => page.evaluate(id => {
      const p = player(id);
      return [p.rank, getChat(p,'g1'), getChat(p,'g2'), player('P0001').rank];
    },pid);
    const beforeBulk = await bulkProfile();
    const bulkHeader = '玩家编号\t所属群组\t当前段位\t发言数\n';
    await button('批量更新资料');
    await page.fill('#pl-bulk-input',bulkHeader+pid+'\tg2\t荣耀神话\t0');
    await page.locator('#pl-bulk-preview').getByText('荣耀神话',{exact:false}).first().waitFor();
    assert.deepEqual(await bulkProfile(),beforeBulk);
    await close();
    await select();
    await page.locator('.pl-search input').fill('');
    assert.equal(await page.getByRole('button',{name:'为所选成员建任务'}).count(),0);
    await button('批量更新资料');
    await page.fill('#pl-bulk-input','uid,zone_id,新排位\n6010001,3018,神话');
    await page.locator('#pl-bulk-cols select').nth(2).selectOption('rank');
    assert(await page.locator('#pl-bulk-save').isEnabled());
    await page.setInputFiles('#pl-bulk-file',{
      name:'broken.csv', mimeType:'text/csv', buffer:Buffer.from([255,254,253])
    });
    await page.locator('#pl-bulk-preview').getByText(/无法读取/).waitFor();
    assert(await page.locator('#pl-bulk-save').isDisabled(),'Do not save a previous file after a read error');
    await page.fill('#pl-bulk-input',bulkHeader+pid+'\tg1\t神话\t2\n'+pid+'\tg2\t传奇\t1');
    assert(await page.locator('#pl-bulk-save').isDisabled(),'Conflicting shared ranks must be resolved');
    await page.fill('#pl-bulk-input',bulkHeader+pid+'\tg2\t20');
    assert(await page.locator('#pl-bulk-save').isDisabled(),'Do not shift missing columns');
    for (const bad of ['\t\t11','g2\t神话\t-1','g2\t\t1\n'+pid+'\tg2\t\t2']) {
      await page.fill('#pl-bulk-input',bulkHeader+pid+'\tg2\t\t0');
      await page.locator('#pl-bulk-save:enabled').waitFor();
      await page.fill('#pl-bulk-input',bulkHeader+pid+'\t'+bad);
      await page.locator('#pl-bulk-save:disabled').waitFor();
    }
    await page.setInputFiles('#pl-bulk-file',{
      name:'members.csv', mimeType:'text/csv',
      buffer:Buffer.from('\ufeff玩家编号,所属群组,当前段位,发言数\r\n'+pid+',g2,荣耀神话,20\r\nP0001,g1,未勾选,50')
    });
    await page.locator('#pl-bulk-save').click();
    await page.locator('#drawer').waitFor({state:'hidden'});
    await refresh();
    assert.deepEqual(await bulkProfile(),['荣耀神话',beforeBulk[1],20,beforeBulk[3]]);
    assert.deepEqual(await page.evaluate(id=>player(id).rosterRecordedOn,pid),{lane:today,rank:today,'chat:g2':today});

    await page.locator('#scope-trigger').click();
    await page.locator('#scope-menu input[value="g1"]').check();
    await page.locator('#scope-menu input[value="hero"]').check();
    await click('#scope-menu','应用');
    await page.locator('.pl-search input').fill('运营测试成员');
    assert.deepEqual(await page.locator('#pl-results tbody .pl-lines .gtag').allTextContents(),['Discord 1.0']);
    // Temporary, browser-only task fixtures. Restore synchronously before any autosave event.
    const matrixValues = await page.evaluate(id => {
      const original = db.tasks;
      const shared = {status:'进行中',end:TODAY,audience:[id],responses:[{pid:id}]};
      try {
        db.tasks = [
          {...shared,id:'M1',title:'实际在所选群',groups:['g1','g2'],groupSnapshot:{[id]:['g1','g2']}},
          {...shared,id:'M2',title:'仅在未选群有交集',groups:['hero','g2'],responses:[]},
          {...shared,id:'M3',title:'发布时仅在未选群',groups:['g1','g2'],groupSnapshot:{[id]:['g2']}},
        ];
        matrix();
        byId('mxName').value=id;
        matrixBody();
        return Array.from(document.querySelectorAll('#mxContent tbody tr:first-child td'),td=>td.textContent).slice(1);
      } finally {
        db.tasks=original;
        closeDrawer();
      }
    },pid);
    assert.deepEqual(matrixValues,['1 / 1','已交','—','—']);
    assert.equal(await page.locator('#top').getByRole('button',{name:'群组规则'}).count(),0);
    await page.locator('#scope-trigger').click();
    await page.locator('#scope-menu input[value="hero"]').uncheck();
    await click('#scope-menu','应用');
    await click('#top .page-actions','群组规则');
    await page.locator('#chatMin').waitFor();
    await confirm('取消');
    await button('批量更新资料');
    await page.locator('#pl-bulk-quick').check();
    assert.equal(await page.inputValue('#pl-bulk-group'),'g1');
    await page.fill('#pl-bulk-input',pid+' 0 1');
    await drawer('确认更新');
    await page.locator('#drawer').waitFor({state:'hidden'});
    await save();
    assert.deepEqual(await page.evaluate(id => {
      const p=player(id);
      return [getChat(p,'g1'),crewCount(p,'g1'),getChat(p,'g2')];
    },pid),[0,1,20]);
    assert.deepEqual(await page.evaluate(id=>player(id).rosterRecordedOn,pid),
      {lane:today,rank:today,'chat:g2':today,'chat:g1':today,'count:g1':today});
    await page.locator('.pl-search input').fill(pid);
    await firstRow.locator('.pl-person').click();
    const stats=metrics.locator('tbody tr');
    assert.equal(await stats.count(),2);
    assert((await stats.nth(0).innerText()).includes(today+' 登记'));
    assert.equal(await stats.nth(1).locator('td').last().innerText(),'—');
    await close();

    await nav('成员更替');
    await page.getByLabel('搜索清退预览').fill(pid);
    await button('保留');
    assert(await page.evaluate(id => crewDraft().exclude.includes(id),pid));
    await button('保留名单 1');
    await page.locator('#crew-ex-list input').first().uncheck();
    await confirm('应用到草稿');
    const forecast = await page.evaluate(() => crewEvaluate('g1',crewDraft(),TODAY).hit.length);
    assert(forecast>0);
    await button('启用自动清退');
    if (await page.locator('#modal').getByText('启用并执行首轮',{exact:true}).count()) {
      await confirm('启用并执行首轮');
    } else {
      await confirm('确认启用');
      await save();
      await button('模拟到期');
    }
    await save();
    assert.equal(await members(),118-forecast);
    assert.deepEqual(await page.evaluate(id => player(id).groups,pid),['g2']);
    const outgoing = await page.evaluate(() => chCurrent.id);
    const entire = await exportCsv('全部',forecast);
    assert(entire.includes('仅移除本群身份组') && entire.includes('test-dc-actor'));
    await page.locator('.ch-filter input').fill('test-dc-actor');
    await page.locator('#ch-all').check();
    await drawer('标记异常');
    await page.fill('#ch-note','=核对身份组');
    await confirm('确认标记异常');
    await save();
    const one = await exportCsv('当前筛选',1);
    assert(one.includes("'=核对身份组"));
    await drawer('去补员 · 缺 '+forecast+' 人');
    await page.locator('#scope-trigger').click();
    await page.locator('#scope-menu input[value="g2"]').check();
    await click('#scope-menu','应用');
    await button('批量导入招募结果');
    await drawer('填入示例');
    assert.equal(await page.evaluate(() => crParsed.filter(x => !x.error).length),3);
    const names = await page.inputValue('#cr-text');
    await page.fill('#cr-text',names+'\n6010001(3018),运营测试成员,test-dc-actor,PH');
    await drawer('导入待筛选（4）');
    await save();
    assert.equal(new URL(page.url()).searchParams.get('group'),'g1,g2');
    for (const step of ['批量通过','登记已邀请','确认入群']) {
      assert.equal(await members(),118-forecast);
      await button(step);
      await confirm(step === '确认入群' ? '确认加入名单' : step);
      await save();
    }
    await refresh();
    assert.equal(await members(),118-forecast+4);
    assert.equal(await page.evaluate(() => db.players.length),953);
    const outdated = await page.evaluate(([id,bid]) =>
      crewBatches.find(b=>b.id===bid).items.find(i=>i.pid===id),[pid,outgoing]);
    assert.equal(outdated.status,'已失效');
    assert.equal(outdated.updates.length,1);
    await page.locator('.crew-tabs button').filter({hasText:'自动计划'}).click();
    const due = await page.evaluate(() => crewRules.g1.next);
    await button('模拟到期');
    await refresh();
    assert(await page.evaluate(date => crewRules.g1.next > date, due));
    if (await page.locator('#drawer.show').count()) await close();
    await page.locator('.crew-tabs button').filter({hasText:'自动计划'}).click();
    await button('暂停');
    await refresh();
    assert.equal(await page.evaluate(() => crewRules.g1.enabled),false);

    await page.locator('#scope-trigger').click();
    await page.locator('#scope-menu input[value="all"]').check();
    await click('#scope-menu','应用');
    await nav('玩家管理');
    await page.locator('.pl-search input').fill('运营测试成员');
    await page.locator('#main tbody tr').first().click();
    await drawer('编辑资料与分群');
    await page.fill('#pl-channel','test-dc-new');
    await page.selectOption('#pl-updated','n');
    await page.fill('#pl-lane','');
    await confirm('保存');
    await refresh();
    assert.deepEqual(await page.evaluate(id => {
      const p=player(id);
      return [p.updated,p.rosterRecordedOn.updated,p.rosterRecordedOn.lane,p.rosterRecordedOn.rank];
    },pid),[false,today,undefined,today]);
    assert(await page.evaluate(id => crewBatches.flatMap(b=>b.items).filter(i=>i.pid===id)
      .every(i=>i.status==='已失效'),pid));
    await select();
    await button('批量清退');
    await page.selectOption('#crew-manual-g','g2');
    await page.fill('#crew-manual-reason','跨群流程测试');
    await confirm('确认清退');
    await refresh();
    assert.deepEqual(await page.evaluate(id => player(id).groups,pid),['g1']);
    assert.equal(await page.evaluate(() => crewBatches[0].items[0].channel),'test-dc-new');
    assert.deepEqual(errors,[]);
    console.log('PASS members, plans, transfers, recruitment, exports, persistence, invalidation and manual removal');
  } finally {
    await browser.close();
  }
}

main().catch(err=>{console.error(err);process.exitCode=1});
