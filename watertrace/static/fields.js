'use strict';
const $ = id => document.getElementById(id);
const M = window.WaterTraceModel;
const GROUPS = {visit:'Visit', cannot_tell:'Can’t tell — call or visit', no_flood_seen:'No flood seen'};
const day = time => new Date(time).toUTCString().slice(5,11).replace(/^0/,'');
const percent = share => `${Math.round(share*100)}%`;
const plural = (count, one, many=`${one}s`) => `${count} ${count===1?one:many}`;
let report, pass, selected = null, request = null;

function element(tag, text, className) {const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;}
function svg(tag, attrs) {const el=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const [key,value] of Object.entries(attrs))el.setAttribute(key,value);return el;}

function passNote(index) {
  if (!selected) return `${report.fields.filter(field=>field.passes[index].state==='flood').length} flooded`;
  const {state,flooded_share:flooded} = selected.passes[index];
  return state==='flood' ? `${percent(flooded)} flooded` : {unknown:'can’t tell',not_covered:'not covered'}[state] || 'no flood';
}

function view() {
  const [width,height] = report.size;
  if (!selected) return [0,0,width,height];
  const points = selected.rings.flat(), xs = points.map(p=>p[0]), ys = points.map(p=>p[1]);
  const [left,right,top,bottom] = [Math.min(...xs),Math.max(...xs),Math.min(...ys),Math.max(...ys)];
  const span = Math.max(80,2*(right-left),2*(bottom-top));
  return [(left+right-span)/2,(top+bottom-span)/2,span,span];
}

function draw() {
  const [x,y,width,height] = view(), box = $('map').getBoundingClientRect();
  const unit = Math.max(width/(box.width||width),height/(box.height||height)); // Map units per screen pixel keeps pins one size.
  $('map').setAttribute('viewBox',[x,y,width,height].join(' '));
  $('flood-layer').setAttribute('href',report.images.passes[pass]);
  $('flood-layer').classList.toggle('hidden-layer',!$('layer-toggle').checked);
  const outlines = [], pins = [];
  for (const field of [...report.fields].reverse()) { // Highest rank last, so it is drawn on top.
    const shape = svg('path',{d:field.rings.map(ring=>`M${ring.join('L')}Z`).join(''),'fill-rule':'evenodd',class:`plot ${field.group}${field===selected?' active':''}`});
    shape.addEventListener('click',()=>select(field));
    outlines.push(shape);
    if (selected || (field.group==='no_flood_seen' && report.fields.length>40)) continue;
    const [px,py] = field.rings[0][0], pin = svg('g',{class:`pin ${field.group}`,transform:`translate(${px} ${py}) scale(${unit})`}), text = svg('text',{});
    text.textContent = field.rank;
    pin.append(svg('circle',{r:12}),text);
    pin.addEventListener('click',()=>select(field));
    pins.push(pin);
  }
  $('plots').replaceChildren(...outlines,...pins);
  document.querySelectorAll('#passes button').forEach((button,index)=>{
    button.setAttribute('aria-pressed',String(index===pass));
    button.lastChild.textContent = passNote(index);
    if (index===pass) $('passes').scrollLeft = button.offsetLeft-($('passes').clientWidth-button.offsetWidth)/2;
  });
  document.querySelectorAll('#list button').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.id===selected?.id)));
  $('reset').hidden = !selected;
  $('detail-title').textContent = selected ? `${selected.rank}. ${selected.id}` : `All ${plural(report.fields.length,'field')}`;
  $('detail-reason').textContent = selected ? selected.reason : 'Choose a field to zoom in and see each satellite pass.';
  $('detail-place').hidden = !selected;
  if (selected) {
    $('detail-location').textContent = `Location: ${selected.lat}, ${selected.lon}`;
    $('maps-link').href = `https://www.google.com/maps/search/?api=1&query=${selected.lat},${selected.lon}`;
  }
}

function select(field) {
  selected = field;
  if (field) {
    // Open on the pass that explains the ranking, not one where the water has gone.
    const shares = field.passes.map(p=>p.flooded_share);
    if (field.group==='visit') pass = shares.lastIndexOf(Math.max(...shares));
    else if (field.flood_distance_m!=null) pass = field.flood_distance_pass;
  }
  draw();
  if (field && matchMedia('(max-width:960px)').matches) $('map-section').scrollIntoView();
}

const hectares = (value,field) => value.toFixed(field.area_ha<1?2:1);  // As in the reason text.
function facts(field) {
  const total = plural(field.passes.filter(p=>p.state!=='not_covered').length,'pass','passes');
  if (field.group==='visit') return `Flooded on ${field.passes_flooded} of ${total} · up to ${hectares(field.peak_flooded_ha,field)} of ${hectares(field.area_ha,field)}\u00a0ha`;
  const metres = field.flood_distance_m, size = `${hectares(field.area_ha,field)}\u00a0ha`;
  if (metres===0) return `Flood water reached its edge · ${size}`;
  if (metres) return `Flood water about ${metres<1000?`${metres}\u00a0m`:`${(metres/1000).toFixed(1)}\u00a0km`} away · ${size}`;
  return field.group==='cannot_tell' ? field.reason : `No flood water on ${total} · ${hectares(field.area_ha,field)} ha`;
}

function list() {
  $('list').replaceChildren(...Object.entries(GROUPS).map(([group,title]) => {
    const fields = report.fields.filter(field=>field.group===group);
    const section = element('details',undefined,`field-group ${group}`);
    section.open = group!=='no_flood_seen' || fields.length===report.fields.length;
    section.append(element('summary',`${title} (${fields.length})`));
    if (!fields.length) section.append(element('p','None.','empty'));
    for (const field of fields) {
      const button = element('button',undefined,'field-row'), copy = element('span',undefined,'field-copy'), strip = element('span',undefined,'pass-strip');
      button.type = 'button';button.dataset.id = field.id;
      strip.setAttribute('aria-hidden','true');
      strip.append(...field.passes.map(p=>element('i',undefined,p.state)));
      copy.append(element('strong',field.id),element('small',facts(field)),strip);
      button.append(element('span',field.rank,`rank ${group}`),copy);
      button.addEventListener('click',()=>select(field));
      section.append(button);
    }
    return section;
  }));
}

function period() {
  const first = report.times[0], last = report.times.at(-1);
  return `${plural(report.times.length,'satellite pass','satellite passes')}, ${day(first)}${first.slice(0,4)===last.slice(0,4)?'':` ${first.slice(0,4)}`} – ${day(last)} ${last.slice(0,4)}`;
}

function printSheet() {
  const rows = report.fields.filter(field=>field.group!=='no_flood_seen'), others = report.fields.length-rows.length, table = element('table'), head = element('tr'), body = element('tbody');
  head.append(...['','Field','Why','Location','What you found'].map(text=>element('th',text)));
  body.append(...rows.map(field=>{
    const row = element('tr'), name = element('td');
    name.append(element('strong',field.id),element('div',`${hectares(field.area_ha,field)} ha`));
    row.append(element('td',field.rank),name,element('td',field.reason),element('td',`${field.lat}, ${field.lon}`),element('td'));
    return row;
  }));
  const top = element('thead');top.append(head);table.append(top,body);
  $('print-sheet').replaceChildren(element('h1','Fields to visit'),element('p',`${report.title} · ${period()}`),
    element('p',`${report.sample?'Made-up sample plots, not real farms. ':''}A satellite cannot confirm crop damage or whether a road is passable.${others?` ${plural(others,'other field')} had no flood seen, which does not prove ${others===1?'it':'they'} stayed dry.`:''}`),
    table,...report.notices.map(text=>element('small',text)));
}

function show(body) {
  report = body;selected = null;
  // Open on the pass with the most flooded fields; the last one is often dry again.
  const flooded = report.times.map((_,index)=>report.fields.filter(field=>field.passes[index].state==='flood').length);
  pass = flooded.lastIndexOf(Math.max(...flooded));
  const [width,height] = report.size, left = report.skipped_items, partial = report.fields.some(field=>field.passes.some(p=>p.state==='not_covered'));
  $('place').textContent = `${report.title} · ${period()}`;
  $('note-title').textContent = report.sample ? 'These are made-up sample plots, not real farms.' : 'This result is not saved. Print or download the list to keep it.';
  $('note-text').textContent = report.sample ? 'The flood data is real.' : [
    left && `${plural(left,'item')} in your file had no outline and ${left===1?'was':'were'} left out.`,
    partial && 'Some passes covered only part of the area; each field counts only the passes that covered it.'].filter(Boolean).join(' ');
  for (const id of ['photo','flood-layer']) {$(id).setAttribute('width',width);$(id).setAttribute('height',height);}
  $('not-covered-key').hidden = !partial;
  $('photo').classList.toggle('hidden-layer',!report.images.photo);
  if (report.images.photo) $('photo').setAttribute('href',report.images.photo);
  $('photo-caption').textContent = report.photo_date ? `Background photo: Sentinel-2, ${day(report.photo_date)} ${report.photo_date.slice(0,4)}. It stays the same when you change the pass.` : 'No clear satellite photo was found for these dates.';
  $('passes').replaceChildren(...report.times.map((time,index)=>{
    const button = element('button');
    button.type = 'button';button.append(element('strong',day(time)),element('small',''));
    button.addEventListener('click',()=>{pass=index;draw();});
    return button;
  }));
  $('notices').replaceChildren(...report.notices.map(text=>element('li',text)));
  $('message').hidden = true;$('content').hidden = false;
  $('print-button').disabled = $('csv-button').disabled = false;
  $('sample-button').hidden = report.sample;
  list();printSheet();draw();
}

async function fetchReport(options) {
  const response = await fetch('/api/flood',options), body = await response.json();
  if (!response.ok) throw new Error(body.detail);
  return body;
}

function loadSample() {
  return fetchReport().then(show).catch(error=>{
    $('place').textContent = 'The sample flood is not installed. You can still rank your own fields.';
    $('message').textContent = error.message;$('message').hidden = false;
  });
}

function stopRequest() {request?.abort();request = null;}

async function rankOwnFields(event) {
  event.preventDefault();
  if (request) return;
  const controller = request = new AbortController(), form = new FormData(), started = Date.now();
  form.append('fields',$('own-file').files[0]);form.append('start',$('own-start').value);form.append('end',$('own-end').value);
  $('own-error').hidden = true;$('own-submit').disabled = true;
  const tick = () => {$('own-progress').textContent = `Downloading flood maps from Copernicus… ${Math.round((Date.now()-started)/1000)} s. This usually takes under a minute.`;};
  tick();
  const timer = setInterval(tick,1000);
  try {
    const body = await fetchReport({method:'POST',body:form,signal:controller.signal});
    show(body);
    $('own-dialog').close();
  } catch (error) {
    if (controller.signal.aborted) return;
    $('own-error').textContent = error instanceof TypeError ? 'Cannot reach WaterTrace. Check that it is still running.' : error.message;
    $('own-error').hidden = false;
  } finally {
    clearInterval(timer);
    if (request===controller || !request) {request = null;$('own-progress').textContent = '';$('own-submit').disabled = false;}
  }
}

function downloadCsv() {
  const link = element('a'), url = URL.createObjectURL(new Blob([M.visitCsv(report)],{type:'text/csv'}));
  link.href = url;link.download = `watertrace-visits-${report.times.at(-1).slice(0,10)}.csv`;
  link.click();
  URL.revokeObjectURL(url);
}

$('layer-toggle').addEventListener('change',draw);
$('reset').addEventListener('click',()=>select(null));
$('own-button').addEventListener('click',()=>$('own-dialog').showModal());
$('own-close').addEventListener('click',()=>$('own-dialog').close());
$('own-dialog').addEventListener('close',stopRequest);
$('own-form').addEventListener('submit',rankOwnFields);
$('print-button').addEventListener('click',()=>window.print());
$('csv-button').addEventListener('click',downloadCsv);
$('sample-button').addEventListener('click',loadSample);
window.addEventListener('resize',()=>{if(report)draw();});
loadSample();
