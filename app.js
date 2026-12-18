const one = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const repository = 'https://github.com/xhrisxavis23/chainqabench';
const taskNames = {T1:'Asset flows', T2:'Exchange attribution', T3:'MEV-related interactions', T4:'AMM wash-trading patterns'};
const appendix = {'T1-01':38,'T2-02':39,'T3-06':39,'T4-02':40};
const list = one('#list');
const item = one('#item');
const controls = ['#search','#difficulty','#kind'].map(one);
let dataset = [], matches = [], task = '', current = -1;

// Read the released tables directly. Quoted fields can contain commas, quotes and newlines.
function csvMap(text) {
  const rows = new Map();
  let columns, fields = [], value = '', quoted = false;
  for (let i=0; i<=text.length; i++) {
    const c = text[i];
    if (c === '"') {
      if (quoted && text[i+1] === '"') { value += '"'; i++; }
      else quoted = !quoted;
    } else if (!quoted && (c === ',' || c === '\n' || c === undefined)) {
      fields.push(value);
      value = '';
      if (c === ',') continue;
      if (!columns) columns = fields;
      else if (fields[0]) {
        if (fields.length !== columns.length) throw Error('Unexpected CSV row');
        const record = Object.fromEntries(columns.map((key,j)=>[key,fields[j]]));
        rows.set(record.qid,record);
      }
      fields = [];
    } else if (c !== '\r') value += c;
  }
  return rows;
}
async function loadText(path) {
  const response = await fetch('benchmark/'+path);
  if (!response.ok) throw Error(path);
  return response.text();
}
async function loadQuestions() {
  const [questions, items, answers] = await Promise.all([
    loadText('questions.jsonl'),
    loadText('ChainQABench_160_item.csv').then(csvMap),
    loadText('ChainQABench_160_answer_key.csv').then(csvMap)
  ]);
  return questions.trim().split('\n').map(line=>{
    const q = JSON.parse(line);
    const {evidence,computation} = items.get(q.qid);
    const {answer_json,capability_task} = answers.get(q.qid);
    return {...q, evidence, computation, title:capability_task, answers:JSON.parse(answer_json)};
  });
}
function element(tag,content,cls) {
  const el = document.createElement(tag);
  if (content !== undefined) el.textContent = content;
  if (cls) el.className = cls;
  return el;
}
function link(title,href) {
  const a = element('a',title+' ↗');
  a.href=href;
  a.target='_blank';
  a.rel='noopener';
  return a;
}
function disclosure(title,content) {
  const details = element('details');
  details.append(element('summary',title),content);
  return details;
}
// Show the individual records behind the two worked examples with log-level data.
function recordsTable(label, headings, rows) {
  const table=element('table',undefined,'records');
  table.createCaption().textContent=label;
  const header=table.createTHead().insertRow();
  for (const heading of headings) header.append(element('th',heading));
  const body=table.createTBody();
  for (const row of rows) {
    const tr=body.insertRow();
    for (const cell of row) tr.insertCell().textContent=cell;
  }
  const wrapper=element('div',undefined,'log-scroll');
  wrapper.tabIndex=0;
  wrapper.append(table);
  return wrapper;
}
function evidencePanel(q) {
  const panel=disclosure('Evidence summary',element('p',q.evidence));
  if (q.qid==='T1-01') {
    const transfers=[...q.evidence.matchAll(/block (\d+), log_index (\d+), (0x\w+)…→(0x\w+)…, value (\d+)/g)];
    const address=q.instruction.match(/0x[\da-f]{40}/i)?.[0];
    if (transfers.length && transfers.every(row=>address?.startsWith(row[3]) || address?.startsWith(row[4]))) {
      const rows=transfers.map(([,block,log,from,to,value])=>[
        block,log,address.startsWith(to)?'In':'Out',BigInt(value).toLocaleString('en-US')
      ]);
      panel.lastChild.before(recordsTable('Transfers for '+address.slice(0,10)+'…',
        ['Block','Log','Direction','Base units'],rows));
    }
  }
  if (q.qid==='T3-06') {
    panel.addEventListener('toggle',async()=>{
      try {
        const response=await fetch('evidence-hierarchy/example/T3-06.json');
        if (!response.ok) return;
        const {actions}=await response.json();
        const rows=actions.map(action=>{
          const {a0in,a1in,a0out,a1out}=JSON.parse(action.extra);
          return [action.log_index,BigInt(a0in)?'0 → 1':'1 → 0',
            BigInt(BigInt(a0in)?a0in:a1in).toLocaleString('en-US'),
            BigInt(BigInt(a0out)?a0out:a1out).toLocaleString('en-US')];
        });
        panel.lastChild.before(recordsTable('Swap amounts in base units · Block '+actions[0].block,
          ['Log','Token','Amount in','Amount out'],rows));
      } catch (error) { console.warn('Swap logs unavailable',error); }
    },{once:true});
  }
  return panel;
}
function showQuestion(index) {
  current=index;
  const q=matches[index];
  if (/^#T[1-4]-\d+$/.test(location.hash) && location.hash.slice(1)!==q?.qid) {
    history.replaceState(null,'',q?'#'+q.qid:'#tasks');
  }
  one('#prev').disabled=index<=0;
  one('#next').disabled=index>=matches.length-1;
  one('#share').disabled=!q;
  one('#position').textContent=q ? 'Question '+(index+1)+' of '+matches.length : '';
  item.replaceChildren();
  if (!q) {
    const reset=element('button','Clear filters','inline');
    reset.onclick=()=>resetFilters();
    item.append(element('h3','No matching questions'),element('p','Try a different ID, search term or difficulty.'),reset);
    return;
  }
  list.querySelector('[aria-current]')?.removeAttribute('aria-current');
  const active=list.children[index];
  active.setAttribute('aria-current','true');
  const offset=active.getBoundingClientRect().top-list.getBoundingClientRect().top;
  if(offset<0) list.scrollTop+=offset;
  else if(offset+active.offsetHeight>list.clientHeight) list.scrollTop+=offset+active.offsetHeight-list.clientHeight;

  const resources=element('div',undefined,'jump');
  resources.append(link('Rulebook',repository+'/blob/main/benchmark/rulebook/'+q.task+'_rulebook.md'),
    link('System prompt',repository+'/blob/main/benchmark/'+q.system_prompt_path));
  if (appendix[q.qid]) resources.append(link('Example G.'+q.task[1],'ChainQABench.pdf#page='+appendix[q.qid]));
  if (q.qid==='T3-06') resources.append(link('Source logs','evidence-hierarchy/example/T3-06.json'));
  const answers=element('dl');
  for (const field of q.answer_fields) {
    const value=q.answers[field].val;
    answers.append(element('dt',field),element('dd',typeof value==='string'?value:JSON.stringify(value)));
  }
  item.append(
    element('span',q.qid+' · '+taskNames[q.task],'chip'),
    element('span',q.difficulty,'chip neutral'), element('span',q.split,'chip neutral'),
    element('h3','Question'),element('p',q.instruction,'question'),resources,
    evidencePanel(q),
    disclosure('How to solve it',element('p',q.computation)),
    disclosure('Reference answer · '+q.answer_fields.length+(q.answer_fields.length===1?' field':' fields'),answers)
  );
}
function filterQuestions(qid) {
  const [search,difficulty,kind]=controls.map(input=>input.value.trim().toLowerCase());
  matches=dataset.filter(q=>(!task||q.task===task) && (!difficulty||q.difficulty===difficulty)
    && (!kind||q.split===kind) && (!search||[q.qid,q.title,q.instruction,taskNames[q.task]].join(' ').toLowerCase().includes(search)));
  one('#count').textContent=matches.length+(matches.length===1?' question':' questions');
  all('.filters button').forEach(el=>el.setAttribute('aria-pressed',task===el.dataset.task));
  list.replaceChildren(...matches.map((q,i)=>{
    const button=element('button');
    button.append(element('span',q.qid+' · '+q.difficulty),q.title);
    button.onclick=()=>showQuestion(i);
    return button;
  }));
  list.scrollTop=0;
  showQuestion(Math.max(0,matches.findIndex(q=>q.qid===qid)));
}
function resetFilters(qid) {
  for (const c of controls) c.value='';
  task='';
  filterQuestions(qid);
}
function questionFromHash() {
  const qid=location.hash.slice(1);
  if (!dataset.some(q=>q.qid===qid)) return;
  resetFilters(qid);
  one(matchMedia('(max-width:740px)').matches?'#example':'#tasks').scrollIntoView({behavior:'instant'});
}
function activateBrowser() {
  controls.forEach(el=>el.oninput=()=>filterQuestions());
  all('.filters button').forEach(el=>el.onclick=()=>{task=el.dataset.task;filterQuestions()});
  one('#reset').onclick=()=>resetFilters();
  one('#prev').onclick=()=>showQuestion(current-1);
  one('#next').onclick=()=>showQuestion(current+1);
  one('#share').onclick=async()=>{
    const url=new URL(location.href);
    url.hash=matches[current].qid;
    try { await navigator.clipboard.writeText(url.href); flash(one('#share'),'Copied'); }
    catch { window.prompt('Copy this question link',url.href); }
  };
  if (dataset.some(q=>q.qid===location.hash.slice(1))) questionFromHash();
  else filterQuestions();
  window.addEventListener('hashchange',questionFromHash);
}
loadQuestions().then(data=>{dataset=data;activateBrowser()}).catch(error=>{
  console.error(error);
  one('#count').textContent='Questions unavailable';
  one('#reset').textContent='Retry';
  one('#reset').onclick=()=>location.reload();
  item.replaceChildren(element('h3','Could not load the question files'),
    element('p','Retry or download the benchmark files directly from GitHub.'),
    link('Get the benchmark',repository+'/tree/main/benchmark'));
});
// Table 6. Each pair lists question and field accuracy for one condition.
const scores = [
  ["GPT-5.4-mini", 11.2, 46.6, 15.0, 49.7, 11.9, 47.5, 15.6, 48.9],
  ["GPT-5.6-terra", 26.2, 59.7, 31.9, 63.3, 35.0, 66.5, 33.1, 64.2],
  ["Gemini-3.1-Flash-Lite", 20.0, 52.1, 23.8, 57.2, 26.9, 58.5, 27.5, 59.5],
  ["Gemini-3.8-Flash", 53.1, 77.4, 53.1, 79.3, 51.2, 79.4, 50.0, 76.2],
  ["Gemma4-12B", 13.1, 29.6, 13.1, 34.7, 11.2, 37.3, 12.5, 37.6],
  ["Gemma4-31B", 23.1, 53.8, 30.6, 60.1, 33.1, 62.4, 33.1, 62.8],
  ["Qwen3-VL-8B-Instruct", 5.0, 29.9, 5.6, 35.9, 6.2, 34.4, 7.5, 42.6],
  ["Qwen3-30B-Instruct", 10.0, 29.1, 10.0, 41.2, 8.8, 35.5, 10.6, 42.2],
  ["Qwen3.5-9B", 10.6, 41.9, 10.6, 43.3, 9.4, 40.7, 15.6, 48.3],
  ["Qwen3.8-27B", 32.5, 63.4, 35.0, 62.7, 36.2, 65.0, 35.6, 65.0],
  ["Qwen3.8-27B-Finance", 35.6, 64.1, 38.8, 67.9, 40.6, 68.2, 40.6, 66.7]
];
let metric=0, column=0, direction=-1;
function render() {
  const value=(row,col)=>row[1+2*col+metric];
  const best=[0,1,2,3].map(c=>Math.max(...scores.map(row=>value(row,c))));
  const sorted=[...scores].sort((a,b)=>direction*(value(a,column)-value(b,column)));
  all('th button').forEach((button,i)=>{
    const th=button.parentElement;
    if(i===column) th.setAttribute('aria-sort',direction<0?'descending':'ascending');
    else th.removeAttribute('aria-sort');
  });
  all('.switch button').forEach((el,i)=>el.setAttribute('aria-pressed',metric===i));
  one('#metric').textContent=metric?'Percentage of the 943 required fields answered correctly.':'Percentage of the 160 questions with every required field correct.';
  one('tbody').replaceChildren();
  for (const row of sorted) {
    const tr=one('tbody').insertRow();
    const label=document.createElement('th');
    label.scope='row';
    label.textContent=row[0];
    tr.append(label);
    best.forEach((max,c)=>{
      const cell=tr.insertCell(), v=value(row,c);
      cell.textContent=v.toFixed(1)+'%';
      cell.style.setProperty('--level', v/235);
      if(v===max) cell.className='best';
    });
  }
}
all('.switch button').forEach((el,i)=>el.onclick=()=>{metric=i;render()});
all('th button').forEach((el,i)=>el.onclick=()=>{direction=column===i?-direction:-1;column=i;render()});
render();
function flash(button,label) {
  const old=button.innerHTML;
  button.textContent=label;
  button.disabled=true;
  setTimeout(()=>{button.innerHTML=old;button.disabled=false},1600);
}
const copy=one('#copy');
copy.onclick=async()=>{
  try {await navigator.clipboard.writeText(one('#bib').textContent);flash(copy,'Copied ✓')}
  catch {window.getSelection().selectAllChildren(one('#bib'));flash(copy,'Text selected')}
};
const menu=one('#menu');
function showMenu(open) {
  menu.setAttribute('aria-expanded',open);
  one('nav').classList.toggle('open',open);
}
menu.onclick=()=>showMenu(!one('nav').classList.contains('open'));
document.addEventListener('click',e=>{if(!menu.contains(e.target)) showMenu(false)});
document.addEventListener('keydown',e=>{if(e.key==='Escape')showMenu(false)});
const sections=all('main>section');
function updateNav() {
  let active='overview';
  for(const section of sections) if(section.getBoundingClientRect().top<135)active=section.id;
  if(innerHeight+scrollY>=document.documentElement.scrollHeight-2)active='citation';
  for(const a of all('nav a')){
    if(a.hash==='#'+active)a.setAttribute('aria-current','location');
    else a.removeAttribute('aria-current');
  }
}
addEventListener('scroll',updateNav,{passive:true});
updateNav();
