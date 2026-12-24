// Keep the administrator editor mounted as one instance across workspace renders.
paths.model='M12 3v3M5 10H3m18 0h-2M5 16H3m18 0h-2M7 6h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2ZM9 11v2m6-2v2m-5 3h4';
let opsModelsHost,opsModelsLoading;

function opsModelsPage(){
 const back='返回'+navs[pageBeforeModels][0];
 return heading('模型管理','公告翻译和质量标注分别配置',btn(back,'go(pageBeforeModels)','','left'));
}
function opsModelsTheme(){
 const editor=opsModelsHost?.shadowRoot.getElementById('model-settings-root');
 if(editor)editor.dataset.theme=document.documentElement.dataset.theme||'light';
}
function opsModelAsset(path,root,stylesheet=false){
 return new Promise((resolve,reject)=>{
  const node=document.createElement(stylesheet?'link':'script');
  node.onload=resolve;
  node.onerror=()=>{node.remove();reject(new Error('模型管理资源加载失败'))};
  if(stylesheet){
   node.rel='stylesheet';node.href=path;root.prepend(node);
  }else{
   node.modelSettingsRoot=root;node.src=path;document.head.append(node);
  }
 });
}
async function loadOpsModels(root){
 const editor=root.getElementById('model-settings-root');
 editor.textContent='正在加载模型管理…';
 try{
  if(!root.querySelector('link'))await opsModelAsset('/static/style.css?v=114',root,true);
  if(typeof formatBeijingTime==='undefined')await opsModelAsset('/static/js/core/time.js',root);
  if(!window.ModelSettings)await opsModelAsset('/static/js/features/model-settings.js?v=10',root);
  window.workflowConfirm??=async message=>window.confirm(message);
  await window.ModelSettings.load({initialTask:'group_operations.announcement_translation'});
 }catch{
  editor.textContent='暂时无法加载模型管理。';
  const retry=document.createElement('button');
  retry.type='button';retry.className='btn';retry.textContent='重新加载';
  retry.onclick=()=>{opsModelsLoading=loadOpsModels(root)};
  editor.append(retry);
 }
}
function mountOpsModels(main){
 if(!opsModelsHost){
  opsModelsHost=document.createElement('div');
  opsModelsHost.id='ops-models-host';
  // Isolate the platform stylesheet and form events from the calendar and roster.
  const root=opsModelsHost.attachShadow({mode:'open'});
  root.innerHTML=`<style>
    :host{display:block;min-width:0}
    #model-settings-root{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);padding:clamp(12px,1.5vw,24px)}
    .model-settings>.model-settings-title h2{display:none}
    .model-settings>.model-settings-title{justify-content:flex-end}
    ${window.opsSandbox?'.model-settings>.model-settings-title,.model-settings .ms-sync-bar,.model-settings .ms-price{display:none}':''}
  </style><div id="model-settings-root"></div>`;
 }
 main.append(opsModelsHost);
 opsModelsTheme();
 opsModelsLoading??=loadOpsModels(opsModelsHost.shadowRoot);
}
