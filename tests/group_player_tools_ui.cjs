// Invoked after importing the two synthetic players in the isolated workspace.
const assert=require('node:assert/strict');

module.exports=async function(p){
 const page=p.page();
 const click=(selector,name)=>p.locator(selector).getByRole('button',{name,exact:true}).click();
 const search=p.locator('.pl-search input');
 const rows=p.locator('#pl-results tbody tr');
 const snapshot=()=>p.evaluate(()=>({players:db.players,version:opsVersion,workspace:opsWorkspace}));
 const before=await snapshot();
 assert.equal(await rows.count(),2);
 const day=await p.evaluate(()=>TODAY);
 assert.deepEqual(before.players.find(x=>x.id==='PX1').rosterRecordedOn,
  {'chat:g1':day,'count:g1':day,'chat:g2':day,'count:g2':day});
 assert.deepEqual(before.players.find(x=>x.id==='PX2').rosterRecordedOn,{'chat:wa':day,'count:wa':day});
 assert.deepEqual(await rows.filter({hasText:'PX1'}).locator('td:nth-child(8) span').allTextContents(),['2','3']);
 assert.deepEqual(await rows.filter({hasText:'PX2'}).locator('td:nth-child(8) span').allTextContents(),['0']);
 await rows.filter({hasText:'PX2'}).locator('input[type="checkbox"]').click();
 await search.fill('PX1');
 assert.equal(await rows.count(),1);
 assert.match(await rows.innerText(),/PX1/);

 // Keep PX2 checked outside the visible results. The three actions must
 // use different sets even when the current page only contains PX1.
 async function exportRoster(mode,expectedIds){
  await click('#top','导出名单');
  assert.equal(await p.locator('#pl-export input[name="pl-export-mode"]').count(),3);
  assert(await p.locator('#pl-export input[value="selected"]').isChecked());
  await p.locator(`#pl-export input[value="${mode}"]`).check();
  const [request,download]=await Promise.all([
   page.waitForRequest(r=>r.method()==='POST'&&new URL(r.url()).pathname==='/api/group-operations/players/export'),
   page.waitForEvent('download'),
   p.locator('#pl-export-save').click()
  ]);
  const body=request.postDataJSON();
  assert.equal(body.workspace,before.workspace);
  assert.equal(body.version,before.version);
  assert.deepEqual(body.player_ids.sort(),expectedIds);
  assert.deepEqual(body.group_ids.sort(),['g1','g2','hero','wa']);
  assert.match(download.suggestedFilename(),/\.xlsx$/i);
  assert.equal(await download.failure(),null);
  const chunks=[];
  for await(const chunk of await download.createReadStream())chunks.push(chunk);
  assert.equal(Buffer.concat(chunks).readUInt32LE(0),0x04034b50,'Expected an Excel ZIP workbook');
  await p.locator('#pl-export').waitFor({state:'detached'});
 }
 await exportRoster('filtered',['PX1']);
 await exportRoster('selected',['PX2']);
 await exportRoster('all',['PX1','PX2']);
 await click('.pl-toolbar','重置');
 assert.equal(await search.inputValue(),'');
 assert.equal(await rows.count(),2);
 assert.equal(await p.locator('#pl-results input:checked').count(),0);

 await click('#pl-results','批量更新资料');
 await p.locator('#pl-bulk-quick').check();
 const preview=p.locator('#pl-bulk-preview tbody');
 await p.fill('#pl-bulk-input','PX1 0 7');
 assert.match(await preview.innerText(),/请指定统计所属群/);
 assert(await p.locator('#pl-bulk-save').isDisabled());
 await p.selectOption('#pl-bulk-group','g1');
 const text=await preview.innerText();
 assert.match(text,/Discord 1\.0/);
 assert.match(text,/近两月发言数\s*1\s*→\s*0/);
 assert.match(text,/名单任务数\s*2\s*→\s*7/);
 assert(await p.locator('#pl-bulk-save').isEnabled());
 await click('#drawer','取消');
 assert.deepEqual(await snapshot(),before,'Exporting or cancelling a preview must not change player data');
};
