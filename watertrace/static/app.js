'use strict';
const $ = id => document.getElementById(id);
const M = window.WaterTraceModel;
const state = {report:null,acceptedInputs:null,pendingReview:null,example:null,lab:null,upload:null,zones:null,reviews:Object.create(null),reviewsDirty:false,selected:null,filter:'all',controller:null,drawing:false,points:[]};
const number = value => new Intl.NumberFormat('en',{maximumFractionDigits:1}).format(value);
const percent = value => `${Math.round(value*100)}%`;
const metricPercent = value => value===null?'N/A':`${(value*100).toFixed(1)}%`;
function element(tag, text, className) {const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(className)el.className=className;return el;}
function svgElement(tag,attrs) {const el=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const [key,value]of Object.entries(attrs))el.setAttribute(key,String(value));return el;}
function message(text) {$('message').textContent=text;$('message').hidden=!text;}
function busy(active) {
  $('busy').hidden=!active;
  $('next-zone').disabled=active||!state.report||M.reviewPlan(state.report,state.reviews).pending===0;
  $('start-upload').disabled=active;
  $('try-practice').disabled=active;$('detector-select').disabled=active;
  $('try-example').disabled=active||![...document.querySelectorAll('.example')].some(b=>b.dataset.available==='true');
  $('main-content').setAttribute('aria-busy',String(active));
  document.querySelectorAll('.example,.lab-card,#upload-button,#export-button,#geojson-export-button,#restore-button,#draw-button,#import-button').forEach(el=>el.disabled=active || (['export-button','geojson-export-button','restore-button','draw-button','import-button'].includes(el.id)&&!state.report));
  $('draw-button').disabled=active || !!state.lab || !state.report || state.report.source.crs!=='EPSG:4326';
  $('import-button').disabled=active || !!state.lab || !state.report;
}
function clearReport() {
  state.report=null;state.acceptedInputs=null;state.selected=null;state.reviews=Object.create(null);state.reviewsDirty=false;state.filter='all';
  $('lab-result').hidden=true;$('lab-legend').hidden=true;$('normal-legend').hidden=false;
  $('change-legend').hidden=true;
  $('analysis-content').hidden=true;$('getting-started').hidden=false;
  $('session-state').textContent='No image loaded';$('review-progress').textContent='No zones to review';
  ['water-value','unknown-value','coverage-value','date-value'].forEach(id=>$(id).textContent='—');
  $('map-stack').hidden=true;$('map-placeholder').hidden=false;$('zone-detail').hidden=true;
  $('comparison-controls').hidden=true;$('comparison-earlier').hidden=true;
  $('zone-list').replaceChildren(element('p','Analysis in progress…','empty'));$('trace').replaceChildren();$('timeline').replaceChildren();
  $('zone-count').textContent='00';$('source-caption').textContent='Awaiting analysis';$('scene-title').textContent='Inspecting observation';
  $('scene-tag').textContent='NO RESULT';$('region-code').textContent='';$('engine').textContent='No accepted analysis';
  $('map-caption').textContent='No conclusion until analysis completes.';$('coordinate-label').textContent='';
}
async function fetchJSON(url, options={}) {
  const response=await fetch(url,{...options,cache:'no-store'});
  const body=await response.json().catch(()=>null);
  if(!response.ok)throw new Error(typeof body?.detail==='string'?body.detail:'The service could not complete this request.');
  if(!body)throw new Error('The service returned an unreadable response.');
  return body;
}
async function analyze() {
  if(state.controller)return;
  captureReviewDraft();
  const previous=state.report?{report:state.report,inputs:state.acceptedInputs,reviews:state.reviews,
    reviewsDirty:state.reviewsDirty,selected:state.selected,filter:state.filter,view:$('view-select').value}:null;
  const inputs={example:state.example,lab:state.lab,upload:state.upload,zones:state.zones,detector:$('detector-select').value};
  const query=`?detector=${encodeURIComponent(inputs.detector)}`;
  state.pendingReview=previous;
  stopDrawing();message('');clearReport();busy(true);
  const controller=new AbortController();state.controller=controller;
  let timedOut=false,rendering=false;
  const timer=setTimeout(()=>{timedOut=true;controller.abort();},90000);
  try {
    let result;
    if(state.lab){
      result=await fetchJSON(`/api/lab/${encodeURIComponent(state.lab)}/run${query}`,{method:'POST',signal:controller.signal});
    }else if(state.example){
      result=await fetchJSON(`/api/examples/${encodeURIComponent(state.example)}/analyze${query}`,{method:'POST',signal:controller.signal,headers:{'Content-Type':'application/json'},body:state.zones?JSON.stringify(state.zones):''});
    }else{
      const form=new FormData();
      form.append('current',state.upload.current);form.append('observed_on',state.upload.date);form.append('detector',inputs.detector);
      if(state.upload.reference){form.append('reference',state.upload.reference);form.append('reference_on',state.upload.referenceDate);form.append('same_orbit',String(state.upload.sameOrbit));}
      if(state.zones)form.append('zones',JSON.stringify(state.zones));
      result=await fetchJSON('/api/analyze',{method:'POST',body:form,signal:controller.signal});
    }
    if(controller.signal.aborted)throw new Error('Request stopped before acceptance.');
    if(state.lab&&result.kind==='rejection_check'){
      renderLab(result.lab,result.observed_rejection);$('scene-title').textContent='Input rejected — no map produced';
      $('scene-tag').textContent='SYNTHETIC TEST';$('region-code').textContent='EVIDENCE LAB';$('source-caption').textContent='Rejected test input';
      $('zone-list').replaceChildren(element('p','No inspection queue: unsupported input was rejected.','empty'));
      $('map-caption').textContent='Synthetic rejection exercise. No measured scene summary or field conclusion is available.';
      return;
    }
    state.report=M.validateResult(result);state.selected=M.reviewPlan(result).next_zone_id;rendering=true;render();state.acceptedInputs=inputs;
  }catch(error){
    const reason=controller.signal.aborted?(timedOut?'Analysis timed out. The server may still finish.':'Stopped waiting. The server may still finish.'):rendering?'The response could not be displayed.':error instanceof TypeError?'Cannot reach the local service. Start WaterTrace and retry.':error.message;
    clearReport();
    if(previous){
      Object.assign(state,previous.inputs,{report:previous.report,acceptedInputs:previous.inputs,reviews:previous.reviews,
        reviewsDirty:previous.reviewsDirty,selected:previous.selected,filter:previous.filter});
      if(previous.inputs?.detector)$('detector-select').value=previous.inputs.detector;
      document.querySelectorAll('.example').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.exampleId===state.example)));
      render();
      if(state.report.images[previous.view]){$('view-select').value=previous.view;renderView();}
      $('scene-tag').textContent='PREVIOUS RESULT';
      message(`${reason} The new result was not accepted. Previous observation and session notes restored; export them before leaving.`);
    }else{
      $('scene-title').textContent='No accepted analysis';$('source-caption').textContent='No result';
      $('zone-list').replaceChildren(element('p','No result. Retry an example or upload.','empty'));
      message(reason);
    }
  }finally{clearTimeout(timer);state.controller=null;state.pendingReview=null;busy(false);}
}
function render() {
  const r=state.report;
  $('analysis-content').hidden=false;$('getting-started').hidden=true;
  const explanation=M.sceneExplanation(r);
  $('result-title').textContent=explanation.title;$('result-explanation').textContent=explanation.detail;
  $('boundary-notice').textContent=`Review boundaries: ${r.zone_basis}. Zone areas may overlap; do not add them as unique affected land.`;
  $('water-value').textContent=M.areaLabel(r.summary.water_observed_ha);$('unknown-value').textContent=M.areaLabel(r.summary.uncertain_ha);
  $('coverage-value').textContent=percent(r.summary.assessed_fraction);$('date-value').textContent=r.source.observed_on||'Not supplied';
  $('source-caption').textContent=r.context?'Historical · Sentinel-1':'User-supplied acquisition';$('scene-title').textContent=r.name;
  $('scene-tag').textContent=r.context?'HISTORICAL':'UPLOADED';$('region-code').textContent=(state.example||'YOUR STUDY AREA').toUpperCase();
  if(r.lab){$('scene-tag').textContent=r.lab.kind==='synthetic'?'SYNTHETIC TEST':'REFERENCE REPLAY';$('source-caption').textContent=r.lab.kind==='synthetic'?'Synthetic test date':'Historical · evaluation replay';$('region-code').textContent='EVIDENCE LAB';renderLab(r.lab);}
  $('coordinate-label').textContent=`Latitude ${r.source.bounds[1].toFixed(3)}° to ${r.source.bounds[3].toFixed(3)}° · ${r.source.crs}`;
  $('map-placeholder').hidden=true;$('map-stack').hidden=false;
  $('satellite').width=r.source.width;$('satellite').height=r.source.height;
  $('map-stack').style.setProperty('--map-ratio',r.source.width/r.source.height);
  for(const option of $('view-select').options)option.disabled=!r.images[option.value];
  // Start with the actual inference input, not optional optical context.
  $('view-select').value='radar';
  $('zone-svg').setAttribute('viewBox',`0 0 ${r.source.width} ${r.source.height}`);$('zone-svg').setAttribute('preserveAspectRatio','none');
  $('zone-count').textContent=String(r.zones.length).padStart(2,'0');
  renderView();renderZones();renderDetail();renderTimeline();
  $('trace').replaceChildren(...r.trace.map(step=>{const item=element('li');const body=element('div');body.append(element('strong',step.action.replaceAll('_',' ')),document.createTextNode(step.outcome));item.append(body);return item;}));
  $('engine').textContent=`OpenCV ${r.engine.opencv} · ${r.elapsed_ms} ms · ${r.engine.policy}`;
}
function renderView() {
  if(!state.report)return;
  const r=state.report,view=$('view-select').value;
  const layerNames={optical:'optical context',earlier:'earlier VV radar',radar:'current VV radar',change:'paired change evidence',errors:'evaluation error map',reference_labels:'independent reference labels'};
  $('satellite').src=r.images[view];$('satellite').alt=`${r.name} — ${layerNames[view]}`;
  $('evidence').src=view==='earlier'?r.images.earlier_evidence:r.images.evidence;
  const evaluationView=['errors','reference_labels'].includes(view);
  const canCompare=view==='radar'&&Boolean(r.images.earlier&&r.reference);
  const comparing=canCompare&&$('comparison-toggle').checked;
  $('comparison-controls').hidden=!canCompare;
  $('comparison-position').disabled=!comparing;
  $('comparison-earlier').hidden=!comparing;
  if(comparing){
    const raw=Number($('comparison-position').value),position=Number.isFinite(raw)?Math.max(0,Math.min(100,raw)):50;
    $('comparison-earlier').src=r.images.earlier;
    $('comparison-earlier').style.clipPath=`inset(0 ${100-position}% 0 0)`;
    $('comparison-position').setAttribute('aria-valuetext',`${position}% earlier radar revealed`);
  }
  const exclusiveView=evaluationView||view==='change'||comparing;
  $('evidence').hidden=exclusiveView||!$('evidence-toggle').checked;
  $('evidence-toggle').disabled=exclusiveView;
  $('lab-legend').hidden=view!=='errors';$('normal-legend').hidden=exclusiveView;
  $('change-legend').hidden=view!=='change';
  if(view==='change'){$('map-caption').textContent='Paired screening, not verified flood change: cyan = new-water candidate; blue = water at both dates (not continuous duration); orange = earlier water no longer detected (not proven recession); purple = current water without a baseline; light grey = no water detected at either date; dark = other unknown evidence. The queue describes current observations.';return;}
  if(comparing){$('map-caption').textContent=`Left: ${r.reference.observed_on}. Right: ${r.source.observed_on}. Matching grid, fixed −30 to 0 dB scale. Move the slider or use arrow keys. Water overlays are hidden; zones and the queue describe the current observation. Dark radar is not proof of water.`;return;}
  if(evaluationView){$('map-caption').textContent=(view==='errors'?'Evaluation only: blue = correct water, coral = false alarm, violet = missed water (including unknown predictions), grey = labeled no-water without a water prediction (including unknown), dark = unlabeled.':'Independent reference labels: blue = labeled water, grey = labeled no-water, dark = excluded NoData. Labels are not supplied to inference.')+' Selected exposed-test replay; not a new accuracy estimate.';return;}
  const note=view==='optical'?`Optical context: ${r.context.optical_date}; classification uses radar from ${r.source.observed_on}. Cloud cover is not screened in this preview.`:view==='earlier'?`Earlier radar: ${r.reference.observed_on}. The inspection queue still describes the current observation.`:'VV radar backscatter shown on a fixed −30 to 0 dB scale. Dark does not always mean water.';
  $('map-caption').textContent=note+(r.context?.optical_status==='unavailable'?' Optical context is unavailable; radar analysis is unaffected.':'')+' Zones: '+r.zone_basis+'.';
}
function rings(geometry){return geometry.type==='MultiPolygon'?geometry.coordinates.map(p=>p[0]):[geometry.coordinates[0]];}
function renderZones() {
  const r=state.report;if(!r)return;
  renderReviewProgress();
  document.querySelectorAll('[data-filter]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.filter===state.filter)));
  const plan=M.reviewPlan(r,state.reviews),byId=new Map(r.zones.map(z=>[z.id,z]));
  const filtered=plan.ordered_zones.map(row=>byId.get(row.zone_id)).filter(z=>state.filter==='all'||z.status===state.filter);
  $('zone-list').replaceChildren(...filtered.map(zone=>{
    const button=element('button',undefined,'zone-card');button.dataset.status=zone.status;button.setAttribute('aria-pressed',String(zone.id===state.selected));
    const title=element('div',undefined,'zone-line');title.append(element('span',zone.name),element('span',M.statuses[zone.status],'status-label'));
    const bar=svgElement('svg',{viewBox:'0 0 100 4',preserveAspectRatio:'none',height:4,width:'100%','aria-hidden':'true',class:'zone-bar'});
    bar.append(svgElement('rect',{x:0,y:0,width:100,height:4,fill:'#2c312e'}),svgElement('rect',{x:0,y:0,width:zone.water_fraction*100,height:4,fill:'#74c3ea'}),svgElement('rect',{x:zone.water_fraction*100,y:0,width:(1-zone.coverage)*100,height:4,fill:'#e2b75a'}));
    const annotation=state.reviews[zone.id];
    const reviewLabel=annotation?(annotation.outcome==='unreviewed'?(annotation.note.trim()?' · note only':' · not reviewed'):' · reviewer decision'):'';
    button.append(title,bar,element('small',`${M.areaLabel(zone.water_observed_ha)} ha water · ${percent(1-zone.coverage)} uncertain${reviewLabel}`));
    button.addEventListener('click',()=>selectZone(zone.id));return button;
  }));
  if(!filtered.length)$('zone-list').append(element('p','No zones in this queue.','empty'));
  const svg=$('zone-svg');svg.replaceChildren();
  svg.style.setProperty('--zone-label-size',`${r.source.width*11/512}px`);
  svg.style.setProperty('--zone-label-stroke',`${r.source.width*3/512}px`);
  if($('zones-toggle').checked)for(const [index,zone]of r.zones.entries()){
    for(const ring of rings(zone.pixel_geometry)){
      const poly=svgElement('polygon',{points:ring.map(p=>p.join(',')).join(' '),tabindex:0,role:'button','aria-label':`${zone.name}: ${M.statuses[zone.status]}`,class:zone.id===state.selected?'selected':''});
      poly.addEventListener('click',e=>{if(!state.drawing){e.stopPropagation();selectZone(zone.id);}});
      poly.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();selectZone(zone.id);}});svg.append(poly);
      const coords=ring.slice(0,-1),x=coords.reduce((s,p)=>s+p[0],0)/coords.length,y=coords.reduce((s,p)=>s+p[1],0)/coords.length;
      const label=svgElement('text',{x,y,'text-anchor':'middle'});label.textContent=zone.id.startsWith('sector-')?zone.id.slice(7).padStart(2,'0'):String(index+1).padStart(2,'0');svg.append(label);
    }
  }
  if(state.points.length)svg.append(svgElement('polygon',{points:state.points.map(p=>p.join(',')).join(' '),class:'draft'}));
}
function renderReviewProgress(){
  if(!state.report)return;
  const zones=state.report.zones;
  const reviewed=zones.filter(z=>state.reviews[z.id]&&state.reviews[z.id].outcome!=='unreviewed').length;
  const progress=`${reviewed} / ${zones.length} zones with reviewer decisions · not verified findings`;
  const session=state.reviewsDirty?'Unexported notes · export before leaving':'No unsaved notes';
  if($('review-progress').textContent!==progress)$('review-progress').textContent=progress;
  if($('session-state').textContent!==session)$('session-state').textContent=session;
  const plan=M.reviewPlan(state.report,state.reviews),next=plan.ordered_zones.find(z=>!z.reviewed);
  $('next-zone').disabled=!!state.controller||!next;
  $('next-action-title').textContent=next?next.title:'Every zone has a reviewer decision';
  $('next-action-copy').textContent=next?next.next_step:'Export your review and verify the downloaded file. Reviewer decisions remain unverified annotations.';
}
function captureReviewDraft(){
  if(!state.report || state.selected==null)return;
  const outcome=$('review-outcome').value,note=$('review-note').value.slice(0,1000);
  if(M.reviewChanged(state.reviews[state.selected],outcome,note)){
    state.reviews[state.selected]={outcome,note,recorded_at:new Date().toISOString()};state.reviewsDirty=true;
  }
  renderReviewProgress();
}
function confirmReviewReplacement(action='analysis'){
  if(state.controller)return false;
  captureReviewDraft();
  return !state.reviewsDirty || window.confirm(action==='notes'?'Replace unexported session notes with this file? Cancel to export them first.':
    'A completed analysis or lab check will clear unexported notes. If the request fails or is cancelled, the previous review will be restored. Cancel to export first. Continue?');
}
window.addEventListener('beforeunload',event=>{
  captureReviewDraft();if(state.reviewsDirty||state.pendingReview?.reviewsDirty){event.preventDefault();event.returnValue='';}
});
function selectZone(id){captureReviewDraft();state.selected=id;renderZones();renderDetail();$('zone-detail').scrollIntoView?.({behavior:'auto',block:'nearest'});$('zone-detail').focus?.({preventScroll:true});}
function setQueueFilter(filter){
  if(!state.report||state.controller||!['all','inspect_water','resolve_uncertainty'].includes(filter))return;
  captureReviewDraft();state.filter=filter;
  const matching=state.report.zones.filter(z=>filter==='all'||z.status===filter);
  if(!matching.some(z=>z.id===state.selected)){
    const ids=new Set(matching.map(z=>z.id));
    state.selected=M.reviewPlan(state.report,state.reviews).ordered_zones.find(z=>ids.has(z.zone_id))?.zone_id??null;
  }
  renderZones();renderDetail();
}
function renderDetail(){
  const r=state.report,z=r?.zones.find(z=>z.id===state.selected);$('zone-detail').hidden=!z;if(!z)return;
  $('detail-title').textContent=z.name;$('detail-reason').textContent=z.reasons.join(' ');
  $('decision-gate').hidden=!z.decision;
  if(z.decision){$('decision-level').textContent=z.decision.level.replaceAll('_',' ').toUpperCase();$('decision-next').textContent=z.decision.next_step;$('decision-reasons').textContent=z.decision.reasons.join(' ');}
  const stats=[[M.areaLabel(z.area_ha)+' ha','Scene overlap'],[M.areaLabel(z.water_observed_ha)+' ha','Water-like evidence'],[percent(1-z.coverage),'Uncertain within overlap']];
  if(z.spatial_support)stats.push([z.spatial_support.scene_clipped?'Partial':'Within image','Boundary coverage (not pixel quality)']);
  if(z.new_water_candidate_ha!==null)stats.push([M.areaLabel(z.new_water_candidate_ha)+' ha','New water candidate'],[M.areaLabel(z.repeat_water_observed_ha)+' ha','Water at both observations']);
  const temporal=z.temporal_support;
  if(temporal)stats.push([temporal.observed_water_baseline_complete===false&&temporal.water_without_baseline_ha===0?'<0.001 ha':M.areaLabel(temporal.water_without_baseline_ha)+' ha','Water without earlier baseline'],[percent(temporal.paired_assessed_fraction),'Assessable at both dates']);
  $('detail-temporal').hidden=!temporal;
  $('detail-temporal').textContent=temporal ? (temporal.observed_water_baseline_complete===false
    ? 'Earlier evidence is missing for some current water. Zero new-water candidates does not mean no new flooding. Rounded areas or percentages may hide small gaps.'
    : 'Paired support measures pixels assessable at both dates, not just current-image coverage. Two observations do not establish flood onset or continuous conditions.') : '';
  $('zone-stats').replaceChildren(...stats.map(([value,label])=>{const item=element('span');item.append(element('strong',value),document.createTextNode(label));return item;}));
  const review=state.reviews[z.id];$('review-outcome').value=review?.outcome||'unreviewed';$('review-note').value=review?.note||'';
}
function renderTimeline(){
  const r=state.report,items=[];
  if(r.reference)items.push([r.reference.observed_on,'Earlier radar observation',`Compared across a ${r.reference.interval_days}-day interval. Continuous conditions between dates are unknown.`]);
  else items.push(['NO EARLIER SCENE','Flood onset not established','A single observation cannot distinguish new flooding from permanent or intentionally present water.']);
  if(r.temporal_support)items.push(['PAIRED SUPPORT',`${percent(r.temporal_support.paired_assessed_fraction)} of scene assessable at both dates`,r.temporal_support.observed_water_baseline_complete===false?'Some current water has no usable earlier baseline. Zero new-water candidates does not rule out new flooding.':'Assessable at both dates is distinct from current-image coverage; unknown pixels at either date are excluded.']);
  items.push([r.source.observed_on||'DATE NOT SUPPLIED','Current radar observation',`Source digest ${r.source.sha256.slice(0,16)}… · ${r.source.width} × ${r.source.height} pixels`]);
  items.push(['HUMAN FOLLOW-UP','Confirm the local context','No field visit, alert or intervention is scheduled automatically.']);
  $('timeline').replaceChildren(...items.map(([date,title,note])=>{const item=element('div',undefined,'timeline-item');item.append(element('small',date),element('strong',title),document.createTextNode(note));return item;}));
}
function stopDrawing(){state.drawing=false;state.points=[];$('draw-controls').hidden=true;$('map-stack').classList.remove('draw-mode');if(state.report)renderZones();}
$('draw-button').addEventListener('click',()=>{state.drawing=true;state.points=[];$('draw-controls').hidden=false;$('map-stack').classList.add('draw-mode');message('Drawing replaces the illustrative grid on the first added zone. Existing session reviews are reset when zones change.');});
$('zone-svg').addEventListener('click',event=>{if(!state.drawing)return;const box=$('zone-svg').getBoundingClientRect();state.points.push([(event.clientX-box.left)/box.width*state.report.source.width,(event.clientY-box.top)/box.height*state.report.source.height]);renderZones();});
$('finish-draw').addEventListener('click',()=>{try{const features=state.zones?.features||[];if(features.length>=100)throw new Error('Use at most 100 review zones.');const feature=M.featureFromPoints(state.points,state.report.source,features.length+1,state.report.zones.map(z=>z.id));if(!confirmReviewReplacement())return;state.zones={type:'FeatureCollection',features:[...features,feature]};analyze();}catch(error){message(error.message);}});
$('cancel-draw').addEventListener('click',()=>{stopDrawing();message('');});
$('import-button').addEventListener('click',()=>$('geojson-file').click());
$('geojson-file').addEventListener('change',async event=>{const file=event.target.files[0],report=state.report;event.target.value='';if(!file)return;try{if(file.size>200000)throw new Error('Use a GeoJSON file under 200 KB.');const value=JSON.parse(await file.text());if(!value||value.type!=='FeatureCollection'||!Array.isArray(value.features))throw new Error('Import a GeoJSON FeatureCollection.');if(state.report!==report||state.controller)throw new Error('Observation changed while reading the file. Choose it again.');if(!confirmReviewReplacement())return;state.zones=value;await analyze();}catch(error){message(error.message);}});
$('save-review').addEventListener('click',()=>{
  if(!state.report||state.controller)return;
  captureReviewDraft();renderZones();
  if($('review-outcome').value==='unreviewed'){message('Note saved in this session. Choose a reviewer decision to continue; a note alone does not complete the review. Export before closing.');return;}
  const next=M.reviewPlan(state.report,state.reviews).next_zone_id;
  if(next!==null){state.filter='all';selectZone(next);message('Decision saved in this session. Showing the next zone without a reviewer decision. Export before closing.');}
  else message('Every zone has a reviewer decision. Export review & notes, then verify the downloaded file. This does not validate the findings.');
});
$('export-button').addEventListener('click',()=>{if(!state.report)return;captureReviewDraft();const value=M.reviewExport(state.report,state.reviews);const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}));const link=element('a');link.href=url;link.download=`watertrace-review-${state.report.source.sha256.slice(0,12)}.json`;link.click();state.reviewsDirty=false;renderReviewProgress();$('session-state').textContent='Export requested · verify your download';message('Export requested. Verify the downloaded file before leaving. Locations and human notes may be sensitive.');setTimeout(()=>URL.revokeObjectURL(url),1000);});
$('geojson-export-button').addEventListener('click',()=>{
  if(!state.report||state.controller)return;
  captureReviewDraft();
  const value=M.geojsonExport(state.report,state.reviews);
  const url=URL.createObjectURL(new Blob([JSON.stringify(value)],{type:'application/geo+json'}));
  const link=element('a');link.href=url;link.download=`watertrace-zones-${state.report.source.sha256.slice(0,12)}.geojson`;link.click();
  // A GIS handoff is not a restorable review backup. Keep the unsaved-note guard.
  message('GeoJSON requested for all review zones, including hidden queues. Boundaries are not water outlines; areas cover scene overlap only. Locations and notes may be sensitive. Use Export review for a restorable notes backup.');
  setTimeout(()=>URL.revokeObjectURL(url),1000);
});
$('restore-button').addEventListener('click',()=>$('review-file').click());
$('review-file').addEventListener('change',async event=>{
  const file=event.target.files[0],report=state.report;event.target.value='';if(!file||!report)return;
  try{
    if(file.size>2*1024*1024)throw new Error('Use a review export under 2 MiB.');
    const value=JSON.parse(await file.text());
    if(state.report!==report||state.controller)throw new Error('Observation changed while reading the file. Choose it again.');
    const reviews=M.restoreReviews(report,value);
    if(!confirmReviewReplacement('notes'))return;
    state.reviews=reviews;state.reviewsDirty=false;renderZones();renderDetail();
    message(`Restored ${Object.keys(reviews).length} human reviews locally. These are unverified annotations, not authenticated findings. Measurements are unchanged.`);
  }catch(error){message(error.message);}
});
$('detector-select').addEventListener('change',()=>{
  if(!state.report||state.controller)return;
  if(confirmReviewReplacement())return analyze();
  $('detector-select').value=state.acceptedInputs.detector;
});
$('view-select').addEventListener('change',renderView);$('evidence-toggle').addEventListener('change',renderView);$('zones-toggle').addEventListener('change',renderZones);
$('comparison-toggle').addEventListener('change',renderView);$('comparison-position').addEventListener('input',renderView);
$('next-zone').addEventListener('click',()=>{if(!state.report||state.controller)return;captureReviewDraft();const next=M.reviewPlan(state.report,state.reviews).next_zone_id;if(next!==null){state.filter='all';selectZone(next);}});
$('start-upload').addEventListener('click',()=>$('upload-dialog').showModal());
$('try-example').addEventListener('click',()=>[...document.querySelectorAll('.example')].find(b=>b.dataset.available==='true')?.click());
$('try-practice').addEventListener('click',()=>openLabCase('new-water'));
function openLabCase(id){
  if(state.controller||!confirmReviewReplacement())return;
  state.lab=id;state.example=null;state.upload=null;state.zones=null;
  $('lab-library').hidden=true;
  document.querySelectorAll('.example').forEach(b=>b.setAttribute('aria-pressed','false'));
  return analyze();
}
$('review-note').addEventListener('input',captureReviewDraft);$('review-outcome').addEventListener('change',captureReviewDraft);
document.querySelectorAll('[data-filter]').forEach(button=>button.addEventListener('click',()=>setQueueFilter(button.dataset.filter)));
$('cancel-button').addEventListener('click',()=>state.controller?.abort());
$('method-button').addEventListener('click',()=>$('method-dialog').showModal());$('upload-button').addEventListener('click',()=>$('upload-dialog').showModal());
document.querySelectorAll('.close-dialog').forEach(button=>button.addEventListener('click',()=>button.closest('dialog').close()));
$('upload-form').addEventListener('submit',event=>{event.preventDefault();const current=$('current-file').files[0],reference=$('reference-file').files[0];if(!current)return;
  if([current,reference].some(file=>file&&file.size>24*1024*1024)){message('Each GeoTIFF must be at most 24 MiB.');$('upload-dialog').close();return;}
  if(reference&&(!$('reference-date').value||!$('same-orbit').checked)){message('For comparison, supply the earlier date and confirm matching acquisitions.');$('upload-dialog').close();return;}
  if(!confirmReviewReplacement())return;
  state.upload={current,reference,date:$('current-date').value,referenceDate:$('reference-date').value,sameOrbit:$('same-orbit').checked};state.example=null;state.lab=null;state.zones=null;
  document.querySelectorAll('.example').forEach(b=>b.setAttribute('aria-pressed','false'));$('upload-dialog').close();analyze();
});
async function init(){
  try{const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),10000);let examples;try{examples=await fetchJSON('/api/examples',{signal:controller.signal});}finally{clearTimeout(timer);}
    $('examples').replaceChildren(...examples.map((item,index)=>{const button=element('button',undefined,'example');button.dataset.exampleId=item.id;button.dataset.available=String(item.available);button.setAttribute('aria-pressed','false');button.append(element('span',String(index+1).padStart(2,'0'),'example-number'));const caption=element('span');caption.append(element('strong',item.title),element('small',`${item.date} · ${item.available?'Ready':'Not downloaded'}`));button.append(caption);button.addEventListener('click',()=>{if(!item.available){message('This satellite example is not installed. Use Try without files, or ask the app operator to run: python scripts/fetch_watertrace_data.py --split demo, then reload.');return;}if(!confirmReviewReplacement())return;state.example=item.id;state.lab=null;state.upload=null;state.zones=null;document.querySelectorAll('.example').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));analyze();});return button;}));
    busy(false);
    if(!examples.some(item=>item.available))message('No satellite examples are installed. Choose Try without files for generated practice data. For real imagery, the app operator can run: python scripts/fetch_watertrace_data.py --split demo, then reload. No download is needed for practice.');
  }catch(error){message('Cannot load examples. Start the WaterTrace service and reload this page.');}
}
function renderLab(lab,rejection=''){
  $('lab-result').hidden=false;$('lab-kind').textContent=lab.kind==='synthetic'?'SYNTHETIC CONTRACT CHECK':'REAL DATA / SELECTED REPLAY';
  $('lab-title').textContent=lab.title;$('lab-question').textContent=lab.question;$('lab-notice').textContent=lab.notice;
  $('lab-lesson').textContent=lab.lesson;$('lab-rejection').textContent=rejection;
  $('lab-checks').replaceChildren(...(lab.checks||[]).map(check=>element('li',`${check.passed?'PASS':'FAIL'} · ${check.name}`,check.passed?'check-pass':'check-fail')));
  const stats=lab.metrics?[[metricPercent(lab.metrics.precision),'Water precision'],[metricPercent(lab.metrics.recall),'Water recall'],[metricPercent(lab.metrics.iou),'Water IoU'],[number(lab.metrics.false_positive_pixels),'False-alarm pixels'],[number(lab.metrics.missed_water_pixels),'Missed-water pixels'],[number(lab.metrics.unknown_water_pixels),'Of those: unknown']]:[];
  $('lab-metrics').replaceChildren(...stats.map(([value,label])=>{const item=element('div');item.append(element('strong',value),element('small',label));return item;}));
}
$('close-lab').addEventListener('click',()=>{$('lab-library').hidden=true;});
$('lab-button').addEventListener('click',async()=>{
  $('lab-library').hidden=false;
  if($('lab-cases').children.length)return;
  try{const items=await fetchJSON('/api/lab',{signal:AbortSignal.timeout(10000)});
    $('lab-cases').replaceChildren(...items.map(item=>{const button=element('button',undefined,'lab-card');
      button.append(element('small',item.kind==='synthetic'?'SYNTHETIC CONTRACT':'REGIONAL REPLAY'),element('strong',item.title),element('span',item.question));
      if(!item.available)button.append(element('small','Download required: --split lab'));
      button.disabled=!!state.controller;
      button.addEventListener('click',()=>openLabCase(item.id));return button;}));
  }catch(error){message('Cannot load the Evidence Lab. Check the local service and reopen the library.');}
});
$('menu-button').addEventListener('click',()=>$('menu-button').setAttribute('aria-expanded',String($('menu-button').getAttribute('aria-expanded')!=='true')));
init();
