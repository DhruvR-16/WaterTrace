const $ = id => document.getElementById(id);
const percent = share => share === null ? '–' : `${Math.round(share * 100)}%`;
const day = time => new Date(time).toLocaleDateString('en-GB',{day:'numeric',month:'short',year:'numeric',timeZone:'Asia/Kolkata'});
const GROUPS = {'test-2026':'2026 floods, in places it never saw','test-unseen':'Three districts it never saw'};
let report, shown;

function element(tag,text,properties = {}) {
  return Object.assign(document.createElement(tag),text === undefined ? {} : {textContent:text},properties);
}

function picture(name) {return `/static/flood-model/${shown.number}-${name}`;}

function setBase() {
  const base = document.querySelector('[name=base]:checked').value;
  $('base').src = picture(`${base}.jpg`);
  $('base').alt = {photo:'Satellite photo',during:'Radar image from the monsoon',before:'Radar image from the dry season'}[base] + ` of ${$('place').textContent}`;
}

function show(example) {
  shown = example;
  $('place').textContent = `${example.region}, ${day(example.photo_time)}`;
  $('place-note').textContent = `${example.lat}° N, ${example.lon}° E. Photo and radar ${example.hours_apart} hours apart. ${example.v3.open_water_ha.toLocaleString('en-IN')} ha of unusual water.`;
  setBase();
  $('left').src = picture('copernicus.png');
  $('right').src = picture('v3.png');
  const rows = [['Water found','found'],['Marked and right','right']];
  $('place-scores').replaceChildren(...rows.map(([label,key]) => {
    const row = element('tr');
    row.append(element('th',label,{scope:'row'}),element('td',percent(example.copernicus[key])),element('td',percent(example.v3[key])));
    return row;
  }));
  for (const button of $('places').querySelectorAll('button')) button.setAttribute('aria-pressed',String(Number(button.value) === example.number));
}

function placeButton(example) {
  const item = element('li'), button = element('button',undefined,{type:'button',value:example.number});
  const gain = Math.round((example.v3.found - example.copernicus.found) * 100);
  button.append(element('img',undefined,{src:`/static/flood-model/${example.number}-photo.jpg`,alt:''}),element('b',example.region),
    element('small',day(example.photo_time)),element('span',`${gain > 0 ? '+' : gain < 0 ? '−' : ''}${Math.abs(gain)}`,{className:'gain',title:'Percentage points more or less water found than Copernicus'}));
  button.addEventListener('click',() => show(example));
  item.append(button);
  return item;
}

function bar(name,share,ours) {
  const row = element('div',undefined,{className:`bar${ours ? ' ours' : ''}`});
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg'), rect = document.createElementNS('http://www.w3.org/2000/svg','rect');
  svg.setAttribute('aria-hidden','true');
  rect.setAttribute('height','8');
  rect.setAttribute('width',`${share * 100}%`);
  svg.append(rect);
  row.append(element('span',name),svg,element('b',percent(share)));
  return row;
}

function overall() {
  const parts = [];
  for (const [key,name] of Object.entries(GROUPS)) {
    const split = report.splits[key], [low,high] = split.gain_interval_95.map(v => Math.round(v * 100));
    parts.push(element('h3',name),bar('Copernicus',split.copernicus.found,false),bar('Our model',split.v3.found,true),
      element('p',`Water found, over ${split.squares} squares. Of what it marked, our model was right ${percent(split.v3.right)} of the time and Copernicus ${percent(split.copernicus.right)}. The likely range of the gain is ${low} to ${high} points.`,{className:'note'}),
      element('p',`Copernicus gives no answer for ${percent(1 - split.copernicus_shared.open_water_ha / split.copernicus.open_water_ha)} of this water. On the land both maps judge, our model found ${percent(split.v3_shared.found)} and Copernicus ${percent(split.copernicus_shared.found)}.`,{className:'note'}));
  }
  $('overall').replaceChildren(...parts);
}

function describe() {
  const training = report.training, passed = Object.values(report.splits).filter(split => split.passes_rule).length;
  $('verdict').textContent = report.use_in_app
    ? 'Passed. It met the rule we wrote before the test, on both sets of unseen places. So it now runs in every field check, next to Copernicus. It can add a field to the visit list, but never calls one dry.'
    : `Experiment. It met the rule we wrote before the test on ${passed} of 2 sets of unseen places, so the field check still uses Copernicus.`;
  $('steps').replaceChildren(...[
    `Collected ${training.train_squares + training.valid_squares} squares of 10 × 10 km from farming districts of India and Bangladesh, 2021 to 2025: radar before and during the monsoon.`,
    'Marked the water automatically, from a clear satellite photo taken within a day of the radar.',
    `Trained five versions of a neural network (U-Net) and kept the best on 2025 data. It has ${training.parameters.toLocaleString('en-IN')} adjustable numbers.`,
    'Tested it once, on places it never saw, against the Copernicus map of the same satellite pass.'].map(text => element('li',text)).map(item => {
      const words = element('span',item.textContent);
      item.replaceChildren(words);
      return item;
    }));
}

for (const input of document.querySelectorAll('[name=base]')) input.addEventListener('change',setBase);
$('slider').addEventListener('input',() => $('stage').style.setProperty('--at',`${$('slider').value}%`));
$('menu-button').addEventListener('click',() => $('menu-button').setAttribute('aria-expanded',String($('menu-button').getAttribute('aria-expanded') !== 'true')));

try {
  const response = await fetch('/static/flood-model/results.json');
  if (!response.ok) throw new Error(response.status);
  report = await response.json();
  $('places').replaceChildren(...report.examples.map(placeButton));
  overall();
  describe();
  show(report.examples[0]);
} catch {
  $('place').textContent = 'The test results could not be loaded. Restart WaterTrace and reload this page.';
}
