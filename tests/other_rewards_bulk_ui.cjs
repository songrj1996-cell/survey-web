// Synthetic UI checks; --browser-shell serves production JS against isolated real routers.
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=path.resolve(__dirname,'..');
const source=fs.readFileSync(path.join(root,'static/js/features/reward-batches.js'),'utf8');
const escapeHtml=value=>String(value??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));

function environment(){
  const nodes=new Map(),events={},requests=[],toasts=[];
  let allowed=true,valid=true,failure=null,hold=null,sequence=0;
  class Element{
    constructor(){this.innerHTML='';this.textContent='';this.value='';this.listeners={};this.isConnected=true;this.disabled=false;this.classList={add(){},remove(){},contains(){return false;}};}
    set innerHTML(value){
      this.html=value;
      for(const match of value.matchAll(/\bid="([^"]+)"/g))nodes.set(match[1],new Element());
      for(const match of value.matchAll(/data-rb="(save-other|cancel-other)"/g))nodes.set(match[1],new Element());
    }
    get innerHTML(){return this.html;}
    addEventListener(name,handler){this.listeners[name]=handler;}
    querySelectorAll(selector){return selector==='input,select,textarea,button'?fields.map($):[];}
    querySelector(selector){return selector==='[data-rb="save-other"]'?$('save-other'):null;}
    insertAdjacentHTML(_,html){this.innerHTML+=html;}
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
      return {count:2,total_diamonds:300,records:[]};
    }
    return {tasks:[],other_rewards:[],imports:[],batches:[],groups:[{id:'group_a',name:'测试群甲'}]};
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
    fail:value=>{failure=value;},hold:value=>{hold=value;}};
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

function browserShell(){
  return `<!doctype html><html lang="zh-CN" data-theme="light"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>其他奖励批量录入 · 隔离验证</title><link rel="stylesheet" href="/static/style.css"><style>html,body{height:auto;overflow:auto}body{padding:24px}.qa-panel{padding:24px;background:var(--surface);border:1px solid var(--border);border-radius:14px;margin-top:20px}@media(max-width:700px){body{padding:8px}.qa-panel{padding:12px}}</style><body><p>隔离合成验证：真实奖励接口，合成名单与登录；外部网络和模型禁用。</p><p>测试 playerid：001234567890123456789、+628123456789</p><button class="btn btn--ghost" id="qa-theme">切换明暗主题</button><p id="qa-notice" role="status"></p><section class="qa-panel workflow-panel" id="reward-batches-panel"></section><script>window.$=id=>document.getElementById(id);window.esc=${escapeHtml.toString()};window.showToast=message=>$('qa-notice').textContent=message;</script><script src="/static/js/core/feature-permissions.js"></script><script>PlatformPermissions.apply({permission_levels:{reward:'use'},feature_catalog:[]});</script><script src="/static/js/features/reward-batches.js"></script><script>$('qa-theme').onclick=()=>document.documentElement.dataset.theme=document.documentElement.dataset.theme==='light'?'dark':'light';RewardBatches.open();</script></body></html>`;
}
if(process.argv.includes('--browser-shell'))process.stdout.write(browserShell());
else checks().catch(error=>{console.error(error);process.exitCode=1;});
