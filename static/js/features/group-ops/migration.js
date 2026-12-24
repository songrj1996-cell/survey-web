function migrationPlan(){opsMigrationView('members')}
 function opsMigrationView(key){
  const selected=key==='members'?'成员名单':key==='history'?'任务和奖励记录':'历史排期';
  drawer('迁移方案',`<div class="stack ops-migrate">
   <div class="notice">首次迁入先导入成员，再按玩家编号关联历史。日常任务、人员变更、复盘均在工作台维护。导入只追加核对通过的记录。</div>
   <div class="tabs">${[['members','成员名单'],['history','任务和奖励记录'],['projects','历史排期']].map(([k,t])=>`<button class="${key===k?'active':''}" onclick="opsMigrationView('${k}')">${t}</button>`).join('')}</div>
   <div class="between"><h3>${selected}</h3>${btn('下载模板',`opsTemplate('${key}')`,'link','file')}</div>
   <div id="ops-import-body"></div>
  </div>`,btn('取消','closeDrawer()')+btn('确认导入',`opsImport('${key}')`,'primary'),820);
  opsImportFields(key)
 }
