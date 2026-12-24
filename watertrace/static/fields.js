'use strict';
const $ = id => document.getElementById(id);
const GROUPS = {visit:'Visit', cannot_tell:'Can’t tell — call or visit', no_flood_seen:'No flood seen'};
const day = time => new Date(time).toUTCString().slice(5,11).replace(/^0/,'');
const percent = share => `${Math.round(share*100)}%`;
let report, pass, selected = null;

function element(tag, text, className) {const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;}
function svg(tag, attrs) {const el=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const [key,value] of Object.entries(attrs))el.setAttribute(key,value);return el;}

function passNote(index) {
  if (!selected) return '';
  const {state,flooded_share:flooded} = selected.passes[index];
  return state==='unknown' ? 'can’t tell' : state==='flood' ? `${percent(flooded)} flooded` : 'no flood';
}

function draw() {
  const [width,height] = report.size, span = selected ? 90 : width;
  const [cx,cy] = selected ? selected.outline.reduce(([x,y],p)=>[x+p[0]/4,y+p[1]/4],[0,0]) : [width/2,height/2];
  const tall = selected ? span : height;
  $('map').setAttribute('viewBox',`${cx-span/2} ${cy-tall/2} ${span} ${tall}`);
  $('flood-layer').setAttribute('href',report.images.passes[pass]);
  $('flood-layer').classList.toggle('hidden-layer',!$('layer-toggle').checked);
  $('plots').replaceChildren(...report.fields.flatMap(field => {
    const active = field===selected;
    const shape = svg('polygon',{points:field.outline.join(' '),class:`plot ${field.group}${active?' active':''}`});
    if (selected) return [shape];
    const [x,y] = field.outline[0], pin = svg('g',{class:`pin ${field.group}`}), text = svg('text',{x:x+5,y:y+5});
    text.textContent = field.rank;
    pin.append(svg('circle',{cx:x+5,cy:y+5,r:19}),text);
    pin.addEventListener('click',()=>select(field));
    return [shape,pin];
  }));
  document.querySelectorAll('#passes button').forEach((button,index)=>{
    button.setAttribute('aria-pressed',String(index===pass));
    button.lastChild.textContent = passNote(index);
  });
  document.querySelectorAll('#list button').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.id===selected?.id)));
  $('reset').hidden = !selected;
  $('detail-title').textContent = selected ? `${selected.rank}. ${selected.id}` : 'All sample plots';
  $('detail-reason').textContent = selected ? selected.reason : 'Choose a plot to zoom in and see each satellite pass.';
  $('detail-place').textContent = selected ? `Centre: ${selected.lat}, ${selected.lon}` : '';
}

function select(field) {
  selected = field;
  if (field) {
    // Open on the pass that explains the ranking, not one where the water has gone.
    const shares = field.passes.map(p=>p.flooded_share);
    if (field.group==='visit') pass = shares.lastIndexOf(Math.max(...shares));
  }
  draw();
  if (field && matchMedia('(max-width:960px)').matches) $('map-section').scrollIntoView();
}

function list() {
  for (const [group,title] of Object.entries(GROUPS)) {
    const fields = report.fields.filter(field=>field.group===group);
    const section = element('details',undefined,`field-group ${group}`);
    section.open = group!=='no_flood_seen';
    section.append(element('summary',`${title} (${fields.length})`));
    for (const field of fields) {
      const button = element('button',undefined,'field-row'), copy = element('span');
      button.type = 'button';button.dataset.id = field.id;
      copy.append(element('strong',field.id),element('small',field.reason));
      button.append(element('span',field.rank,`rank ${group}`),copy);
      button.addEventListener('click',()=>select(field));
      section.append(button);
    }
    $('list').append(section);
  }
}

async function start() {
  const response = await fetch('/api/flood');
  const body = await response.json();
  if (!response.ok) throw new Error(body.detail);
  report = body;pass = report.times.length-1;
  const [width,height] = report.size, last = report.times[pass];
  $('place').textContent = `${report.title} · ${report.times.length} satellite passes, ${day(report.times[0])} – ${day(last)} ${last.slice(0,4)}`;
  for (const id of ['photo','flood-layer']) {$(id).setAttribute('width',width);$(id).setAttribute('height',height);}
  $('photo').setAttribute('href',report.images.photo);
  report.times.forEach((time,index)=>{
    const button = element('button');
    button.type = 'button';button.append(element('strong',day(time)),element('small',''));
    button.addEventListener('click',()=>{pass=index;draw();});
    $('passes').append(button);
  });
  report.notices.forEach(text=>$('notices').append(element('li',text)));
  list();draw();
  $('content').hidden = false;
}

$('layer-toggle').addEventListener('change',draw);
$('reset').addEventListener('click',()=>select(null));
start().catch(error=>{$('place').textContent='No flood case to show.';$('message').textContent=error.message;$('message').hidden=false;});
