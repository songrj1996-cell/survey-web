// Drafts live on the open form, never in the player record, until confirmation.
const caseMaxShots=6;
const caseImageIcon='<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="9" cy="10" r="1.5"/><path d="m4 18 5-5 3 3 4-5 5 5"/></svg>';

function caseEditor(field,label,placeholder){
 return `<div class="field">
  <label for="pl-${field}">${label}</label>
  <div class="case-editor">
   <textarea id="pl-${field}" placeholder="${placeholder}" aria-describedby="case-paste-tip"></textarea>
   <div class="case-draft"></div>
   <div class="case-tools">
    <button type="button" class="btn link small case-pick">${caseImageIcon}添加图片</button>
    <input hidden type="file" multiple accept="image/png,image/jpeg,image/webp">
    <span id="case-paste-tip"><kbd>Ctrl</kbd> + <kbd>V</kbd> 粘贴截图</span>
    <span class="case-count">0 / ${caseMaxShots}</span>
   </div>
   <div class="case-feedback" role="status"></div>
  </div>
 </div>`;
}
function caseImages(c){
 return [c.reasonImages,c.descImages].reduce((n,list)=>n+(Array.isArray(list)?list.length:0),0);
}
function caseImageBadge(c){
 const n=caseImages(c);
 return n?`<span class="case-badge">${caseImageIcon}${n} 张截图</span>`:'';
}
function caseThumbs(images,label,draft=false){
 if(!Array.isArray(images))return '';
 return images.slice(0,caseMaxShots).map((url,i)=>{
  if(typeof url!=='string'||!/^data:image\/(?:png|webp);base64,[a-zA-Z0-9+/]+={0,2}$/.test(url))return '<span class="hint">截图不可用</span>';
  const alt=label+' '+(i+1);
  return `<span class="case-shot">
   <button type="button" aria-label="放大${alt}" onclick="caseViewShot(this)"><img alt="${alt}" src="${url}"></button>
   ${draft?`<button type="button" class="case-remove" aria-label="移除${alt}" data-index="${i}">${icon('close',13)}</button>`:''}
  </span>`;
 }).join('');
}
function caseSaved(images,label){
 const thumbs=caseThumbs(images,label);
 return thumbs?`<div class="case-saved" role="group" aria-label="${label}">${thumbs}</div>`:'';
}
function caseViewShot(button){
 const image=button.querySelector('img').cloneNode();
 const dialog=document.createElement('dialog');
 dialog.className='case-viewer';
 dialog.setAttribute('aria-label',image.alt);
 dialog.innerHTML=`<div class="case-head"><b class="grow">${e(image.alt)}</b>
  <button type="button" class="btn small">原始大小</button>
  <button type="button" aria-label="关闭大图">${icon('close',20)}</button></div>
  <div class="case-view-port"></div>`;
 const port=dialog.querySelector('.case-view-port'),[zoom,close]=dialog.querySelectorAll('button');
 port.append(image);
 zoom.onclick=image.onclick=()=>{
  zoom.textContent=port.classList.toggle('case-actual')?'适应窗口':'原始大小';
  port.scrollTo(0,0);
 };
 close.onclick=()=>dialog.close();
 dialog.onclick=ev=>{if(ev.target===dialog)dialog.close()};
 dialog.onkeydown=ev=>{if(ev.key==='Escape')ev.stopPropagation()};
 dialog.onclose=()=>{dialog.remove();button.focus({preventScroll:true})};
 document.body.append(dialog);dialog.showModal();
}

// Re-encode locally to strip metadata. Keep small text screenshots lossless.
// Bound each image to 512 KiB so all six fit the 3 MiB allowance for each stage.
async function caseEncodeShot(file){
 if(!['image/png','image/jpeg','image/webp'].includes(file.type))throw new Error('请选择 PNG、JPG 或 WebP 图片');
 if(file.size>20*1024*1024)throw new Error('单张原图不能超过 20 MB，请先裁剪');
 const bitmap=await createImageBitmap(file);
 const canvas=document.createElement('canvas');
 try{
  const {width:w,height:h}=bitmap;
  let scale=Math.min(1,8192/Math.max(w,h),Math.sqrt(8000000/(w*h)));
  const encode=(type,q)=>new Promise(resolve=>canvas.toBlob(resolve,type,q));
  for(let i=0;i<5;i++){
   canvas.width=Math.max(1,Math.round(w*scale));canvas.height=Math.max(1,Math.round(h*scale));
   const ctx=canvas.getContext('2d');
   ctx.imageSmoothingQuality='high';ctx.drawImage(bitmap,0,0,canvas.width,canvas.height);
   let blob=i===0&&file.type==='image/png'?await encode('image/png'):null;
   if(!blob||blob.size>524288)blob=await encode('image/webp',i===0 ? .93 : .86);
   if(blob?.size&&blob.size<=524288){
    return new Promise((resolve,reject)=>{
     const reader=new FileReader();
     reader.onload=()=>resolve(reader.result);
     reader.onerror=()=>reject(reader.error);
     reader.readAsDataURL(blob);
    });
   }
   scale*=.8;
  }
  throw new Error('图片内容过多，请分段截图');
 }finally{bitmap.close();canvas.width=canvas.height=0}
}
function caseBindEditor(){
 const panel=byId('modalBody').querySelector('.case-editor');
 const file=panel.querySelector('input[type=file]'),pick=panel.querySelector('.case-pick');
 const draft=panel.querySelector('.case-draft'),feedback=panel.querySelector('.case-feedback');
 const submit=byId('modal').querySelector('.sheetfoot .primary');
 const shots=panel.shots=[];
 function update(){
  draft.innerHTML=caseThumbs(shots,'待提交截图',true);
  panel.querySelector('.case-count').textContent=shots.length+' / '+caseMaxShots;
  pick.disabled=shots.length>=caseMaxShots;
 }
 draft.addEventListener('click',ev=>{
  const remove=ev.target.closest('.case-remove');
  if(!remove)return;
  shots.splice(Number(remove.dataset.index),1);feedback.textContent='';update();
  panel.querySelector('textarea').focus();
 });
 pick.onclick=()=>file.click();
 file.onchange=()=>{panel.addShots([...file.files]);file.value=''};
 // Serialize rapid pastes, and discard late results if this form has closed.
 let pending=Promise.resolve(),queued=0;
 panel.addShots=files=>{
  if(!files.length)return;
  const room=caseMaxShots-shots.length-queued;
  if(!room){feedback.textContent='每次最多添加 6 张截图';return}
  const batch=files.slice(0,room);
  queued+=batch.length;submit.disabled=true;feedback.textContent='正在处理截图…';
  pending=pending.then(async()=>{
   let warning=files.length>room?'最多添加 6 张，超出的图片未添加':'';
   for(const photo of batch){
    if(!panel.isConnected)return;
    try{
     const image=await caseEncodeShot(photo);
     if(!panel.isConnected)return;
     shots.push(image);update();
    }catch(err){
     warning=err instanceof DOMException?'无法读取图片，请重新截图':err.message;
    }finally{queued--}
   }
   if(!panel.isConnected)return;
   submit.disabled=queued>0;
   feedback.textContent=warning||(queued?'正在处理截图…':'');
   if(!queued)panel.querySelector('.case-tools').scrollIntoView({block:'nearest'});
  });
 };
}
document.addEventListener('paste',ev=>{
 const panel=document.querySelector('#modal.show .case-editor');
 if(!panel||!ev.clipboardData||ev.defaultPrevented||document.querySelector('dialog[open]'))return;
 const clipboard=ev.clipboardData;
 const files=[...clipboard.files].filter(f=>f.type.startsWith('image/'));
 if(!files.length){
  for(const item of clipboard.items){
   if(item.kind==='file'&&item.type.startsWith('image/')){
    const file=item.getAsFile();if(file)files.push(file);
   }
  }
 }
 if(!files.length)return; // Native text-only paste keeps selection and undo.
 ev.preventDefault();
 const text=clipboard.getData('text/plain');
 if(text){
  const field=panel.querySelector('textarea');
  field.setRangeText(text,field.selectionStart,field.selectionEnd,'end');
 }
 panel.addShots(files);
});
