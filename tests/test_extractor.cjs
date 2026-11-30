const test=require('node:test');
const assert=require('node:assert/strict');
const {extract}=require('../extension/extractor.js');
function txt(s){return {nodeType:3,textContent:s};}
function el(tag,children=[],attrs={}){
  const node={nodeType:1,tagName:tag.toUpperCase(),childNodes:children,
    getAttribute:k=>attrs[k]||null, contains(other){return this===other||children.some(x=>x.contains?.(other))},
    querySelector(selector){return selector==='code'?children.find(x=>x.tagName==='CODE')||null:null},
    get textContent(){return children.map(x=>x.textContent||'').join('')}
  };return node;
}
function message(section){return {querySelectorAll:()=>section,innerText:'fallback'};}
test('multiline code, paragraph boundaries, interface buttons and whitespace preserved',()=>{
  const code=el('code',[txt('import random\nzahlen = [1, 2]\n    print(zahlen)\n')],{class:'language-python'});
  const pre=el('pre',[code]);
  const markdown=el('div',[el('p',[txt('Einleitung')]),el('button',[txt('Ausführen')]),pre,el('p',[txt('Erklärung 1')]),el('p',[txt('Erklärung 2')])]);
  const result=extract(message([markdown,pre]));
  assert.equal(result,'Einleitung\n\n```python\nimport random\nzahlen = [1, 2]\n    print(zahlen)\n```\n\nErklärung 1\n\nErklärung 2');
  assert.ok(!result.includes('Ausführen'));
});
test('separate markdown and pre blocks are extracted in source order',()=>{
  const first=el('p',[txt('Vorher')]),pre=el('pre',[el('code',[txt('a\nb')])]),last=el('p',[txt('Nachher')]);
  assert.equal(extract(message([first,pre,last])),'Vorher\n\n```\na\nb\n```\n\nNachher');
});
test('fallback preserves existing fixtures without structured DOM',()=>{
  assert.equal(extract({querySelectorAll:()=>[],innerText:'A\nB'}),'A\nB');
});
test('fences expand when code itself contains backticks',()=>{
  const pre=el('pre',[el('code',[txt('```\nexample')])]);
  assert.ok(extract(message([pre])).startsWith('````\n'));
});

test('preserves literal newlines in non-pre text nodes instead of collapsing whitespace',()=>{
  const container=el('div',[txt('Zeile 1\n    Zeile 2\nZeile 3')]);
  assert.equal(extract(message([container])),'Zeile 1\n    Zeile 2\nZeile 3');
});
test('emphasis and inline code stay distinguishable in transported message',()=>{
  const p=el('p',[el('strong',[txt('Erklärung:')]),txt(' Nutze '),el('code',[txt('divmod()')]),txt(' für die Zeit.')]);
  assert.equal(extract(message([p])),'**Erklärung:** Nutze `divmod()` für die Zeit.');
});
test('structure probe reports only bounded tags, counts and newline metadata',()=>{
  const {inspectStructure}=require('../extension/extractor.js');
  const root=el('div',[el('p',[txt('PRIVATER TEXT\nweiter')]),el('pre',[el('code',[txt('SECRET CODE')])])]);
  const result=inspectStructure(root);
  assert.equal(result.counts.pre,1);
  assert.equal(result.counts.code,1);
  assert.equal(result.outline.find(x=>x.tag==='p').directNewlines,1);
  assert.ok(!JSON.stringify(result).includes('PRIVATER TEXT'));
  assert.ok(!JSON.stringify(result).includes('SECRET CODE'));
});

test('modern editor-style code lines retain indentation and order',()=>{
  const lines=[
    el('div',[txt('def countdown(n):')]),
    el('div',[txt('    for i in range(n):')]),
    el('div',[txt('        print(i)')])
  ];
  const editor=el('div',lines,{'data-code-block':'true','data-language':'python'});
  editor.querySelectorAll=selector=>selector.includes('.cm-line')?lines:[];
  const result=extract(message([editor]));
  assert.equal(result,'```python\ndef countdown(n):\n    for i in range(n):\n        print(i)\n```');
});
test('pre code prefers rendered line boundaries if textContent flattened',()=>{
  const code=el('code',[txt('a=1b=2')]);
  code.innerText='a=1\nb=2';
  const pre=el('pre',[code]);
  assert.equal(extract(message([pre])),'```\na=1\nb=2\n```');
});

test('real Brave trace: div data-code-block with nested toolbar and visual source',()=>{
  const header=el('div',[el('svg'),el('div',[txt('Python')]),el('div',[txt('Ausführen')])]);
  const body=el('div',[el('div',[txt('import timedef countdown(sekunden):    print(sekunden)')])]);
  body.innerText='import time\ndef countdown(sekunden):\n    print(sekunden)';
  const block=el('div',[header,body],{'data-code-block':'python','data-language':'python'});
  const explanation=el('p',[el('strong',[txt('Erklärung:')]),txt(' Dies ist der Timer.')]);
  const wrapper=el('div',[el('p',[txt('Einleitung')]),block,explanation]);
  const result=extract(message([wrapper]));
  assert.equal(result,'Einleitung\n\n```python\nimport time\ndef countdown(sekunden):\n    print(sekunden)\n```\n\n**Erklärung:** Dies ist der Timer.');
  assert.ok(!result.includes('Ausführen'));
});

test('active bridge preserves a GitHub Actions Markdown link from a rendered anchor',()=>{
  const {extract: activeExtract}=require('../extension-active/extractor.js');
  const url='https://github.com/owner/repo/actions/runs/123';
  const p=el('p',[el('a',[txt('Workflow')],{href:url}),txt(' und '),
    el('a',[txt('anderer Link')],{href:'https://example.org/private'})]);
  assert.equal(activeExtract(message([p])), '[Workflow]('+url+') und anderer Link');
});

test('active bridge preserves only canonical pull request and checks links',()=>{
  const {extract: activeExtract}=require('../extension-active/extractor.js');
  const url='https://github.com/owner/repo/pull/8';
  const p=el('p',[el('a',[txt('PR 8')],{href:url}),txt(' und '),
    el('a',[txt('Checks')],{href:url+'/checks'}),txt(' · '),
    el('a',[txt('Parameter')],{href:url+'?token=ignored'})]);
  assert.equal(activeExtract(message([p])), '[PR 8]('+url+') und [Checks]('+url+'/checks) · Parameter');
});

test('active bridge strips the ChatGPT referral from exact PR and run links',()=>{
  const {extract: activeExtract}=require('../extension-active/extractor.js');
  const repo='https://github.com/owner/repo';
  const pr=repo+'/pull/9';
  const run=repo+'/actions/runs/123';
  const referral='?utm_source=chatgpt.com';
  const p=el('p',[el('a',[txt('PR #9')],{href:pr+referral}),txt(' · '),
    el('a',[txt(run+referral)],{href:run+referral}),txt(' · '),
    el('a',[txt('Actions')],{href:repo+'/actions'+referral}),txt(' · '),
    el('a',[txt('Fremdparameter')],{href:pr+referral+'&token=ignored'})]);
  assert.equal(activeExtract(message([p])), '[PR #9]('+pr+') · '+run+' · Actions · Fremdparameter');
});

test('active bridge preserves repository Actions only when the anchor names a PR',()=>{
  const {extract: activeExtract}=require('../extension-active/extractor.js');
  const actions='https://github.com/acme/heating/actions';
  const href=actions+'?utm_source=chatgpt.com';
  const p=el('p',[el('a',[txt('CI für PR #10')],{href}),txt(' · '),
    el('a',[txt('CI-Übersicht')],{href})]);
  assert.equal(activeExtract(message([p])), '[CI für PR #10]('+actions+') · CI-Übersicht');
});

test('active bridge preserves a PR anchor without a recognized markdown wrapper',()=>{
  const {extract: activeExtract}=require('../extension-active/extractor.js');
  const actions='https://github.com/acme/heating/actions';
  const anchor=el('a',[txt('CI für PR #10')],{href:actions+'?utm_source=chatgpt.com'});
  const bubble=el('div',[el('p',[txt('Tests korrigiert.')]),el('p',[anchor])]);
  bubble.querySelectorAll=selector=>selector==='a[href]'?[anchor]:[];
  assert.equal(activeExtract(bubble), 'Tests korrigiert.\n\n[CI für PR #10]('+actions+')');
});
