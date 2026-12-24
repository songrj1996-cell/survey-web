// Recognise links already present in the text. No network calls or URL construction.
function taskSurveyLinks(text){
 const candidates=new Set();
 for(const found of String(text??'').match(/https?:\/\/[^\s<>"'‘’“”()（）【】「」\[\]，。！？；：、]+/gi)||[]){
  const link=found.replace(/[.,!?;:*\x60…]+$/,'');
  if(link.length>2048||link.includes('\\')||/^https?:\/\/\//i.test(link))continue;
  let url;
  try{url=new URL(link)}catch{continue}
  const {hostname,pathname}=url;
  if(url.username||url.password||url.port)continue;
  if((hostname==='forms.gle'&&/^\/[\w-]+\/?$/.test(pathname))||
     (hostname==='docs.google.com'&&/^\/forms\/(?:u\/\d+\/)?d\/(?:e\/)?[\w-]+\/viewform\/?$/.test(pathname))||
     (hostname==='survey.mlbb.dev'&&/[^/]/.test(pathname)))candidates.add(link);
 }
 return [...candidates];
}

function taskSurveyLink(text){
 const candidates=taskSurveyLinks(text);
 return candidates.length===1?candidates[0]:'';
}

// Keep the original line for display and copying. Strip formatting only for detection.
function taskNoteLanguage(line){
 const sample=line.replace(/https?:\/\/\S+|<[^<>]+>/gi,'').trim().toLowerCase();
 const heading=sample.replace(/^[\s#>*_~\-【「\[]+/,'');
 const label=heading.match(/^(中文|简体中文|繁体中文|zh(?:-cn)?|cn|英文|英语|english|eng?|印尼语?|印尼文|印度尼西亚语|bahasa(?: indonesia)?|indonesian?|idn?)(?:版(?:本)?|文案|公告| version)?\s*(?=$|[:：】」\]*_])/);
 if(label&&!/^id\s*[:：]\s*\d/.test(heading)){
  if(/^(印|bahasa|indo|id)/.test(label[1]))return 'id';
  return /^(英|en)/.test(label[1])?'en':'zh';
 }
 if(/^(survei|tugas|aktivitas|kuesioner)\s*[】」\]]|^halo\b/.test(heading))return 'id';
 if(/^(问卷|调研|活动|任务|测试)\s*[】」\]]/.test(heading))return 'zh';
 const id=sample.match(/\b(untuk|dan|yang|ini|tidak|tugas|survei|kalian|mohon|silakan|silahkan|isi|mengisi|formulir|hadiah|jawaban|berikut|dengan|kamu|kita|kami|sebelum|akan|dari|halo|teman)\b/g);
 const en=sample.match(/\b(you|your|we|please|the|this|our|to|and|form|answer|fill|complete|survey|task|rewards?|feedback|before|will|submit|players|hello|everyone|thank)\b/g);
 if(id?.length>=2&&!(en?.length>=2))return 'id';
 if(/^(survey|(?:adv |ori )?task|activity|questionnaire|test)\s*[】」\]]|^hello\b/.test(heading))return 'en';
 if(en?.length>=2&&!(id?.length>=2))return 'en';
 if(/\p{Script=Han}{2}/u.test(sample)&&!/[ぁ-ヿ가-힣]/.test(sample))return 'zh';
 return '';
}

function taskLanguageImport(note){
 const lines=String(note??'').trim().split(/\r\n?|\n/);
 const source=lines[0].length<200&&/(?:·|Task\s*&\s*Activity|任务与活动).*第\s*\d+\s*[行条]\s*$/i.test(lines[0])?lines.shift().trim():'';
 const blocks={zh:[],en:[],id:[],other:[]},localizations={};
 let lang='other';
 for(const line of lines){
  // Bare links, Discord timestamps, bullets and blank lines follow their section.
  lang=taskNoteLanguage(line)||lang;
  blocks[lang].push(line);
 }
 for(const key of ['zh','en','id']){
  const text=blocks[key].join('\n').trim();
  if(text)localizations[key]={text,link:taskSurveyLink(text)};
 }
 return {source,localizations,other:blocks.other.join('\n').trim()};
}
