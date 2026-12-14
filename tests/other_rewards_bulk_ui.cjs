// Synthetic UI checks; --browser-shell serves production JS against isolated real routers.
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=path.resolve(__dirname,'..');
const source=fs.readFileSync(path.join(root,'static/js/features/reward-batches.js'),'utf8');
const escapeHtml=value=>String(value??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));

function environment(seed={}){
  const nodes=new Map(),events={},requests=[],toasts=[];
  let allowed=true,valid=true,failure=null,hold=null,sequence=0;
  let choices={tasks:[],other_rewards:[],imports:[],batches:[],groups:[{id:'group_a',name:'测试群甲'}],...seed};
  class Element{
    constructor(){this.innerHTML='';this.textContent='';this.value='';this.listeners={};this.dataset={};this.isConnected=true;this.disabled=false;this.checked=false;this.indeterminate=false;this.classList={add(){},remove(){},contains(){return false;}};}
    set innerHTML(value){
      this.html=value;
      for(const match of value.matchAll(/\bid="([^"]+)"/g))nodes.set(match[1],new Element());
      for(const match of value.matchAll(/data-rb="(save-other|cancel-other)"/g))nodes.set(match[1],new Element());
      this.inputs=[...value.matchAll(/<input\b([^>]*)>/g)].map(([,attributes])=>{
        const input=new Element();
        for(const [,key,value] of attributes.matchAll(/data-([a-z-]+)="([^"]*)"/g))input.dataset[key.replace(/-([a-z])/g,(_,letter)=>letter.toUpperCase())]=value;
        input.disabled=/\bdisabled\b/.test(attributes);input.checked=/\bchecked\b/.test(attributes);
        return input;
      });
    }
    get innerHTML(){return this.html;}
    addEventListener(name,handler){this.listeners[name]=handler;}
    querySelectorAll(selector){
      if(selector==='input,select,textarea,button')return fields.map($);
      const match=selector.match(/^\[data-([a-z-]+)\]$/);if(!match)return [];
      const key=match[1].replace(/-([a-z])/g,(_,letter)=>letter.toUpperCase());
      const inputs=this===nodes.get('reward-batches-panel')?[...nodes.values()].flatMap(node=>node.inputs||[]):this.inputs;
      return inputs.filter(input=>Object.hasOwn(input.dataset,key));
    }
    querySelector(selector){return selector==='[data-rb="save-other"]'?$('save-other'):null;}
    insertAdjacentHTML(_,html){const fragment=new Element();fragment.innerHTML=html;this.html+=html;this.inputs.push(...fragment.inputs);}
    showModal(){this.open=true;}
    close(){this.open=false;}
    reportValidity(){return valid;}
  }
  const fields=['rb-other-date','rb-other-group','rb-other-reason','rb-other-amount','rb-other-players','save-other','cancel-other'];
  const $=id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id);};
  const api=async(url,options={})=>{
    requests.push({url,...options});
    if(options.method==='POST'){
      if(hold)await hold;
      if(failure){const error=failure;failure=null;throw error;}
      if(url.endsWith('/previews')){
        const selected=choices.other_rewards.filter(row=>options.body.other_reward_ids.includes(row.id));
        return {id:'synthetic-preview',revision:1,selection:options.body,roster_snapshot:{read_at:'synthetic'},
          result:{unique_accounts:selected.length,total_diamonds:selected.reduce((sum,row)=>sum+row.amount,0),accounts:[],txt_preview:''},
          identity_issues:[],unresolved_conflicts:[],roster_changes:[],conflicts:[],identity_choices:{},selections:{},excluded_rows:[],ready:true};
      }
      return {count:2,total_diamonds:300,records:[]};
    }
    return choices;
  };
  const context={window:{workflowRequest:api,addEventListener:(name,handler)=>{events[name]=handler;},
    crypto:{randomUUID:()=>`synthetic-request-key-${++sequence}`}},$,esc:escapeHtml,
    PlatformPermissions:{canUse:()=>allowed},workflowTime:String,showToast:(...args)=>toasts.push(args)};
  vm.createContext(context);vm.runInContext(source,context);
  async function click(action){
    const button=$(action);button.dataset={rb:action};
    await $('reward-batches-panel').listeners.click({target:{closest:()=>button}});
  }
  function fill(text='001234567890123456789\n\n+628123456789'){
    $('rb-other-date').value='2026-11-13';$('rb-other-group').value='group_a';
    $('rb-other-reason').value='每周活动参与奖';$('rb-other-amount').value='150';$('rb-other-players').value=text;
    $('rb-other-form').oninput();
  }
  return {$,context,requests,toasts,events,click,fill,allow:value=>{allowed=value;},valid:value=>{valid=value;},
    fail:value=>{failure=value;},hold:value=>{hold=value;},setChoices:value=>{choices={...choices,...value};}};
}

async function checks(){
  const env=environment(),{$,click}=env;
  await env.context.window.RewardBatches.open();await click('other');
  const html=$('rb-other').innerHTML;
  assert.match(html,/奖励发放日期/);assert.match(html,/所属群/);assert.match(html,/奖励内容<input/);
  assert.match(html,/奖励金额（每人/);assert.match(html,/玩家 playerid（每行一个）<textarea/);
  assert.equal((html.match(/<textarea/g)||[]).length,1);
  env.fill();assert.match($('rb-other-summary').textContent,/已填 2 行.*每人 150 钻.*合计 300 钻/);
  env.valid(false);await click('save-other');assert.equal(env.requests.filter(r=>r.method==='POST').length,0);
  env.valid(true);env.fail(Object.assign(Error('整批未保存'),{detail:{issues:[{line_number:3,player_id:'<img src=x>',message:'找不到玩家'}]}}));
  await click('save-other');
  assert.match($('rb-other-errors').innerHTML,/第 3 行/);assert.match($('rb-other-errors').innerHTML,/&lt;img/);
  assert.doesNotMatch($('rb-other-errors').innerHTML,/<img/);
  assert.equal($('rb-other-players').value,'001234567890123456789\n\n+628123456789');
  const first=env.requests.find(r=>r.method==='POST');
  assert.equal(first.url,'/api/reward-batches/other-rewards/bulk');
  assert.equal(first.body.player_ids_text,$('rb-other-players').value);
  env.fail(Error('合成响应丢失'));await click('save-other');
  const posts=()=>env.requests.filter(r=>r.method==='POST');
  assert.equal(posts()[1].body.idempotency_key,first.body.idempotency_key,'retry retains operation key');
  env.fill('001234567890123456789\n+628123456789');
  let release;env.hold(new Promise(resolve=>{release=resolve;}));
  const pending=click('save-other');await new Promise(resolve=>setImmediate(resolve));
  assert.notEqual(posts()[2].body.idempotency_key,first.body.idempotency_key,'changed payload receives a new operation key');
  assert.equal($('rb-other-players').disabled,true);
  await click('save-other');await click('cancel-other');await click('other');
  assert.equal(posts().length,3,'busy dialog blocks duplicate submissions and cancellation');
  let prevented=false;$('rb-other-dialog').oncancel({preventDefault(){prevented=true;}});
  assert.equal(prevented,true);assert.equal($('rb-other-dialog').open,true);
  release();await pending;env.hold(null);
  assert.equal($('rb-other').innerHTML,'');assert.equal($('rb-other-dialog').open,false);
  assert.match(env.toasts.at(-1)[0],/已保存 2 位玩家.*300 钻/);
  await click('other');env.fill('001234567890123456789');env.allow(false);
  await click('save-other');assert.equal(posts().length,3,'read only cannot submit');
  env.allow(true);await click('cancel-other');assert.equal($('rb-other').innerHTML,'');
  await click('other');env.fill();
  let finish;env.hold(new Promise(resolve=>{finish=resolve;}));
  const stale=click('save-other');await new Promise(resolve=>setImmediate(resolve));
  env.events['group-management-scope-changed']();finish();await stale;
  assert.equal(env.toasts.filter(t=>/已保存/.test(t[0])).length,1,'scope change ignores stale save result');
  console.log('Other rewards bulk UI passed: layout, totals, validity, escaped line errors, retained input, retry keys, changed payload, duplicate clicks, busy/escape guard, success, read-only and stale scope.');
}

async function groupingChecks(){
  const rows=Array.from({length:100},(_,i)=>({id:`recording-a_${i}`,bulk_id:'recording-a',player_id:`player-${i}`,
    reason:'周末活动参与奖',amount:150,payout_date:'2026-11-13',identity:{group_name:'测试群甲'},selectable:true,
    owner_name:'合成研究员',created_at:'2026-11-13T02:00:00Z'}));
  const env=environment({other_rewards:rows}),{$,click}=env;
  const groupInputs=()=>$('reward-batches-panel').querySelectorAll('[data-rb-other-group]');
  const selectDate=date=>{const input=$('rb-date-tree').querySelectorAll('[data-rb-date]').find(input=>input.dataset.rbDate===date);assert(input,JSON.stringify({date,tree:$('rb-date-tree').innerHTML,errors:env.toasts}));input.checked=true;input.onchange();};
  const chooseGroup=(id,checked)=>{const input=groupInputs().find(input=>input.dataset.rbOtherGroup===id);assert(input&&!input.disabled);input.checked=checked;input.onchange();};
  const selectedIds=()=>env.requests.filter(request=>request.url.endsWith('/previews')).at(-1).body.other_reward_ids;
  await env.context.window.RewardBatches.open();selectDate('2026-11-13');
  assert.equal(groupInputs().length,1,'100 players produce one recording checkbox');
  assert.equal($('reward-batches-panel').querySelectorAll('[data-rb-other]').length,0,'players are not individual source choices');
  assert.match($('rb-sources').innerHTML,/<strong>周末活动参与奖<\/strong>/);
  assert.match($('rb-sources').innerHTML,/共 100 人 · 总额 15000 钻/);
  assert.match($('rb-sources').innerHTML,/<details class="reward-disclosure"><summary>查看玩家明细 · 100 人/);
  assert.doesNotMatch($('rb-sources').innerHTML,/<details[^>]*\bopen\b/,'player detail stays collapsed');
  chooseGroup('recording-a',true);await click('preview');
  assert.equal(selectedIds().length,100);
  assert.equal(new Set(selectedIds()).size,100,'whole recording submits each player once');
  await click('choices');assert.equal(groupInputs()[0].checked,true,'selection survives returning from preview');
  chooseGroup('recording-a',false);await click('preview');assert.equal(selectedIds().length,0);
  await click('choices');chooseGroup('recording-a',true);
  const partial=rows.map((row,i)=>({...row,consumed:i===0?'old-payout':null,selectable:i!==0}));
  env.setChoices({other_rewards:partial});await click('refresh');
  assert.equal(groupInputs().length,1);assert.equal(groupInputs()[0].checked,true);
  assert.match($('rb-sources').innerHTML,/本次可选 99 人 · 14850 钻 · 已进入批次 1 人/);
  await click('preview');assert.equal(selectedIds().length,99);assert(!selectedIds().includes(rows[0].id));
  await click('choices');
  env.setChoices({other_rewards:rows.map(row=>({...row,consumed:'old-payout',selectable:false}))});await click('refresh');
  assert.equal(groupInputs()[0].disabled,true,'fully consumed recording cannot be selected again');
  assert.equal(groupInputs()[0].checked,false);
  const second={...rows[0],id:'recording-b_0',bulk_id:'recording-b'};
  const legacy={...rows[0],id:'legacy-one'};delete legacy.bulk_id;
  const tomorrow={...rows[0],id:'tomorrow_0',bulk_id:'tomorrow',payout_date:'2026-11-14'};
  env.setChoices({other_rewards:[...rows,second,legacy,tomorrow]});await click('refresh');
  assert.equal(groupInputs().length,2,'same title/date/group from different recordings stays separate');
  assert.equal($('reward-batches-panel').querySelectorAll('[data-rb-other]').length,1,'legacy single entry stays compatible');
  assert(!groupInputs().some(input=>input.dataset.rbOtherGroup==='tomorrow'),'unselected dates remain excluded');
  chooseGroup('recording-a',false);chooseGroup('recording-b',true);await click('preview');
  assert.deepEqual(Array.from(selectedIds()),['recording-b_0']);
  await click('choices');
  env.setChoices({other_rewards:[{...second,reason:'<img src=x onerror=bad>',selectable:false}]});await click('refresh');
  assert.equal(groupInputs()[0].disabled,true,'read-only recording is disabled');
  assert.match($('rb-sources').innerHTML,/&lt;img/);assert.doesNotMatch($('rb-sources').innerHTML,/<img/);
  console.log('Other rewards recording grouping passed: 100 players/one checkbox, content as title, collapsed details, whole-recording selection, totals, deselection, partial/all consumed, separate same-name recordings, legacy, date scope, read-only and escaping.');
}

function browserShell(){
  return `<!doctype html><html lang="zh-CN" data-theme="light"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>其他奖励批量录入 · 隔离验证</title><link rel="stylesheet" href="/static/style.css"><style>html,body{height:auto;overflow:auto}body{padding:24px}.qa-panel{padding:24px;background:var(--surface);border:1px solid var(--border);border-radius:14px;margin-top:20px}@media(max-width:700px){body{padding:8px}.qa-panel{padding:12px}}</style><body><p>隔离合成验证：真实奖励接口，合成名单与登录；外部网络和模型禁用。</p><p>测试 playerid：001234567890123456789、+628123456789</p><button class="btn btn--ghost" id="qa-theme">切换明暗主题</button><p id="qa-notice" role="status"></p><section class="qa-panel workflow-panel" id="reward-batches-panel"></section><script>window.$=id=>document.getElementById(id);window.esc=${escapeHtml.toString()};window.showToast=message=>$('qa-notice').textContent=message;</script><script src="/static/js/core/time.js"></script><script src="/static/js/core/feature-permissions.js"></script><script>PlatformPermissions.apply({permission_levels:{reward:'use'},feature_catalog:[]});</script><script src="/static/js/features/reward-batches.js"></script><script>$('qa-theme').onclick=()=>document.documentElement.dataset.theme=document.documentElement.dataset.theme==='light'?'dark':'light';RewardBatches.open();</script></body></html>`;
}
if(process.argv.includes('--browser-shell'))process.stdout.write(browserShell());
else checks().then(groupingChecks).catch(error=>{console.error(error);process.exitCode=1;});
