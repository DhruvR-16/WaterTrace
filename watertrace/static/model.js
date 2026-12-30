(function(root) {
  'use strict';
  const statuses = {inspect_water:'Inspect water',resolve_uncertainty:'Resolve uncertainty',no_signal:'Low signal'};
  function areaLabel(value) {
    return value>0 && value<.1 ? '<0.1' : new Intl.NumberFormat('en',{maximumFractionDigits:1}).format(value);
  }
  function validateResult(value) {
    if (!value || value.schema_version !== '1.0' || !value.source || !value.images || !Array.isArray(value.zones) || !value.summary || !Array.isArray(value.trace)) throw new Error('The service returned an incomplete report.');
    if (!Number.isInteger(value.source.width) || !Number.isInteger(value.source.height) || value.source.width < 16 || value.source.height < 16 || value.source.width * value.source.height > 2000000) throw new Error('The service returned invalid image dimensions.');
    if (typeof value.source.sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(value.source.sha256)) throw new Error('The report is missing a valid source digest.');
    for (const zone of value.zones) if (!statuses[zone.status] || !zone.pixel_geometry || !Array.isArray(zone.reasons)) throw new Error('The report contains an invalid review zone.');
    for (const image of Object.values(value.images)) if (image && (typeof image !== 'string' || !image.startsWith('data:image/png;base64,'))) throw new Error('The service returned an unsupported preview.');
    return value;
  }
  function reviewExport(report, reviews) {
    const {images, ...rest} = report;
    return {...rest, review_guidance:reviewPlan(report,reviews), human_reviews: Object.entries(reviews).filter(([id]) => report.zones.some(z => z.id === id)).map(([zone_id, review]) => ({zone_id,...review})),
      review_notice:'Human notes are unverified reports, separate from algorithmic findings. Locations and notes may be sensitive.'};
  }
  function reviewChanged(existing, outcome, note) {
    return (existing?.outcome || 'unreviewed')!==outcome || (existing?.note || '')!==note;
  }
  const gateNames={insufficient_evidence:'Get better coverage',baseline_required:'Find earlier evidence',
    context_required:'Check crop context',water_candidate:'Cross-check water signal',
    repeat_observation:'Check longer water history',low_signal:'Check reported impacts'};
  function reviewPlan(report,reviews={}) {
    const order=Object.keys(gateNames),counts=Object.fromEntries(order.map(k=>[k,0]));
    const rows=report.zones.map((zone,index)=>{
      const gate=Object.hasOwn(gateNames,zone.decision?.level)?zone.decision.level:'unknown_gate';
      counts[gate]=(counts[gate]||0)+1;
      const reviewed=Object.hasOwn(reviews,zone.id)&&['water_confirmed','false_alarm','follow_up'].includes(reviews[zone.id]?.outcome);
      return {zone_id:zone.id,gate,title:gateNames[gate]||'Review available evidence',
        next_step:zone.decision?.next_step||'Inspect the source, uncertainty and local context before interpreting this zone.',
        reviewed,index};
    });
    // Missing/unsupported gates come first, not last; never interpret them as low risk.
    rows.sort((a,b)=>order.indexOf(a.gate)-order.indexOf(b.gate)||a.index-b.index);
    const pending=rows.filter(r=>!r.reviewed);
    return {policy:'evidence-review-order-v1',scope:'Suggested evidence-review order, not flood severity, field safety or dispatch priority.',
      counts,total:rows.length,pending:pending.length,next_zone_id:pending[0]?.zone_id??null,
      ordered_zones:rows.map(({index,...row})=>row)};
  }
  function sceneExplanation(report) {
    const water=report.summary.water_observed_ha>0;
    let title=water?'Water-like signals need a human cross-check':'No substantial water signal is shown';
    let detail=water?'This is a screening result, not confirmed flooding or crop damage.':'This does not rule out flooding, hidden water or reported impacts.';
    if(!report.reference)detail+=' Only one date is available: new flooding cannot be established.';
    else if(report.temporal_support?.observed_water_baseline_complete===false)detail+=' Some current water has no usable earlier evidence; it cannot be called new or repeated water.';
    else detail+=' The two dates can be compared, but conditions between them are unknown.';
    const limited=(report.zones||[]).filter(z=>z.decision?.level==='insufficient_evidence').length;
    if(limited)detail+=` ${limited} review zone(s) need better coverage or resolution before a whole-zone interpretation.`;
    if(report.engine?.policy==='surface-water-unet-v2')detail+=' Experimental detector: it can call real water dry, so do not read areas without a signal as clear.';
    if(report.lab?.kind==='synthetic'){title='Practice result: '+title.toLowerCase();detail='Generated exercise, not an actual satellite observation. '+detail;}
    return {title,detail};
  }
  function geojsonExport(report, reviews={}) {
    const features=report.zones.map(zone=>{
      const decision=zone.decision||{},support=zone.spatial_support||{},temporal=zone.temporal_support||{},review=Object.hasOwn(reviews,zone.id)?reviews[zone.id]:{};
      const properties=Object.fromEntries(['id','name','crop','water_observed_ha','uncertain_ha',
        'no_water_detected_ha','water_fraction','pixels','new_water_candidate_ha','repeat_water_observed_ha'].map(k=>[k,zone[k]??null]));
      Object.assign(properties,{
        ...Object.fromEntries(['paired_assessed_ha','paired_uncertain_ha','paired_assessed_fraction',
          'water_without_baseline_ha','observed_water_baseline_fraction','observed_water_baseline_complete'].map(k=>[k,temporal[k]??null])),
        temporal_policy:temporal.policy??null,
        review_queue:zone.status??null,scene_overlap_ha:zone.area_ha??null,assessed_fraction:zone.coverage??null,
        scene_clipped:support.scene_clipped??null,scene_overlap_fraction:support.scene_overlap_fraction??null,
        scene_overlap_fraction_basis:support.fraction_basis??null,boundary_tolerance_pixels:support.boundary_tolerance_pixels??null,
        geometry_role:'review_zone_boundary_not_water_mask',area_scope:'scene_overlap_pixel_centers',
        area_notice:'Measurements cover only scene overlap, not necessarily the full boundary. Zones may overlap; do not sum as unique affected land.',
        zone_basis:report.zone_basis??null,review_gate:decision.level??null,review_next_step:decision.next_step??null,
        review_reasons:decision.reasons??[],signal_reasons:zone.reasons??[],withheld_claims:decision.withheld_claims??[],
        decision_policy:decision.policy??null,pixel_policy:report.engine.policy,
        source_sha256:report.source.sha256,observed_on:report.source.observed_on??null,
        reference_sha256:report.reference?.sha256??null,reference_on:report.reference?.observed_on??null,
        human_outcome:review?.outcome??null,human_note:review?.note??null,human_recorded_at:review?.recorded_at??null,
        human_review_unverified:true,
      });
      const ring=zone.geometry.coordinates[0],[x,y]=ring[0];
      // Translate first so tiny lon/lat polygons do not lose winding precision.
      const signedArea=ring.slice(0,-1).reduce((sum,a,i)=>{const b=ring[i+1];return sum+(a[0]-x)*(b[1]-y)-(b[0]-x)*(a[1]-y);},0);
      const geometry={type:'Polygon',coordinates:[signedArea<0?[...ring].reverse():ring]};
      return {type:'Feature',id:zone.id,geometry,properties};
    });
    const metadata=Object.fromEntries(['source','reference','engine','policy','reference_policy','zone_basis','limitations','lab','context','temporal_support'].map(k=>[k,report[k]??null]));
    Object.assign(metadata,{schema_version:'geojson-review-v3',geometry_role:'review_zone_boundaries_not_water_segmentation',
      area_scope:'scene_overlap_pixel_centers',
      review_notice:'Human annotations are unverified, not algorithmic findings. Locations and notes may be sensitive. Use the full review JSON to restore notes.'});
    return JSON.parse(JSON.stringify({type:'FeatureCollection',watertrace:metadata,features}));
  }
  function canonical(value, depth=0) {
    if(depth>32)throw new Error('Review export is too deeply nested.');
    if(Array.isArray(value))return value.map(v=>canonical(v,depth+1));
    if(value && typeof value==='object')return Object.fromEntries(Object.keys(value).sort().map(k=>[k,canonical(value[k],depth+1)]));
    return value;
  }
  function reviewContext(report) {
    if(!report || report.schema_version!=='1.0' || !report.source?.sha256 || !report.engine?.policy || !Array.isArray(report.zones))throw new Error('Choose a WaterTrace review export.');
    return JSON.stringify(canonical({schema_version:report.schema_version,source:report.source,reference:report.reference,
      engine_policy:report.engine.policy,policy:report.policy,reference_policy:report.reference_policy,
      zones:[...report.zones].sort((a,b)=>String(a.id).localeCompare(String(b.id)))}));
  }
  function restoreReviews(report, exported) {
    if(!exported || exported.images || !Array.isArray(exported.human_reviews) || exported.human_reviews.length>100)throw new Error('Choose an image-free WaterTrace review export with at most 100 notes.');
    if(reviewContext(report)!==reviewContext(exported))throw new Error('Review does not match this observation, dates, policy and zone geometry. Load the original inputs first.');
    const reviews=Object.create(null),ids=new Set(report.zones.map(z=>z.id));
    for(const row of exported.human_reviews){
      if(!row || typeof row.zone_id!=='string' || !ids.has(row.zone_id) || Object.hasOwn(reviews,row.zone_id)
        || !['unreviewed','water_confirmed','false_alarm','follow_up'].includes(row.outcome)
        || typeof row.note!=='string' || row.note.length>1000
        || typeof row.recorded_at!=='string' || row.recorded_at.length>40 || !Number.isFinite(Date.parse(row.recorded_at)))throw new Error('Review export contains invalid, duplicate or unrelated notes.');
      // Import only human annotations; never replace measurements or inference.
      reviews[row.zone_id]={outcome:row.outcome,note:row.note,recorded_at:row.recorded_at,restored_from_export:true};
    }
    return reviews;
  }
  function pixelToGeo(point, source) {
    if (source.crs !== 'EPSG:4326') throw new Error('Drawing currently requires EPSG:4326. Import longitude/latitude GeoJSON for projected scenes.');
    const [a,b,c,d,e,f] = source.transform;
    return [a*point[0]+b*point[1]+c,d*point[0]+e*point[1]+f];
  }
  function featureFromPoints(points, source, index, existingIds=[]) {
    if (points.length < 3 || points.length > 199) throw new Error('Use 3–199 corners.');
    if (points.some(([x,y]) => !Number.isFinite(x) || !Number.isFinite(y) || x<0 || y<0 || x>source.width || y>source.height)) throw new Error('Keep every corner inside the image.');
    const ring = points.map(p => pixelToGeo(p,source)); ring.push([...ring[0]]);
    const taken=new Set(existingIds.map(String));
    while(taken.has('drawn-'+index))index++;
    return {type:'Feature',properties:{id:'drawn-'+index,name:'Drawn review zone '+index,crop:'unknown'},geometry:{type:'Polygon',coordinates:[ring]}};
  }
  function visitCsv(report) {
    // Names come from the user's file: quote them, and stop spreadsheets running them as formulas.
    const cell=value=>{
      const text=typeof value==='string'&&/^\s*[=+\-@]/.test(value)?`'${value}`:String(value);
      return /[",\r\n]/.test(text)?`"${text.replaceAll('"','""')}"`:text;
    };
    const advice={visit:'Visit',cannot_tell:'Cannot tell - call or visit',no_flood_seen:'No flood seen'};
    const seen=pass=>pass.state==='flood'?`${Math.round(pass.flooded_share*100)}% flooded${pass.only_model?' (our model only)':''}`:{unknown:'cannot tell',not_covered:'not covered'}[pass.state]||'no flood';
    const header=['rank','field','advice','why','area_ha','peak_flooded_ha','flood_water_distance_m','latitude','longitude',...report.times.map(time=>time.slice(0,10)),'found_on_visit'];
    const rows=report.fields.map(f=>[f.rank,f.id,advice[f.group],f.reason,f.area_ha,f.peak_flooded_ha,f.flood_distance_m??'',f.lat,f.lon,...f.passes.map(seen),'']);
    if(report.sample){header.push('note');rows.forEach(row=>row.push('example field - not your own'));}
    return '\ufeff'+[header,...rows].map(row=>row.map(cell).join(',')+'\r\n').join('');
  }
  // The service dates every pass in Indian time; read that date as written, whatever zone this browser is in.
  const day=time=>new Date(time.slice(0,10)).toUTCString().slice(5,11).replace(/^0/,'');
  const plural=(count,one,many=`${one}s`)=>`${count} ${count===1?one:many}`;
  const covered=field=>field.passes.filter(pass=>pass.state!=='not_covered');
  const HOUR=36e5;
  function passAge(time,now=Date.now()) {
    const hours=Math.floor((now-Date.parse(time))/HOUR);
    return hours<1?'less than an hour ago':hours<48?`${plural(hours,'hour')} ago`:`${plural(Math.floor(hours/24),'day')} ago`;
  }
  // Only two clear readings make a change: "cannot tell" on either side proves nothing.
  function fieldChange(field) {
    const [before,last]=covered(field).slice(-2).map(pass=>pass.state);
    return before==='clear'&&last==='flood'?'new':before==='flood'&&last==='clear'?'gone':null;
  }
  // Fields on the visit list that Copernicus alone would not have put there.
  const onlyOurs=field=>field.group==='visit'&&field.passes.every(pass=>pass.state!=='flood'||pass.only_model);
  function modelNote(report) {
    const missed=report.model_ran.filter(ran=>!ran).length,total=report.times.length;
    if(missed===total)return 'Our model could not run this time, so this uses the Copernicus maps only.';
    // It was trained and tested on June to October only.
    const untested=report.times.some((time,index)=>report.model_ran[index]&&(Number(time.slice(5,7))<6||Number(time.slice(5,7))>10));
    return [missed&&`Our model had no radar image for ${missed} of ${plural(total,'pass','passes')}; those use the Copernicus map only.`,
      untested&&'Our model was tested on June to October floods. In other months it can take bare soil or a dense crop for water.'].filter(Boolean).join(' ');
  }
  function headline(report) {
    const total=report.fields.length,count=group=>report.fields.filter(field=>field.group===group).length;
    const visit=count('visit'),unsure=count('cannot_tell'),find=', so call or visit to find out.',ours=report.fields.filter(onlyOurs).length;
    if(visit)return {title:`${visit} of ${plural(total,'field')} had flood water`,
      detail:`Visit ${visit===1?'this one':'these'} first.${ours?` Our model found ${ours===visit?(visit===1?'it':'all of them'):`${ours} of them`}, where Copernicus marked no flood.`:''}${unsure?` The satellite can’t tell for ${unsure} more${find}`:''}`};
    return {title:`No flood water seen on ${plural(total,'field')}`,
      detail:`That does not prove ${total===1?'it':'they'} stayed dry.${unsure?` The satellite can’t tell for ${total===1?'it':`${unsure===total?'any':unsure} of them`}${find}`:''}`};
  }
  function liveStatus(report,now=Date.now()) {
    const latest=report.times.at(-1),changed=kind=>report.fields.filter(field=>fieldChange(field)===kind).length;
    const flooded=report.fields.filter(field=>covered(field).at(-1)?.state==='flood').length,fresh=changed('new'),gone=changed('gone');
    return [`Latest satellite pass: ${day(latest)}, ${passAge(latest,now)}.`,
      flooded&&`${plural(flooded,'field was','fields were')} flooded when last seen${fresh?`, ${fresh} of them newly`:''}.`,
      gone&&`Flood is no longer seen on ${plural(gone,'field')}.`,
      now-Date.parse(latest)>=48*HOUR&&'Water may have moved since then.'].filter(Boolean).join(' ');
  }
  function passCounts(report,index) {
    const counts={flood:0,unknown:0,clear:0,not_covered:0};
    for(const field of report.fields)counts[field.passes[index].state]++;
    return counts;
  }
  const hectares=area=>`${area.toFixed(area<1?2:1)} ha`;
  const distance=metres=>metres<1000?`${metres}\u00a0m`:`${(metres/1000).toFixed(1)}\u00a0km`;
  function period(report) {
    const first=report.times[0],last=report.times.at(-1),full=time=>`${day(time)} ${time.slice(0,4)}`;
    const from=report.times.length===1?'':`${first.slice(0,4)===last.slice(0,4)?day(first):full(first)} to `;
    return `${from}${full(last)}, ${plural(report.times.length,'satellite pass','satellite passes')}`;
  }
  function rowNote(field) {
    const passes=covered(field),metres=field.flood_distance_m,wet=passes.findLast(pass=>pass.state==='flood');
    const note=field.group==='visit'?`${wet===passes.at(-1)?'still flooded':'last seen'} ${day(wet.time)}`
      :field.group==='no_flood_seen'?`no flood on ${plural(passes.length,'pass','passes')}`
      :metres===0?'water at its edge':metres?`water ${distance(metres)} away`:'no water mapped nearby';
    return `${hectares(field.area_ha)}, ${note}`;
  }
  function passNote(report,index) {
    const share=report.covered_share[index];
    return `${passCounts(report,index).flood} of ${plural(report.fields.length,'field')} flooded${share<.995?`. This pass saw ${Math.round(share*100)}% of the map.`:''}`;
  }
  const seenText=seen=>({flood:`${Math.round(seen.flooded_share*100)}% flooded${seen.only_model?', seen only by our model':''}`,unknown:'can’t tell',not_covered:'not seen that day',clear:'no flood seen'}[seen.state]);
  // The smallest round step that fits the largest value in three of them.
  function chartStep(most) {
    if(!(most>0))return 1;
    const unit=10**Math.floor(Math.log10(most/3));
    return Number(([1,1.5,2,3,4,5,6,8,10].find(step=>step*unit*3>=most*.999)*unit).toPrecision(2));
  }
  const api={statuses,gateNames,reviewPlan,sceneExplanation,areaLabel,validateResult,reviewExport,geojsonExport,reviewChanged,restoreReviews,pixelToGeo,featureFromPoints,visitCsv,passAge,fieldChange,onlyOurs,modelNote,headline,liveStatus,passCounts,day,plural,hectares,period,rowNote,passNote,seenText,chartStep};
  if (typeof module !== 'undefined' && module.exports) module.exports=api;
  else root.WaterTraceModel=api;
})(typeof window !== 'undefined' ? window : globalThis);
