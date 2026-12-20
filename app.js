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
  ["GPT-5.4-mini", 10.6, 43.1, 13.8, 47.7, 10.0, 44.6, 14.4, 47.6],
  ["GPT-5.6-terra", 26.2, 59.5, 31.9, 62.7, 35.0, 66.4, 33.1, 64.1],
  ["Gemini-3.1-Flash-Lite", 18.8, 51.4, 22.5, 56.7, 25.6, 58.2, 26.9, 59.3],
  ["Gemini-3.8-Flash", 53.1, 77.4, 53.1, 79.3, 51.2, 79.4, 50.0, 76.1],
  ["Gemma4-12B", 13.1, 26.6, 11.2, 32.7, 10.0, 35.3, 11.9, 34.6],
  ["Gemma4-31B", 21.9, 53.4, 30.0, 59.9, 32.5, 62.1, 32.5, 62.7],
  ["Qwen3-VL-8B-Instruct", 5.0, 29.3, 5.6, 35.5, 6.2, 34.0, 7.5, 42.4],
  ["Qwen3-30B-Instruct", 8.8, 27.8, 9.4, 40.0, 8.1, 35.3, 10.6, 41.0],
  ["Qwen3.5-9B", 10.0, 41.6, 10.0, 42.7, 8.8, 40.0, 15.0, 47.1],
  ["Qwen3.8-27B", 32.5, 63.2, 33.8, 62.1, 35.6, 64.8, 33.8, 64.6],
  ["Qwen3.8-27B-Finance", 35.6, 63.9, 37.5, 67.3, 40.0, 68.0, 40.0, 66.5]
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
