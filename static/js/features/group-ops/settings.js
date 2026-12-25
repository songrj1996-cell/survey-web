for(const g of groups)if(!db.rules.some(r=>r.gid===g.id))db.rules.push({gid:g.id,chatMin:null});

// The member page exposes the rule only when a single group is in view.
function ruleEdit(gid){
 const rule=db.rules.find(r=>r.gid===gid);
 if(!rule||scope!==gid)return;
 modal(group(gid).name+' · 群组规则',`<div class="stack">
  <label class="field">近两月最低发言数<input type="number" min="0" max="99999999" step="1" placeholder="留空表示不考核" id="chatMin" value="${rule.chatMin??''}" oninput="plRulePreview('${gid}')"></label>
  <div class="hint">达到此值即达标，留空则不考核。缺少发言记录的玩家不计入发言偏少。</div>
  <p class="notice" id="pl-rule-preview" aria-live="polite"></p>
  <div class="hint">此设置仅影响本群的活跃统计。清退规则请在「成员更替」中设置。</div>
 </div>`,btn('取消','closeModal()')+btn('保存规则',`saveRule('${gid}')`,'primary'));
 plRulePreview(gid);
}
function plRulePreview(gid){
 const field=byId('chatMin'),preview=byId('pl-rule-preview');
 if(!field.validity.valid){preview.textContent='请填写 0 至 99999999 的整数，或留空。';return}
 const chats=members(gid).map(p=>getChat(p,gid)),known=chats.filter(n=>n!=null);
 preview.textContent=`在群 ${fmt(chats.length)} 人 · `+(field.value===''?'不考核发言':
  `发言偏少 ${fmt(known.filter(n=>n<field.valueAsNumber).length)} 人 · 缺记录 ${fmt(chats.length-known.length)} 人`);
}
async function saveRule(gid){
 const field=byId('chatMin'),button=byId('modal').querySelector('.sheetfoot .primary');
 if(!field.reportValidity()||button.disabled||scope!==gid)return;
 const rule=db.rules.find(r=>r.gid===gid),min=field.value===''?null:field.valueAsNumber;
 if(rule.chatMin===min)return closeModal();
 button.disabled=field.disabled=true;
 const ready=await opsRequireSaved();
 if(!field.isConnected||scope!==gid)return;
 button.disabled=field.disabled=false;
 if(!ready)return;
 rule.chatMin=min;
 logAction(`调整 ${group(gid).name} 发言规则 · ${min==null?'不考核':'近两月至少 '+min+' 条'}`);
 closeModal();render();opsCapture();
 await opsSaving;
 if(!opsStopped)toast('群组规则已更新');
}
function getChat(p,gid){
 if(p.groupChats && Object.hasOwn(p.groupChats,gid))return p.groupChats[gid];
 return p.groups.length===1&&p.groups[0]===gid&&!p.crewNew?.[gid]?p.chat??null:null
}
