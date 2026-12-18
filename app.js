const one = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const examples = [
  [38, 231, 'How much did an address gain or lose across 100 blocks?',
   'For blocks 25,369,414–25,369,513, add the incoming and outgoing token transfers from the event logs. Report each total and the net change in base units.',
   {inflow_raw: '91,095,567', outflow_raw: '70,274,909,357', flow_delta_raw: '−70,183,813,790'}],
  [39, 185, 'Does the evidence support exchange control of an address?',
   'Combine the transaction pattern with dated labels. A structural association alone cannot establish who controls an address.',
   {techniques: 3, label_sources: 1, sweep: 748, in_d: '222,405', out_d: '15,582', claim_verdict: 'supported', label_status: 'silver'}],
  [39, 262, 'Do three consecutive swaps form a sandwich?',
   'In block 25,376,136, check for a round trip, a shared sender on the outer swaps, an independent middle transaction, and no accompanying liquidation.',
   {reciprocal: true, same_sender: true, victim_third_party: true, same_block: true, liq_absent: true, claim_verdict: 'supported', label_status: 'anchor_gold'}],
  [40, 265, 'Do ten swaps match the wash-trading pattern?',
   'Apply the rulebook to a same-sender sequence beginning at block 25,405,824. The verdict concerns the pattern of trades. It cannot establish intent or wrongdoing.',
   {span: 9, min_ratio: '0.0', single_initiator: true, mev_checks: '[0, 0, 0]', claim_verdict: 'supported', label_status: 'anchor_gold'}]
];
function selectTask(index) {
  const [page, count, question, context, answer] = examples[index];
  all('.choices button').forEach((el,i) => el.setAttribute('aria-pressed',i===index));
  one('#example').innerHTML = `<div class="case-label"><span>40 questions · ${count} fields</span>
    <a class="source" target="_blank" rel="noopener" href="ChainQABench.pdf#page=${page}">Example G.${index+1} ↗</a></div>
    <h3>${question}</h3><p>${context}</p>
    <details><summary>Reference answer</summary><dl>${Object.entries(answer).map(([k,v])=>`<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl></details>`;
}
all('.choices button').forEach((el,i)=>el.onclick=()=>selectTask(i));
selectTask(0);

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
      cell.style.setProperty('--level', v/140);
      if(v===max) cell.className='best';
    });
  }
}
all('.switch button').forEach((el,i)=>el.onclick=()=>{metric=i;render()});
all('th button').forEach((el,i)=>el.onclick=()=>{direction=column===i?-direction:-1;column=i;render()});
render();
const copy=one('#copy');
copy.onclick=async()=>{
  try {
    await navigator.clipboard.writeText(one('#bib').textContent);
    copy.textContent='Copied ✓';
  } catch {
    window.getSelection().selectAllChildren(one('#bib'));
    copy.textContent='Text selected';
  }
  setTimeout(()=>copy.textContent='Copy BibTeX',2000);
};
function showMenu(open) {
  one('#menu').setAttribute('aria-expanded',open);
  one('nav').classList.toggle('open',open);
}
one('#menu').onclick=()=>showMenu(!one('nav').classList.contains('open'));
document.addEventListener('click',e=>{if(!e.target.closest('#menu')) showMenu(false)});
document.addEventListener('keydown',e=>{if(e.key==='Escape')showMenu(false)});
function updateNav(){
  let current='overview';
  for(const section of all('main>section')) if(section.getBoundingClientRect().top<160) current=section.id;
  if(innerHeight+scrollY>=document.documentElement.scrollHeight-2)current='authors';
  for(const a of all('nav a')){
    if(a.hash==='#'+current)a.setAttribute('aria-current','location');
    else a.removeAttribute('aria-current');
  }
}
addEventListener('scroll',updateNav,{passive:true});
updateNav();
