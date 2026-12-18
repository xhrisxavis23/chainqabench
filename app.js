const one = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const examples = all('.example');
const choices = all('.filters button');

function selectExample(id) {
  for (const panel of examples) panel.hidden = panel.id !== id;
  for (const button of choices) {
    button.setAttribute('aria-pressed',button.getAttribute('aria-controls')===id);
  }
}
for (const button of choices) {
  button.addEventListener('click',()=>{
    const id = button.getAttribute('aria-controls');
    selectExample(id);
    history.replaceState(null,'','#'+id);
  });
}
function followExampleLink() {
  const id = location.hash.slice(1);
  if (examples.some(panel=>panel.id===id)) {
    selectExample(id);
    one('#tasks').scrollIntoView({behavior:'instant'});
  }
}
followExampleLink();
window.addEventListener('hashchange',followExampleLink);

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
  all('#results th button').forEach((button,i)=>{
    const th=button.parentElement;
    if(i===column) th.setAttribute('aria-sort',direction<0?'descending':'ascending');
    else th.removeAttribute('aria-sort');
  });
  all('.switch button').forEach((el,i)=>el.setAttribute('aria-pressed',metric===i));
  one('#metric').textContent=metric?'Percentage of the 943 required fields answered correctly.':'Percentage of the 160 questions with every required field correct.';
  one('#results tbody').replaceChildren();
  for (const row of sorted) {
    const tr=one('#results tbody').insertRow();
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
all('#results th button').forEach((el,i)=>el.onclick=()=>{direction=column===i?-direction:-1;column=i;render()});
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
