// Pure checks for the imported task-note adapter, using synthetic strings only.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const context={URL};
vm.runInNewContext(fs.readFileSync(require.resolve('../static/js/features/group-ops/task-language-import.js'),'utf8'),context);
const {taskLanguageImport:split,taskSurveyLink:link}=context;
const globalForm='https://survey.mlbb.dev/Global/Example1.0';
const localForm='https://forms.gle/FormSample';
const google='https://docs.google.com/forms/d/e/Example_A-2/viewform?usp=sf_link';
const source='UE · Task & Activity 第 30 行';
const en='# 【Survey】 Music Test 1.0\nPlease listen to the clips.\n\n## Timeline:\nThis task expires on <t:1860000000:f>\n\n## Rewards\n1. Fill the form: '+globalForm;
const id='*「Survei」 Musik untuk Desember*\n\nSilakan isi formulir ini!\n- Note: Ga perlu main\n\nDurasi Tugas:\nSejak besok\nDetail Tugas:\n'+localForm;
const parsed=split([source,en,id].join('\r\n'));
assert.equal(parsed.source,source);
assert.equal(parsed.other,'');
assert.deepEqual(Object.keys(parsed.localizations),['en','id']);
assert.equal(parsed.localizations.en.text,en);
assert.equal(parsed.localizations.id.text,id);
assert.equal(parsed.localizations.en.link,globalForm);
assert.equal(parsed.localizations.id.link,localForm);
const labels=split('【中文】请回答问卷。\n[EN] Hello!\n**Bahasa Indonesia:** Halo!');
assert.match(labels.localizations.zh.text,/请回答/);
assert.match(labels.localizations.en.text,/Hello/);
assert.match(labels.localizations.id.text,/Halo/);
const plain=split('请听音乐并填写问卷。\n\nPlease complete this survey.\n'+google+'\n\nSilakan isi formulir ini.\n'+localForm);
assert.equal(plain.localizations.zh.link,'');
assert.equal(plain.localizations.en.link,google);
assert.equal(plain.localizations.id.link,localForm);
assert.equal(split('??\n\n<@123>').other,'??\n\n<@123>');
assert.equal(split(null).other,'');
assert.equal(link('[Open]('+google+')'),google);
assert.equal(link('**'+globalForm+'**。'),globalForm);
assert.equal(link('<'+localForm+'>\n'+localForm+'.'),localForm);
assert.equal(link(globalForm+' '+localForm),'');
assert.equal(split(en+'\n'+google).localizations.en.link,'');
assert.equal(split('Hello!\nID: 12345\n'+globalForm+'\nHalo!\n'+localForm).localizations.en.link,globalForm);
assert.equal(link('https://example.org/music '+localForm),localForm);
for(const other of ['https://forms.gle.evil.invalid/example','https://survey.mlbb.dev@evil.invalid/abc',
 'https://user@forms.gle/x','https://forms.gle/','https://docs.google.com/forms/d/example/edit',
 'https://example.org/?redirect='+globalForm,'https://docs.google.com/document/d/example/viewform']){
 assert.equal(link(other),'',other);
}
vm.runInNewContext(fs.readFileSync(require.resolve('../static/js/features/group-ops/task-languages.js'),'utf8'),context);
const {taskCopyDraft,taskGroupDraft,taskValidLink}=context;
const copies=taskCopyDraft({archive:true,note:[source,en,google,id].join('\n')});
assert.equal(copies.en.text,en.replace(globalForm,'【问卷链接】')+'\n【问卷链接】');
assert.equal(copies.id.text,id.replace(localForm,'【问卷链接】'));
assert.equal(copies.en.link,'');
const task={localizations:{zh:{text:'请填写问卷'},en:{text:'Please fill in 【问卷链接】'},id:{text:'Silakan isi'}},
 surveyLinks:{g1:globalForm,g2:google,wa:localForm}};
assert.equal(taskGroupDraft(task,'g1'),'Please fill in '+globalForm);
assert.equal(taskGroupDraft(task,'g2'),'Please fill in '+google);
assert.equal(taskGroupDraft(task,'wa'),'Silakan isi\n\n'+localForm);
assert.equal(taskGroupDraft(task,'wa','zh'),'请填写问卷\n\n'+localForm);
assert.equal(taskGroupDraft({...task,localizations:{}},'wa'),'');
assert.equal(taskGroupDraft(task,'hero'),'Please fill in 【问卷链接】');
const old={groups:['g1','wa'],localizations:{en:{text:'Fill [问卷链接]',link:globalForm},id:{text:'Isi '+localForm,link:localForm}}};
context.taskPrepareCopy(old);
assert.equal(old.surveyLinks.g1,globalForm);
assert.equal(old.surveyLinks.wa,localForm);
assert.equal(taskGroupDraft(old,'g1'),'Fill '+globalForm);
assert.equal(taskGroupDraft(old,'wa'),'Isi '+localForm);
assert.equal(taskCopyDraft({localizations:{zh:{text:'请填写 https://example.org/old'}},
 surveyLinks:{g1:'https://example.org/old'}}).zh.text,'请填写 【问卷链接】');
for(const url of [globalForm,localForm,google,'https://example.org/q?x=1&y=2'])assert.ok(taskValidLink(url));
for(const url of ['http:///bad','javascript:alert(1)','http://user@forms.gle/x','https://host/path space','https://host:0/']){
 assert.equal(taskValidLink(url),false,url);
}
console.log('PASS: historical language sections, link cleanup and per-group copies');
