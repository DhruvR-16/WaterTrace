'use strict';
const $ = id => document.getElementById(id);
const M = window.WaterTraceModel;
const GROUPS = {all:'All',visit:'Visit',cannot_tell:'Call',no_flood_seen:'No flood'};
const TAGS = {visit:'Visit first',cannot_tell:'Call or visit',no_flood_seen:'No flood seen'};
const STEPS = {fields:'Read field outlines',search:'Find satellite passes',maps:'Download flood maps',model:'Run our flood model',compare:'Compare with each field',order:'Put in visit order'};
const REPLAY_MS = 1500, LIVE_DAYS = 30, EXAMPLE_DATES = ['2021-08-05','2021-09-05'];
const slim = () => matchMedia('(max-width:1000px)').matches;
const still = () => matchMedia('(prefers-reduced-motion:reduce)').matches;
let report, group, chosen = null, pass = 0, playing = null, source = null, request = null;

function element(tag, text, className) {const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;}
function svg(tag, attrs) {const el=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const [key,value] of Object.entries(attrs))el.setAttribute(key,value);return el;}
function icon(name) {const el=svg('svg',{'aria-hidden':'true'});el.append(svg('use',{href:`#i-${name}`}));return el;}

/* Map */
const map = new window.WaterTraceMap.FieldMap($('map'),{
  free() {
    const time = $('time').getBoundingClientRect(), b = innerHeight-time.top+14;
    if (slim()) return {l:56,r:28,t:64,b};
    return {l:$('tools').getBoundingClientRect().right+24,r:$('card').hidden?40:innerWidth-$('card').getBoundingClientRect().left+20,t:70,b};
  },
  under: () => slim() ? innerHeight-$('time').getBoundingClientRect().top : 0,
  label: field => `${field.rank}: ${field.id}, ${TAGS[field.group].toLowerCase()}`,
  onPick: field => select(field),
  onHover: fields => {for (const row of document.querySelectorAll('.row')) row.classList.toggle('hot',fields.includes(row.field));},
});

/* Time */
function go(index) {
  pass = index;
  map.to(index);
  const time = report.times[index];
  $('when').textContent = `${M.day(time)} ${time.slice(0,4)}, ${time.slice(11,16)} IST`;
  showNotes();
  countTo(report.flooded_km2[index]);
  [...$('film').children].forEach((button,at)=>button.setAttribute('aria-pressed',String(at===index)));
  const shot = $('film').children[index];
  if (shot) $('film').scrollLeft = shot.offsetLeft-$('film').offsetLeft-($('film').clientWidth-shot.offsetWidth)/2;
  drawChart();
}

function showNotes() {
  const ours = report.only_model_km2[pass];
  $('pass-note').textContent = chosen?`This field: ${M.seenText(chosen.passes[pass])}`:M.passNote(report,pass);
  $('ours-note').textContent = !chosen && ours>=.05?`${ours.toFixed(1)} km² only by our model`:'';
}

function countTo(value) {
  const node = $('area'), from = Number(node.textContent), start = performance.now(), time = still()?0:700;
  cancelAnimationFrame(countTo.frame);
  const step = now => {
    const t = time?Math.min(1,Math.max(0,now-start)/time):1;
    node.textContent = (from+(value-from)*(1-(1-t)**3)).toFixed(1);
    if (t<1) countTo.frame = requestAnimationFrame(step);
  };
  step(start);
}

// Passes stand at their true dates. The dashed line only joins them: nobody saw the water in between.
function drawChart() {
  const width = $('chart').clientWidth, height = $('chart').clientHeight;
  if (!report || !width) return;
  const stamps = report.times.map(Date.parse), step = M.chartStep(Math.max(...report.flooded_km2)), last = stamps.length-1;
  const margin = Math.max((stamps[last]-stamps[0])*.07,432e5), from = stamps[0]-margin, span = stamps[last]+margin-from;
  const left = 38, foot = 22, head = 10, x = stamp => left+(stamp-from)/span*(width-left-6), y = value => head+(1-value/step/3)*(height-foot-head);
  const picture = svg('svg',{width,height,'aria-hidden':'true'}), points = stamps.map((stamp,index)=>[x(stamp),y(report.flooded_km2[index])]);
  for (let tick=0;tick<4;tick++) {
    const text = svg('text',{x:left-8,y:y(tick*step)+4,class:'tick'});
    text.textContent = Number((tick*step).toPrecision(3));
    picture.append(svg('line',{x1:left,x2:width,y1:y(tick*step),y2:y(tick*step),class:'grid'}),text);
  }
  const line = points.map(String).join('L'), floor = y(0), [here] = points[pass];
  picture.append(svg('path',{d:`M${points[0][0]},${floor}L${line}L${points[last][0]},${floor}Z`,class:'fill'}),svg('path',{d:`M${line}`,class:'join'}),svg('line',{x1:here,x2:here,y1:2,y2:floor,class:'here'}));
  const named = [here];  // Leave out dates that would run into each other, never the chosen one.
  points.forEach(([at],index)=>{if (index!==pass && named.every(other=>Math.abs(other-at)>46)) named.push(at);});
  points.forEach(([at,top],index)=>{
    picture.append(svg('circle',{cx:at,cy:top,r:index===pass?5:last>15?2.5:3.5,class:`dot${index===pass?' on':''}`}));
    if (!named.includes(at)) return;
    const text = svg('text',{x:Math.min(at,width-22),y:height-6,class:`date${index===pass?' on':''}`});text.textContent = M.day(report.times[index]);picture.append(text);
  });
  if (!drawChart.buttons || drawChart.report!==report) {
    drawChart.report = report;
    drawChart.buttons = report.times.map((time,index)=>{
      const button = element('button'), area = report.flooded_km2[index].toFixed(1);
      button.type = 'button';button.append(element('span',`${M.day(time)}: ${area} km²`));
      button.setAttribute('aria-label',`${M.day(time)}: ${area} square kilometres under water. ${M.passNote(report,index)}`);
      button.addEventListener('click',()=>{stop();go(index);});
      return button;
    });
    $('chart').replaceChildren(picture,...drawChart.buttons);
  } else $('chart').firstChild.replaceWith(picture);
  drawChart.buttons.forEach((button,index)=>{
    const [at,top] = points[index], start = index?(points[index-1][0]+at)/2:left, end = index<last?(points[index+1][0]+at)/2:width, reach = Math.min(at-start,end-at,60);
    button.style.left = `${at-reach}px`;button.style.width = `${2*reach}px`;
    button.style.setProperty('--top',`${top}px`);
    button.classList.toggle('low',top<34);button.classList.toggle('edge',width-at<60);
    button.setAttribute('aria-pressed',String(index===pass));
  });
}

function showPlay() {$('play').replaceChildren(icon(playing?'pause':'play'),playing?'Pause':'Replay flood');}
function stop() {clearInterval(playing);playing = null;showPlay();}
function replay(end=report.times.length-1) {
  stop();go(0);
  if (end) playing = setInterval(()=>{go(pass+1);if (pass>=end) stop();},REPLAY_MS);
  showPlay();
}
// The pass with the most flooded fields; the last one is often dry again.
function busiest() {
  const flooded = report.times.map((_,index)=>M.passCounts(report,index).flood);
  return flooded.lastIndexOf(Math.max(...flooded));
}

/* Fields */
const inGroup = field => group==='all' || field.group===group;
const listed = () => {const wanted = $('search').value.trim().toLowerCase();return report.fields.filter(field=>inGroup(field) && field.id.toLowerCase().includes(wanted));};

function strip(field) {
  const el = element('span',undefined,'strip');
  el.setAttribute('aria-hidden','true');
  el.append(...field.passes.map(seen=>{
    const cell = element('i',undefined,seen.state);
    cell.classList.toggle('ours',Boolean(seen.only_model));
    if (seen.state==='flood') cell.style.setProperty('--share',`${Math.max(20,seen.flooded_share*100)}%`);
    return cell;
  }));
  if (field.passes.length>8) el.classList.add('tight');
  return el;
}

function showList() {
  const fields = listed();
  map.fields = fields;map.draw();
  $('list-empty').hidden = fields.length>0;
  $('list-empty').textContent = $('search').value.trim() ? 'No field here has that name.' : 'No fields in this group.';
  $('list').replaceChildren(...fields.map(field=>{
    const item = element('li'), row = element('button',undefined,`row ${field.group}`), copy = element('span');
    row.type = 'button';row.field = field;row.setAttribute('aria-pressed',String(field===chosen));
    copy.append(element('b',field.id),element('small',M.rowNote(field)));
    row.append(element('span',field.rank,'rank'),copy,strip(field));
    row.addEventListener('click',()=>select(field));
    row.addEventListener('mouseenter',()=>map.glow(field));row.addEventListener('mouseleave',()=>map.glow(null));
    item.append(row);
    return item;
  }));
}

function showGroups() {
  $('groups').replaceChildren(...Object.entries(GROUPS).map(([key,name])=>{
    const button = element('button',name);
    button.type = 'button';button.setAttribute('aria-pressed',String(key===group));
    button.append(element('b',key==='all'?report.fields.length:report.fields.filter(field=>field.group===key).length));
    button.addEventListener('click',()=>{group = key;$('search').value = '';home();[...$('groups').children].find(other=>other.textContent.startsWith(name)).focus();});
    return button;
  }));
}

function home() {
  chosen = map.chosen = null;$('card').hidden = true;showNotes();
  showGroups();showList();
  map.show(map.fields.length?map.fields:report.fields);
}

function mark() {for (const row of document.querySelectorAll('.row')) row.setAttribute('aria-pressed',String(row.field===chosen));}

function select(field) {
  if (field===chosen) {home();return;}
  stop();
  chosen = map.chosen = field;
  if (!listed().includes(field)) {group = inGroup(field)?group:field.group;$('search').value = '';showGroups();showList();}
  mark();
  [...document.querySelectorAll('.row')].find(row=>row.field===field).scrollIntoView({block:'nearest'});
  showCard(field);
  // Open on the pass that explains the ranking, not one where the water has gone.
  go(field.group==='visit'?field.passes.findLastIndex(seen=>seen.state==='flood'):field.flood_distance_pass??report.times.length-1);
  map.show([field],8.5,1.2,1200);
}

function showCard(field) {
  $('card').hidden = false;$('card').scrollTop = 0;
  $('card-title').textContent = field.id;$('card-tag').textContent = TAGS[field.group];$('card-tag').className = `tag ${field.group}`;
  $('card-reason').textContent = field.reason;
  const facts = [['Field size',M.hectares(field.area_ha)],['Location',`${field.lat}, ${field.lon}`]];
  if (field.group==='visit') facts.splice(1,0,['Most under water',`${field.peak_flooded_ha.toFixed(field.area_ha<1?2:1)} ha`]);
  $('facts').replaceChildren(...facts.flatMap(([name,value])=>[element('dt',name),element('dd',value)]));
  $('open-maps').href = `https://www.google.com/maps/search/?api=1&query=${field.lat},${field.lon}`;
  $('copy-place').textContent = 'Copy location';
  $('film').replaceChildren(...field.passes.map((seen,index)=>{
    const button = element('button',undefined,seen.state), date = M.day(report.times[index]), words = M.seenText(seen);
    button.type = 'button';button.title = `${date}: ${words}`;button.setAttribute('aria-label',`${date}: ${words}`);
    button.append(element('i',undefined,'shot'),element('span',date));
    button.addEventListener('click',()=>{stop();go(index);});
    return button;
  }));
  fillFilm(field);
}

async function fillFilm(field) {
  await map.ready;
  for (const [index,button] of [...$('film').children].entries()) {
    const picture = await map.crop(field,index,slim()?120:64);
    if (field!==chosen) return;
    button.firstChild.replaceWith(picture);
  }
}

/* Results */
function show(body) {
  report = body;chosen = null;$('search').value = '';
  group = ['visit','cannot_tell','no_flood_seen'].find(key=>report.fields.some(field=>field.group===key));
  const {title,detail} = M.headline(report), left = report.skipped_items;
  $('period').textContent = M.period(report);$('headline').textContent = title;$('detail').textContent = detail;
  $('kind').textContent = report.sample?'Example. ':'';
  $('source').textContent = report.checked?`${report.title}, ${report.live?'live check':'past flood'}`:`Example: ${report.title}`;$('source').hidden = false;
  $('status').textContent = [report.live && M.liveStatus(report),M.modelNote(report),
    left && `${M.plural(left,'item')} in your file had no outline and ${left===1?'was':'were'} left out.`,
    report.checked && 'This result is not saved. Use Export to keep it.'].filter(Boolean).join(' ');
  $('status').hidden = !$('status').textContent;$('example-button').hidden = !report.checked;
  $('not-covered-key').hidden = !report.fields.some(field=>field.passes.some(seen=>seen.state==='not_covered'));
  $('ours-key').hidden = !report.only_model_km2.some(area=>area>0);
  $('notices').replaceChildren(...report.notices.map(text=>element('li',text)));
  $('results').hidden = $('time').hidden = false;$('card').hidden = true;$('export-button').disabled = false;
  $('when').textContent = 'Loading the map…';
  map.ready = map.load(report);
  showGroups();showList();
  map.show(map.fields,9,1.25,0);
  const best = report.live?report.times.length-1:busiest();
  map.ready.then(()=>{if (chosen || report!==body) return;if (still()) go(best); else replay(best);});
  showPlay();
}

async function fetchReport(options) {
  const response = await fetch('/api/flood',options), body = await response.json();
  if (!response.ok) throw new Error(body.detail);
  return body;
}

async function loadExample() {
  try {show(await fetchReport());}
  catch (error) {
    $('period').textContent = 'The example flood could not be loaded.';
    $('detail').textContent = `${error instanceof TypeError?'Cannot reach WaterTrace. Check that it is still running.':error.message} You can still check your own fields.`;
  }
}

/* New check */
function openCheck(open) {
  if (open && chosen) home();
  $('check').hidden = !open;$('list-panel').hidden = open;
  $(open?'file':'check-button').focus();
}

function chooseInputs() {
  const file = source instanceof File ? source : null, past = $('when-past').checked;
  $('file-name').textContent = file?file.name:source?'15 example fields in Bihar':'Drop a KML or GeoJSON file';
  $('file-help').textContent = source?'Ready. Click to choose another file.':'or click to choose. Up to 300 fields.';
  $('drop').classList.toggle('ready',Boolean(source));
  $('dates').hidden = !past;$('start').required = $('end').required = past;
  if (past && source==='example' && !$('start').value && !$('end').value) [$('start').value,$('end').value] = EXAMPLE_DATES;
  $('problem').hidden = true;showSteps();
}

function showSteps(active, now={}, failed=false) {
  const names = Object.keys(STEPS), at = names.indexOf(active);
  const details = {fields:now.fields && M.plural(now.fields,'field'),search:now.passes && M.plural(now.passes,'pass','passes'),maps:now.total && `${now.files} of ${now.total}`,model:now.images && `${now.done} of ${M.plural(now.images,'radar image')}`};
  $('steps').replaceChildren(...names.map((name,index)=>{
    const item = element('li'), state = index<at?'done':index>at || at<0?'wait':failed?'failed':'active';
    item.dataset.state = state;
    if (state==='active') item.setAttribute('aria-current','step');
    item.append(element('i'),element('span',STEPS[name]),element('em',state==='failed'?'Stopped here':state==='wait'?'':details[name] || ''));
    if (state==='active' && name==='maps' && now.total) {
      const bar = element('progress');bar.max = now.total;bar.value = now.files;bar.setAttribute('aria-label',STEPS.maps);item.append(bar);
    }
    return item;
  }));
}

function setRunning(running) {
  $('inputs').disabled = $('run').disabled = running;$('running').hidden = !running;
  $('check-label').textContent = running?'Checking…':'New check';
}

function problem(text) {$('problem').textContent = text;$('problem').hidden = false;}

async function runCheck(event) {
  event.preventDefault();
  if (request) return;
  if (!source) {problem('Choose your field file first, or use the 15 example fields.');$('file').focus();return;}
  const controller = request = new AbortController(), run = crypto.randomUUID(), form = new FormData(), started = Date.now();
  const example = source==='example', live = $('when-live').checked, date = ago => new Date(Date.now()-ago*864e5).toISOString().slice(0,10);
  let step = 'fields', now = {};
  $('problem').hidden = true;setRunning(true);showSteps(step);
  const tick = async () => {
    $('elapsed').textContent = `${Math.round((Date.now()-started)/1000)} s. Usually under a minute.`;
    const news = await fetch(`/api/flood/progress/${run}`,{signal:controller.signal}).then(response=>response.json()).catch(()=>({}));
    if (request===controller && news.step) {now = {...now,...news};step = news.step;showSteps(step,now);}
  };
  tick();
  const timer = setInterval(tick,1000);
  try {
    const file = example?await (await fetch('/static/example-fields.geojson')).blob():source;
    form.append('fields',file,'fields');form.append('start',live?date(LIVE_DAYS):$('start').value);form.append('end',live?date(0):$('end').value);
    const body = await fetchReport({method:'POST',body:form,signal:controller.signal,headers:{'X-WaterTrace-Run':run}});
    if (!$('check').hidden) openCheck(false);
    show({...body,live,checked:true,...(example && {sample:true,title:'Example fields in Bihar'})});
    showSteps();
  } catch (error) {
    if (controller.signal.aborted) showSteps();
    else {
      showSteps(step,now,true);
      problem(error instanceof TypeError?'Cannot reach WaterTrace, or the chosen file changed. Check that WaterTrace is still running and choose the file again.':error.message);
      if ($('check').hidden) openCheck(true);
      $('problem').scrollIntoView({block:'nearest'});
    }
  } finally {
    clearInterval(timer);request = null;setRunning(false);
  }
}

/* Export */
function openExport(open) {$('export-menu').hidden = !open;$('export-button').setAttribute('aria-expanded',String(open));}

function printSheet() {
  if (!report) return;
  const rows = report.fields.filter(field=>field.group!=='no_flood_seen'), others = report.fields.length-rows.length, table = element('table'), head = element('tr'), top = element('thead'), body = element('tbody');
  head.append(...['','Field','Why','Location','What you found'].map(text=>element('th',text)));
  body.append(...rows.map(field=>{
    const row = element('tr'), name = element('td');
    name.append(element('strong',field.id),element('div',M.hectares(field.area_ha)));
    row.append(element('td',field.rank),name,element('td',field.reason),element('td',`${field.lat}, ${field.lon}`),element('td'));
    return row;
  }));
  top.append(head);table.append(top,body);
  $('print-sheet').replaceChildren(element('h1','Fields to visit'),element('p',`${report.title}, ${M.period(report)}`),
    element('p',`${report.sample?'Example fields, not your own. ':''}A satellite cannot confirm crop damage or whether a road is passable.${others?` ${M.plural(others,'other field')} had no flood seen, which does not prove ${others===1?'it':'they'} stayed dry.`:''}`),
    table,...report.notices.map(text=>element('small',text)));
}

function downloadCsv() {
  const link = element('a'), url = URL.createObjectURL(new Blob([M.visitCsv(report)],{type:'text/csv'}));
  link.href = url;link.download = `watertrace-visits-${report.times.at(-1).slice(0,10)}.csv`;
  link.click();
  URL.revokeObjectURL(url);
}

/* Accuracy and Help open from the address, so the radar page can link to them */
function openReader() {
  for (const reader of document.querySelectorAll('.reader')) {
    if (`#${reader.id}`!==location.hash) reader.close();
    else if (!reader.open) {reader.showModal();reader.scrollTop = 0;}
  }
}

$('play').addEventListener('click',()=>playing?stop():replay());
$('zoom-in').addEventListener('click',()=>map.zoom(1.6));
$('zoom-out').addEventListener('click',()=>map.zoom(1/1.6));
$('fit').addEventListener('click',()=>home());
for (const [id,layer] of [['show-flood','flood'],['show-unknown','unknown']]) $(id).addEventListener('click',()=>{
  map.layers[layer] = !map.layers[layer];$(id).setAttribute('aria-pressed',String(map.layers[layer]));map.draw();
});
$('search').addEventListener('input',()=>{chosen = map.chosen = null;$('card').hidden = true;showNotes();showList();map.show(map.fields);});
$('card-close').addEventListener('click',()=>{const field = chosen;home();[...document.querySelectorAll('.row')].find(row=>row.field===field)?.focus();});
$('copy-place').addEventListener('click',async()=>{await navigator.clipboard.writeText(`${chosen.lat}, ${chosen.lon}`);$('copy-place').textContent = 'Copied';});
document.addEventListener('keydown',event=>{
  if (event.key!=='Escape' || document.querySelector('.reader[open]')) return;
  if (!$('export-menu').hidden) {openExport(false);$('export-button').focus();}
  else if (!$('check').hidden) openCheck(false);
  else if (chosen) $('card-close').click();
});
$('menu-button').addEventListener('click',()=>$('menu-button').setAttribute('aria-expanded',String($('menu-button').getAttribute('aria-expanded')!=='true')));
$('example-button').addEventListener('click',loadExample);
$('check-button').addEventListener('click',()=>openCheck($('check').hidden));
$('check-close').addEventListener('click',()=>openCheck(false));
$('check-form').addEventListener('submit',runCheck);
$('stop').addEventListener('click',()=>request?.abort());
$('file').addEventListener('change',()=>{if ($('file').files.length) source = $('file').files[0];chooseInputs();});
$('use-example').addEventListener('click',()=>{source = 'example';$('file').value = '';chooseInputs();});
for (const id of ['when-live','when-past']) $(id).addEventListener('change',chooseInputs);
for (const [type,over] of [['dragenter',true],['dragleave',false],['drop',false]]) $('file').addEventListener(type,()=>$('drop').classList.toggle('over',over));
$('export-button').addEventListener('click',()=>openExport($('export-menu').hidden));
$('print-button').addEventListener('click',()=>{openExport(false);window.print();});
$('csv-button').addEventListener('click',()=>{openExport(false);downloadCsv();});
window.addEventListener('beforeprint',printSheet);
document.addEventListener('pointerdown',event=>{
  if (!event.target.closest('.export')) openExport(false);
  if (!event.target.closest('#menu, #menu-button')) $('menu-button').setAttribute('aria-expanded','false');
});
for (const reader of document.querySelectorAll('.reader')) {
  reader.addEventListener('close',()=>{if (location.hash===`#${reader.id}`) history.replaceState(null,'',location.pathname);});
  reader.addEventListener('click',event=>{if (event.target===reader || event.target.closest('.close')) reader.close();});
}
for (const link of document.querySelectorAll('#menu a')) link.addEventListener('click',()=>$('menu-button').setAttribute('aria-expanded','false'));
window.addEventListener('hashchange',openReader);
new ResizeObserver(drawChart).observe($('chart'));
chooseInputs();openReader();
loadExample();
