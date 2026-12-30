const {test}=require('node:test');
const assert=require('node:assert/strict');
const model=require('../watertrace/static/model.js');
test('small nonzero areas are never displayed as zero hectares',()=>{
  assert.equal(model.areaLabel(.044),'<0.1');assert.equal(model.areaLabel(.001),'<0.1');
  assert.equal(model.areaLabel(0),'0');assert.equal(model.areaLabel(.1),'0.1');assert.equal(model.areaLabel(1.25),'1.3');
});
test('pixel coordinates preserve geographic transform',()=>{
  assert.deepEqual(model.pixelToGeo([10,20],{crs:'EPSG:4326',transform:[.01,0,90,0,-.01,25]}),[90.1,24.8]);
});
test('projected drawing is not falsely treated as lon/lat',()=>{
  assert.throws(()=>model.pixelToGeo([10,20],{crs:'EPSG:32643'}));
});
test('polygon closes and does not invent a crop',()=>{
  const f=model.featureFromPoints([[0,0],[20,0],[20,20]],{crs:'EPSG:4326',transform:[.01,0,90,0,-.01,25],width:100,height:100},1);
  assert.deepEqual(f.geometry.coordinates[0][0],f.geometry.coordinates[0].at(-1));assert.equal(f.properties.crop,'unknown');
});
test('drawing after an import avoids existing zone IDs',()=>{
  const f=model.featureFromPoints([[0,0],[20,0],[20,20]],{crs:'EPSG:4326',transform:[.01,0,90,0,-.01,25],width:100,height:100},2,['drawn-2','drawn-3']);
  assert.equal(f.properties.id,'drawn-4');
});
test('short or outside polygons rejected',()=>{
  assert.throws(()=>model.featureFromPoints([[0,0]],{},1));
  assert.throws(()=>model.featureFromPoints([[0,0],[20,0],[200,20]],{width:100,height:100},1));
});
test('exports exclude pixels and unrelated notes',()=>{
  const result=model.reviewExport({images:{radar:'pixels'},zones:[{id:'a'}],source:{sha256:'digest'}},{a:{note:'human'},b:{note:'unrelated'}});
  assert.equal(result.images,undefined);assert.equal(result.human_reviews.length,1);assert.equal(result.human_reviews[0].zone_id,'a');
});
test('lab exports preserve disclosure and provenance but omit all preview layers',()=>{
  const lab={kind:'real_replay',notice:'Selected exposed-test replay',reference_sha256:'b'.repeat(64),metrics:{recall:.01}};
  const result=model.reviewExport({images:{radar:'pixels',reference_labels:'labels',errors:'errors'},zones:[],lab},{});
  assert.equal(result.images,undefined);assert.deepEqual(result.lab,lab);
});
test('malformed reports rejected',()=>{
  for(const value of [null,{},[],{schema_version:'1.0'}])assert.throws(()=>model.validateResult(value));
});
test('untrusted preview URLs rejected',()=>{
  const value={schema_version:'1.0',source:{width:64,height:64,sha256:'a'.repeat(64)},images:{radar:'https://tracker.invalid/'},zones:[],summary:{},trace:[]};
  assert.throws(()=>model.validateResult(value));value.images.radar='data:image/png;base64,AA==';assert.equal(model.validateResult(value),value);
});

function reviewFixture(){
  return {schema_version:'1.0',source:{sha256:'a'.repeat(64),observed_on:'2020-01-10',crs:'EPSG:4326'},
    reference:{sha256:'b'.repeat(64),observed_on:'2020-01-01'},engine:{policy:'screen-v1'},policy:{threshold:-20},reference_policy:{threshold:-21},
    zones:[{id:'a',crop:'rice',geometry:{type:'Polygon',coordinates:[[[0,0],[1,0],[1,1],[0,0]]]},decision:{policy:'gates-v1'}}],
    images:{radar:'pixels'},generated_at:'2020-01-11T00:00:00Z'};
}
const savedReview={outcome:'follow_up',note:'Check local irrigation context.',recorded_at:'2020-01-11T00:00:00Z'};
test('brand-only rename permits matching v0.7 and v0.8 notes without changing findings',()=>{
  const report=reviewFixture();report.engine.name='WaterTrace';
  const exported=JSON.parse(JSON.stringify(model.reviewExport(report,{a:savedReview})));
  const before=JSON.stringify(report);
  for(const previousName of ['FieldWatch','Inundra']){
    exported.engine.name=previousName;
    assert.equal(model.restoreReviews(report,exported).a.note,savedReview.note);
  }
  assert.equal(JSON.stringify(report),before);
  const geographic=model.geojsonExport(report);
  assert.equal(geographic.watertrace.schema_version,'geojson-review-v3');
  assert.equal(geographic.fieldwatch,undefined);
  assert.equal(geographic.inundra,undefined);
});
test('download filenames use the new name for review and geographic handoffs',async()=>{
  const ui=await reviewUI();
  // Test the actual event handlers through their requested Blob contents.
  ui.get('geojson-export-button').click();
  const saved=JSON.parse(await ui.captured.blob.text());
  assert.equal(saved.watertrace.schema_version,'geojson-review-v3');
  assert.equal(saved.fieldwatch,undefined);
  const app=require('node:fs').readFileSync(require.resolve('../watertrace/static/app.js'),'utf8');
  assert.ok(app.includes('watertrace-review-${'));
  assert.ok(app.includes('watertrace-zones-${'));
});
function temporalFixture(){
  return {policy:'paired-evidence-v1',paired_assessed_ha:.75,paired_uncertain_ha:.25,
    paired_assessed_fraction:.75,water_without_baseline_ha:.25,
    observed_water_baseline_fraction:.5,observed_water_baseline_complete:false};
}
test('temporal export preserves false and zero and separates unavailable old metadata',()=>{
  const report=reviewFixture(),support=temporalFixture();support.water_without_baseline_ha=0;
  report.temporal_support=support;report.zones[0].temporal_support=support;
  const exported=model.geojsonExport(report,{a:savedReview}),props=exported.features[0].properties;
  assert.equal(props.observed_water_baseline_complete,false);
  assert.equal(props.water_without_baseline_ha,0);
  assert.equal(props.temporal_policy,'paired-evidence-v1');
  assert.deepEqual(exported.watertrace.temporal_support,support);
  exported.watertrace.temporal_support.paired_assessed_fraction=0;
  assert.equal(support.paired_assessed_fraction,.75);
  const old=model.geojsonExport(reviewFixture());
  assert.equal(old.features[0].properties.observed_water_baseline_complete,null);
  assert.equal(old.features[0].properties.water_without_baseline_ha,null);
  assert.equal(old.watertrace.temporal_support,null);
});
test('note restoration requires matching temporal support and rejects older context',()=>{
  const report=reviewFixture();report.zones[0].temporal_support=temporalFixture();
  const exported=JSON.parse(JSON.stringify(model.reviewExport(report,{a:savedReview})));
  assert.equal(model.restoreReviews(report,exported).a.note,savedReview.note);
  exported.zones[0].temporal_support.observed_water_baseline_complete=true;
  assert.throws(()=>model.restoreReviews(report,exported),/does not match/);
  delete exported.zones[0].temporal_support;
  assert.throws(()=>model.restoreReviews(report,exported),/does not match/);
});
test('paired detail labels missing baseline separately from current uncertainty',async()=>{
  const ui=await reviewUI();ui.context.fixture.zones[0].temporal_support=temporalFixture();
  ui.run('renderDetail()');
  const stats=ui.get('zone-stats').children;
  assert.equal(stats[2].children[0].textContent,'0%');
  assert.equal(stats[3].children[1],'Water without earlier baseline');
  assert.equal(stats[4].children[1],'Assessable at both dates');
  assert.equal(stats[4].children[0].textContent,'75%');
  assert.equal(ui.get('detail-temporal').hidden,false);
  assert.match(ui.get('detail-temporal').textContent,/does not mean no new flooding/);
});
test('rounded-zero missing baseline still displays a positive bound and warning',async()=>{
  const ui=await reviewUI(),support=temporalFixture();
  support.water_without_baseline_ha=0;support.paired_assessed_fraction=1;support.observed_water_baseline_fraction=1;
  ui.context.fixture.zones[0].temporal_support=support;
  ui.run('renderDetail()');
  assert.equal(ui.get('zone-stats').children[3].children[0].textContent,'<0.001 ha');
  assert.match(ui.get('detail-temporal').textContent,/Earlier evidence is missing/);
});
test('changing to an unpaired zone clears old temporal detail and metrics',async()=>{
  const ui=await reviewUI();ui.context.fixture.zones[0].temporal_support=temporalFixture();
  ui.run('renderDetail();selectZone("b")');
  assert.equal(ui.get('detail-temporal').hidden,true);
  assert.equal(ui.get('detail-temporal').textContent,'');
  assert.equal(ui.get('zone-stats').children.length,3);
});
test('complete baseline and no-current-water context do not claim flood onset',async()=>{
  const ui=await reviewUI(),support=temporalFixture();
  for(const complete of [true,null]){
    support.observed_water_baseline_complete=complete;support.water_without_baseline_ha=0;
    ui.context.fixture.zones[0].temporal_support=support;ui.run('renderDetail()');
    assert.match(ui.get('detail-temporal').textContent,/do not establish flood onset/);
    assert.doesNotMatch(ui.get('detail-temporal').textContent,/Earlier evidence is missing/);
  }
});
test('timeline carries scene-level paired support and baseline warning',async()=>{
  const ui=await reviewUI();ui.context.fixture.temporal_support=temporalFixture();
  ui.run('renderTimeline()');
  const row=ui.get('timeline').children[1];
  assert.equal(row.children[0].textContent,'PAIRED SUPPORT');
  assert.match(row.children[1].textContent,/75% of scene/);
  assert.match(row.children[2],/does not rule out new flooding/);
});
test('temporal detail target exists in shipped HTML',()=>{
  const html=require('node:fs').readFileSync(require.resolve('../watertrace/static/index.html'),'utf8');
  assert.match(html,/<p id="detail-temporal" hidden><\/p>/);
});
test('draft tracking distinguishes untouched and edited notes',()=>{
  assert.equal(model.reviewChanged(undefined,'unreviewed',''),false);
  assert.equal(model.reviewChanged(undefined,'unreviewed','draft'),true);
  assert.equal(model.reviewChanged(savedReview,'follow_up',savedReview.note),false);
  assert.equal(model.reviewChanged(savedReview,'false_alarm',savedReview.note),true);
  assert.equal(model.reviewChanged(savedReview,'follow_up',''),true);
});
test('export and restoration preserve notes without mutating measurements',()=>{
  const report=reviewFixture(),before=JSON.stringify(report),exported=model.reviewExport(report,{a:savedReview});
  const restored=model.restoreReviews(report,JSON.parse(JSON.stringify(exported)));
  assert.equal(restored.a.note,savedReview.note);assert.equal(restored.a.restored_from_export,true);
  assert.equal(Object.getPrototypeOf(restored),null);assert.equal(JSON.stringify(report),before);
});
test('regeneration timestamps and JSON key ordering do not invalidate matching inputs',()=>{
  const report=reviewFixture(),exported=model.reviewExport(report,{a:savedReview});
  exported.generated_at='2026-01-01T00:00:00Z';
  exported.source={crs:'EPSG:4326',observed_on:'2020-01-10',sha256:'a'.repeat(64)};
  assert.equal(model.restoreReviews(report,exported).a.outcome,'follow_up');
});
for(const [name,change]of Object.entries({
  source:r=>r.source.sha256='c'.repeat(64),date:r=>r.source.observed_on='2020-01-09',
  reference:r=>r.reference.sha256='c'.repeat(64),policy:r=>r.engine.policy='different',
  thresholds:r=>r.policy.threshold=-19,geometry:r=>r.zones[0].geometry.coordinates[0][1][0]=2,
  crop:r=>r.zones[0].crop='wheat',gate:r=>r.zones[0].decision.policy='gates-v2',
}))test(`restoration refuses changed ${name}`,()=>{
  const report=reviewFixture(),exported=JSON.parse(JSON.stringify(model.reviewExport(report,{a:savedReview})));
  change(exported);assert.throws(()=>model.restoreReviews(report,exported),/does not match/);
});
test('restoration rejects malformed, excessive, duplicate and foreign notes',()=>{
  const report=reviewFixture(),exported=model.reviewExport(report,{a:savedReview});
  for(const human_reviews of [null,{},Array(101).fill({}),[{...savedReview,zone_id:'foreign'}],
    [{...savedReview,zone_id:'a',note:'x'.repeat(1001)}],[{...savedReview,zone_id:'a',outcome:'safe'}],
    [{...savedReview,zone_id:'a',recorded_at:'invalid'}],Array(2).fill({...savedReview,zone_id:'a'})]){
    assert.throws(()=>model.restoreReviews(report,{...exported,human_reviews}));
  }
  assert.throws(()=>model.restoreReviews(report,{...exported,images:{radar:'pixels'}}));
});
test('prototype-looking IDs and markup remain inert annotation strings',()=>{
  const report=reviewFixture();report.zones[0].id='__proto__';
  const exported=model.reviewExport(report,{['__proto__']:{...savedReview,note:'<script>not executable</script>'}});
  const restored=model.restoreReviews(report,exported);
  assert.equal(Object.getPrototypeOf(restored),null);assert.equal(restored.__proto__.note,'<script>not executable</script>');
});

// Unit-test event wiring with inert DOM doubles; this is not browser/layout QA.
async function reviewUI(){
  const vm=require('node:vm'),fs=require('node:fs');
  class Element {
    constructor(){this.value='';this.children=[];this.listeners={};this.dataset={};this.attributes={};this.style={setProperty(){}};this.classList={add(){},remove(){}};}
    addEventListener(name,fn){this.listeners[name]=fn;}
    setAttribute(name,value){this.attributes[name]=value;}
    append(...items){this.children.push(...items);}
    replaceChildren(...items){this.children=items;}
    click(){return this.listeners.click?.();}
  }
  const elements=new Map(),events={},captured={confirm:false,confirmCalls:0,blob:null,timers:[]};
  const get=id=>{if(!elements.has(id)){const item=new Element();item.id=id;elements.set(id,item);}return elements.get(id);};
  const query=selector=>selector.split(',').flatMap(s=>s.startsWith('#')?[get(s.slice(1))]:s==='.example'?get('examples').children:s==='.lab-card'?get('lab-cases').children:[]);
  const document={getElementById:get,querySelectorAll:query,createElement:()=>new Element(),createElementNS:()=>new Element(),createTextNode:text=>text};
  const context=vm.createContext({document,window:{WaterTraceModel:model,addEventListener:(n,f)=>events[n]=f,
    confirm:()=>{captured.confirmCalls++;return captured.confirm;}},
    fetch:async()=>({ok:true,json:async()=>[{id:'india',title:'India',date:'2020-01-10',available:true}]}),
    AbortController,AbortSignal,Blob,FormData,URL:{createObjectURL:blob=>{captured.blob=blob;return 'blob:test';},revokeObjectURL(){}},
    setTimeout:(fn,ms)=>{captured.timers.push({fn,ms});return captured.timers.length;},clearTimeout(){}});
  vm.runInContext(fs.readFileSync(require.resolve('../watertrace/static/app.js'),'utf8'),context);
  await new Promise(resolve=>setImmediate(resolve));
  const report=reviewFixture();Object.assign(report.source,{width:64,height:64,bounds:[0,0,1,1],transform:[.01,0,0,0,-.01,1]});
  Object.assign(report,{name:'Original observation',zone_basis:'test zones',summary:{water_observed_ha:1,uncertain_ha:0,assessed_fraction:1},trace:[],elapsed_ms:1,images:{radar:'data:image/png;base64,AA==',evidence:'data:image/png;base64,AA=='}});
  report.zones=['a','b'].map(id=>({id,status:'inspect_water',name:id,crop:'rice',reasons:[],coverage:1,water_fraction:.5,
    area_ha:1,water_observed_ha:.5,new_water_candidate_ha:null,geometry:{type:'Polygon',coordinates:[[[0,0],[1,0],[1,1],[0,0]]]},pixel_geometry:{type:'Polygon',coordinates:[[[0,0],[64,0],[64,64],[0,0]]]}}));
  context.fixture=report;
  vm.runInContext("state.report=fixture;state.selected='a';state.example='original';state.acceptedInputs={example:'original',lab:null,upload:null,zones:null};",context);
  get('review-outcome').value='unreviewed';
  get('view-select').options=['radar','optical','earlier','errors','reference_labels'].map(value=>({value}));
  get('view-select').value='radar';get('zones-toggle').checked=true;
  return {get,context,events,captured,run:code=>vm.runInContext(code,context)};
}
test('zone selection keeps an unsaved draft and restores it when returning',async()=>{
  const ui=await reviewUI();ui.get('review-note').value='Draft without pressing Save';
  ui.run("selectZone('b')");assert.equal(ui.run('state.reviews.a.note'),'Draft without pressing Save');
  assert.equal(ui.get('review-note').value,'');
  ui.run("selectZone('a')");assert.equal(ui.get('review-note').value,'Draft without pressing Save');
});
test('cancelled scene replacement preserves the active report and draft',async()=>{
  const ui=await reviewUI();ui.get('review-note').value='Do not lose this';
  ui.get('examples').children[0].click();
  assert.equal(ui.captured.confirmCalls,1);assert.equal(ui.run('state.example'),'original');
  assert.equal(ui.run('state.report===fixture'),true);assert.equal(ui.run('state.reviews.a.note'),'Do not lose this');
});
test('export includes the current draft and clears only the pending-export flag',async()=>{
  const ui=await reviewUI();ui.get('review-note').value='Latest typed text';
  ui.get('export-button').click();
  const saved=JSON.parse(await ui.captured.blob.text());
  assert.equal(saved.human_reviews[0].note,'Latest typed text');assert.equal(saved.images,undefined);
  assert.equal(ui.run('state.reviewsDirty'),false);assert.equal(ui.run('state.reviews.a.note'),'Latest typed text');
});
test('leaving with an edited draft requests a browser warning',async()=>{
  const ui=await reviewUI();ui.get('review-note').value='Pending';let prevented=false;
  ui.events.beforeunload({preventDefault(){prevented=true;}});
  assert.equal(prevented,true);assert.equal(ui.run('state.reviews.a.note'),'Pending');
});
test('restore control imports only annotations and keeps the active result',async()=>{
  const ui=await reviewUI(),exported=model.reviewExport(ui.run('state.report'),{a:savedReview});
  await ui.get('review-file').listeners.change({target:{files:[{size:1000,text:async()=>JSON.stringify(exported)}],value:'selected'}});
  assert.equal(ui.run('state.report===fixture'),true);assert.equal(ui.run('state.reviews.a.note'),savedReview.note);
  assert.equal(ui.get('review-note').value,savedReview.note);
});
test('failed restore leaves current draft and saved notes untouched',async()=>{
  const ui=await reviewUI();ui.get('review-note').value='Current draft';
  const exported=model.reviewExport(ui.run('state.report'),{a:savedReview});
  exported.source={...exported.source,sha256:'c'.repeat(64)};
  await ui.get('review-file').listeners.change({target:{files:[{size:1000,text:async()=>JSON.stringify(exported)}],value:'selected'}});
  assert.equal(ui.get('review-note').value,'Current draft');assert.equal(ui.run('Object.keys(state.reviews).length'),0);
  assert.match(ui.get('message').textContent,/does not match/);
});
test('GeoJSON exports geographic boundaries, provenance and separate human annotations',()=>{
  const report=reviewFixture();report.zone_basis='illustrative grid';report.lab={kind:'synthetic',notice:'Not real satellite imagery'};
  report.zones[0].pixel_geometry={type:'Polygon',coordinates:[[[0,0],[64,0],[64,64],[0,0]]]};
  report.zones[0].decision={level:'insufficient_evidence',withheld_claims:['crop damage'],policy:'gates-v1'};
  const before=JSON.stringify(report),exported=model.geojsonExport(report,{a:savedReview,b:{note:'unrelated'}});
  const feature=exported.features[0];
  assert.deepEqual(feature.geometry,report.zones[0].geometry);
  assert.equal(feature.properties.review_gate,'insufficient_evidence');
  assert.equal(feature.properties.human_note,savedReview.note);assert.equal(feature.properties.human_review_unverified,true);
  assert.equal(feature.properties.source_sha256,report.source.sha256);assert.deepEqual(exported.watertrace.lab,report.lab);
  assert.equal(exported.features.length,1);assert.equal(JSON.stringify(exported).includes('pixel_geometry'),false);
  assert.equal(JSON.stringify(exported).includes('pixels'),true); // Pixel count is a scalar, not a pixel payload.
  assert.equal(exported.images,undefined);assert.equal(JSON.stringify(report),before);
  feature.geometry.coordinates[0][0][0]=55;feature.properties.withheld_claims.push('modified');
  exported.watertrace.source.sha256='modified';assert.equal(JSON.stringify(report),before);
});
test('GeoJSON preserves absent comparison and date as null rather than zero',()=>{
  const report=reviewFixture();report.reference=null;report.source.observed_on=null;
  const props=model.geojsonExport(report).features[0].properties;
  for(const field of ['new_water_candidate_ha','repeat_water_observed_ha','reference_sha256','reference_on','observed_on','human_note'])assert.equal(props[field],null);
  assert.match(props.area_notice,/scene overlap/);assert.match(props.area_notice,/Zones may overlap/);
});
test('GeoJSON prototype-looking IDs do not pick up inherited human notes',()=>{
  const report=reviewFixture();report.zones[0].id='__proto__';
  assert.equal(model.geojsonExport(report).features[0].properties.human_note,null);
  assert.equal(model.geojsonExport(report,{['__proto__']:savedReview}).features[0].properties.human_note,savedReview.note);
});
test('GeoJSON normalizes clockwise exteriors without changing the input boundary',()=>{
  const report=reviewFixture();report.zones[0].geometry.coordinates[0].reverse();
  const before=JSON.stringify(report),exported=model.geojsonExport(report);
  assert.deepEqual(exported.features[0].geometry.coordinates[0],[[0,0],[1,0],[1,1],[0,0]]);
  assert.equal(JSON.stringify(report),before);
});
test('GeoJSON includes all queues and draft notes but keeps the backup warning',async()=>{
  const ui=await reviewUI();ui.get('review-note').value='Pending handoff';
  ui.run("state.filter='resolve_uncertainty'");ui.get('geojson-export-button').click();
  const exported=JSON.parse(await ui.captured.blob.text());
  assert.equal(ui.captured.blob.type,'application/geo+json');assert.equal(exported.features.length,2);
  assert.equal(exported.features[0].properties.human_note,'Pending handoff');
  assert.equal(ui.run('state.reviewsDirty'),true);assert.equal(ui.run('state.report===fixture'),true);
  assert.match(ui.get('message').textContent,/Use Export review/);
  assert.throws(()=>model.restoreReviews(ui.run('state.report'),exported),/review export/);
});
test('GeoJSON control produces nothing while a request is pending or no report exists',async()=>{
  const ui=await reviewUI();ui.run('state.controller={}');ui.get('geojson-export-button').click();
  assert.equal(ui.captured.blob,null);
  ui.run('state.controller=null;state.report=null');ui.get('geojson-export-button').click();assert.equal(ui.captured.blob,null);
});
test('GeoJSON keeps boundary clipping separate from pixel assessability',()=>{
  const report=reviewFixture();report.zones[0].coverage=1;
  report.zones[0].spatial_support={scene_clipped:true,scene_overlap_fraction:.995,
    fraction_basis:'planar_polygon_area_in_raster_grid',boundary_tolerance_pixels:1e-7};
  const props=model.geojsonExport(report).features[0].properties;
  assert.equal(props.assessed_fraction,1);assert.equal(props.scene_clipped,true);
  assert.equal(props.scene_overlap_fraction,.995);assert.equal(props.scene_overlap_fraction_basis,'planar_polygon_area_in_raster_grid');
  assert.equal(props.boundary_tolerance_pixels,1e-7);
});
test('older report exports do not invent full boundary coverage',()=>{
  const props=model.geojsonExport(reviewFixture()).features[0].properties;
  assert.equal(props.scene_clipped,null);assert.equal(props.scene_overlap_fraction,null);
});
test('review detail labels partial boundaries even when the stored fraction rounds to one',async()=>{
  const ui=await reviewUI();
  ui.run("state.report.zones[0].spatial_support={scene_clipped:true,scene_overlap_fraction:1};renderDetail()");
  const stats=ui.get('zone-stats').children;
  assert.equal(stats[2].children[1],'Uncertain within overlap');
  assert.equal(stats[3].children[0].textContent,'Partial');
  assert.equal(stats[3].children[1],'Boundary coverage (not pixel quality)');
});
test('new spatial support must match before old review notes can be restored',()=>{
  const report=reviewFixture(),saved=model.reviewExport(report,{a:savedReview});
  const current=JSON.parse(JSON.stringify(report));current.zones[0].spatial_support={scene_clipped:true};
  assert.throws(()=>model.restoreReviews(current,saved),/does not match/);
});

for(const mode of ['server rejection','network failure','invalid response','render failure'])test(`${mode} restores the previous observation, selection and draft`,async()=>{
  const ui=await reviewUI();ui.get('review-note').value='Keep this draft';
  ui.run("state.filter='inspect_water';state.example='replacement';state.zones={type:'FeatureCollection',features:[]}");
  if(mode==='server rejection')ui.context.fetch=async()=>({ok:false,json:async()=>({detail:'Invalid zone polygon.'})});
  if(mode==='network failure')ui.run("fetch=async()=>{throw new TypeError('offline')}");
  if(mode==='invalid response')ui.context.fetch=async()=>({ok:true,json:async()=>({bad:'response'})});
  if(mode==='render failure'){
    const broken=JSON.parse(JSON.stringify(ui.context.fixture));delete broken.source.bounds;
    ui.context.fetch=async()=>({ok:true,json:async()=>broken});
  }
  await ui.run('analyze()');
  assert.equal(ui.run('state.report===fixture'),true);assert.equal(ui.run('state.example'),'original');
  assert.equal(ui.run('state.zones'),null);assert.equal(ui.run('state.selected'),'a');
  assert.equal(ui.run('state.filter'),'inspect_water');assert.equal(ui.run('state.reviewsDirty'),true);
  assert.equal(ui.get('review-note').value,'Keep this draft');assert.equal(ui.get('scene-tag').textContent,'PREVIOUS RESULT');
  assert.match(ui.get('message').textContent,/Previous observation and session notes restored/);
  if(mode==='render failure')assert.match(ui.get('message').textContent,/response could not be displayed/);
  assert.equal(ui.get('export-button').disabled,false);assert.equal(ui.run('state.pendingReview'),null);
  ui.get('export-button').click();
  const exported=JSON.parse(await ui.captured.blob.text());
  assert.equal(exported.name,'Original observation');assert.equal(exported.human_reviews[0].note,'Keep this draft');
});

for(const mode of ['cancel','timeout'])test(`${mode} restores pending review and ignores a late successful response`,async()=>{
  const ui=await reviewUI();ui.get('review-note').value='Unsaved during request';
  let finish;ui.context.fetch=()=>new Promise(resolve=>{finish=resolve;});
  const pending=ui.run("state.example='replacement';analyze()");
  assert.equal(ui.get('export-button').disabled,true);assert.equal(ui.get('map-stack').hidden,true);
  let prevented=false;ui.events.beforeunload({preventDefault(){prevented=true;}});assert.equal(prevented,true);
  if(mode==='cancel')ui.get('cancel-button').click();
  else ui.captured.timers.find(t=>t.ms===90000).fn();
  const incoming=JSON.parse(JSON.stringify(ui.context.fixture));incoming.name='Late result';
  finish({ok:true,json:async()=>incoming});await pending;
  assert.equal(ui.run('state.report===fixture'),true);assert.equal(ui.get('review-note').value,'Unsaved during request');
  assert.equal(ui.run('state.controller'),null);assert.equal(ui.run('state.pendingReview'),null);
  assert.match(ui.get('message').textContent,mode==='cancel'?/Stopped waiting/:/timed out/);
});

test('failed imported polygons restore original inputs and highlighted example',async()=>{
  const ui=await reviewUI();ui.captured.confirm=true;ui.get('review-note').value='Prior annotation';
  ui.run("state.example='india';state.acceptedInputs.example='india';state.acceptedInputs.zones={type:'FeatureCollection',features:[{original:true}]};state.zones=state.acceptedInputs.zones");
  ui.context.fetch=async()=>({ok:false,json:async()=>({detail:'Unsupported polygon.'})});
  await ui.get('geojson-file').listeners.change({target:{value:'chosen',files:[{size:100,text:async()=>'{"type":"FeatureCollection","features":[]}'}]}});
  assert.equal(ui.run('state.zones.features[0].original'),true);
  assert.equal(ui.get('examples').children[0].attributes['aria-pressed'],'true');
  assert.equal(ui.get('review-note').value,'Prior annotation');
});

test('failed replacement of an uploaded scene retains the original file references',async()=>{
  const ui=await reviewUI();ui.context.originalUpload={current:new Blob(['radar']),reference:new Blob(['earlier']),date:'2020-01-10',referenceDate:'2020-01-01',sameOrbit:true};
  ui.run("state.example=null;state.upload=originalUpload;state.acceptedInputs={example:null,lab:null,upload:originalUpload,zones:null};state.example='replacement';state.upload=null");
  ui.context.fetch=async()=>({ok:false,json:async()=>({detail:'Rejected.'})});
  await ui.run('analyze()');
  assert.equal(ui.run('state.upload===originalUpload'),true);assert.equal(ui.run('state.example'),null);
});

test('a successful replacement commits new inputs and releases the previous review',async()=>{
  const ui=await reviewUI();ui.get('review-note').value='Replaced with confirmation';
  const incoming=JSON.parse(JSON.stringify(ui.context.fixture));incoming.name='New observation';incoming.source.sha256='b'.repeat(64);
  ui.context.fetch=async()=>({ok:true,json:async()=>incoming});
  await ui.run("state.example='replacement';analyze()");
  assert.equal(ui.run('state.report.name'),'New observation');assert.equal(ui.run('state.acceptedInputs.example'),'replacement');
  assert.equal(ui.run('state.reviewsDirty'),false);assert.equal(ui.run('Object.keys(state.reviews).length'),0);
  assert.equal(ui.run('state.pendingReview'),null);assert.equal(ui.get('review-note').value,'');
  assert.notEqual(ui.get('scene-tag').textContent,'PREVIOUS RESULT');
});

test('an accepted lab rejection clears old evidence rather than showing a stale map',async()=>{
  const ui=await reviewUI();ui.get('review-note').value='Prior draft';
  const lab={kind:'synthetic',title:'Shifted grid',question:'Reject?',notice:'Synthetic',lesson:'Reject bad grids',checks:[]};
  ui.context.fetch=async()=>({ok:true,json:async()=>({kind:'rejection_check',lab,observed_rejection:'Shifted grid rejected.'})});
  await ui.run("state.example=null;state.lab='shifted-grid';analyze()");
  assert.equal(ui.run('state.report'),null);assert.equal(ui.run('state.pendingReview'),null);
  assert.equal(ui.get('map-stack').hidden,true);assert.equal(ui.get('export-button').disabled,true);
  assert.match(ui.get('scene-title').textContent,/Input rejected/);
});

test('failure without a previous accepted result leaves no stale report or enabled exports',async()=>{
  const ui=await reviewUI();
  ui.run('state.report=null;state.acceptedInputs=null');
  const broken=JSON.parse(JSON.stringify(ui.context.fixture));delete broken.source.bounds;
  ui.context.fetch=async()=>({ok:true,json:async()=>broken});
  await ui.run('analyze()');
  assert.equal(ui.run('state.report'),null);assert.equal(ui.get('map-stack').hidden,true);
  assert.equal(ui.get('export-button').disabled,true);assert.equal(ui.get('geojson-export-button').disabled,true);
  assert.equal(ui.get('scene-title').textContent,'No accepted analysis');
});
test('an accepted empty-string zone ID still captures its draft',async()=>{
  const ui=await reviewUI();ui.run("state.report.zones[0].id='';state.selected=''");
  ui.get('review-note').value='Annotation for this zone';ui.get('export-button').click();
  const exported=JSON.parse(await ui.captured.blob.text());
  assert.equal(exported.human_reviews[0].zone_id,'');assert.equal(exported.human_reviews[0].note,'Annotation for this zone');
});
test('rollback restores the earlier-image layer instead of silently changing the view',async()=>{
  const ui=await reviewUI();ui.run("state.report.images.earlier='data:image/png;base64,AA==';state.report.images.earlier_evidence='data:image/png;base64,AA=='");
  ui.get('view-select').value='earlier';
  ui.context.fetch=async()=>({ok:false,json:async()=>({detail:'Retry later.'})});
  await ui.run("state.example='replacement';analyze()");
  assert.equal(ui.get('view-select').value,'earlier');assert.match(ui.get('map-caption').textContent,/Earlier radar/);
  assert.equal(ui.get('scene-tag').textContent,'PREVIOUS RESULT');
});
test('repeated request failures do not overwrite the recoverable review with failed inputs',async()=>{
  const ui=await reviewUI();ui.get('review-note').value='Keep through retries';
  ui.context.fetch=async()=>({ok:false,json:async()=>({detail:'Busy.'})});
  await ui.run("state.example='first-attempt';analyze()");
  await ui.run("state.example='second-attempt';analyze()");
  assert.equal(ui.run('state.report===fixture'),true);assert.equal(ui.run('state.acceptedInputs.example'),'original');
  assert.equal(ui.get('review-note').value,'Keep through retries');assert.equal(ui.run('state.reviewsDirty'),true);
  assert.equal(ui.run('state.pendingReview'),null);
});

test('paired change view isolates categories from water and evaluation overlays',async()=>{
  const ui=await reviewUI();ui.run("state.report.images.change='change-png'");
  ui.get('view-select').value='change';ui.run('renderView()');
  assert.equal(ui.get('satellite').src,'change-png');
  assert.equal(ui.get('evidence').hidden,true);assert.equal(ui.get('evidence-toggle').disabled,true);
  assert.equal(ui.get('lab-legend').hidden,true);assert.equal(ui.get('normal-legend').hidden,true);
  assert.match(ui.get('map-caption').textContent,/without a baseline/);
  assert.match(ui.get('map-caption').textContent,/not verified flood change/);
  ui.get('view-select').value='radar';ui.run('renderView()');
  assert.equal(ui.get('evidence-toggle').disabled,false);
});

test('radar comparison is synchronized and disappears outside paired radar view',async()=>{
  const ui=await reviewUI();ui.run("state.report.images.earlier='earlier-png';state.report.reference={observed_on:'2020-01-01'}");
  ui.get('view-select').value='radar';ui.get('comparison-toggle').checked=true;
  ui.get('comparison-position').value='35';ui.run('renderView()');
  assert.equal(ui.get('comparison-controls').hidden,false);
  assert.equal(ui.get('comparison-earlier').hidden,false);
  assert.equal(ui.get('comparison-earlier').style.clipPath,'inset(0 65% 0 0)');
  assert.equal(ui.get('evidence').hidden,true);assert.equal(ui.get('evidence-toggle').disabled,true);
  assert.match(ui.get('map-caption').textContent,/Left: 2020-01-01/);
  ui.get('view-select').value='earlier';ui.run('renderView()');
  assert.equal(ui.get('comparison-controls').hidden,true);assert.equal(ui.get('comparison-earlier').hidden,true);
  ui.get('view-select').value='radar';ui.run('state.report.reference=null;state.report.images.earlier=null;renderView()');
  assert.equal(ui.get('comparison-controls').hidden,true);assert.equal(ui.get('evidence-toggle').disabled,false);
  ui.run('clearReport()');assert.equal(ui.get('comparison-controls').hidden,true);
});

test('dashboard starts with radar even when optical context exists',async()=>{
  const ui=await reviewUI();
  ui.run("state.report.images.optical='optical-context';state.report.context={optical_date:'2020-01-02'};render()");
  assert.equal(ui.get('view-select').value,'radar');
  assert.equal(ui.get('satellite').src,ui.context.fixture.images.radar);
});

test('review progress distinguishes notes from reviewer decisions and tracks export state',async()=>{
  const ui=await reviewUI();ui.run('render()');
  assert.match(ui.get('review-progress').textContent,/0 \/ 2/);
  ui.get('review-note').value='Need a clearer earlier observation';
  ui.get('review-note').listeners.input();
  assert.equal(ui.run('state.reviewsDirty'),true);
  assert.match(ui.get('session-state').textContent,/Unexported notes/);
  assert.match(ui.get('review-progress').textContent,/0 \/ 2/);
  ui.run('renderZones()');
  assert.match(ui.get('zone-list').children[0].children[2].textContent,/note only/);
  ui.get('review-outcome').value='follow_up';ui.get('review-outcome').listeners.change();
  assert.match(ui.get('review-progress').textContent,/1 \/ 2/);
  ui.run('renderZones()');
  assert.match(ui.get('zone-list').children[0].children[2].textContent,/reviewer decision/);
  ui.get('export-button').click();
  assert.equal(ui.run('state.reviewsDirty'),false);
  assert.match(ui.get('session-state').textContent,/Export requested/);
  const exported=JSON.parse(await ui.captured.blob.text());
  assert.equal(exported.human_reviews[0].note,'Need a clearer earlier observation');
  ui.get('review-note').value='Additional unsaved context';ui.get('review-note').listeners.input();
  assert.match(ui.get('session-state').textContent,/Unexported notes/);
});

test('change legend cannot leak into other layers or an empty report',async()=>{
  const ui=await reviewUI();ui.run("state.report.images.change='change-image'");
  ui.get('view-select').value='change';ui.run('renderView()');
  assert.equal(ui.get('change-legend').hidden,false);
  ui.get('view-select').value='radar';ui.run('renderView()');
  assert.equal(ui.get('change-legend').hidden,true);
  ui.get('view-select').value='change';ui.run('renderView();clearReport()');
  assert.equal(ui.get('change-legend').hidden,true);
  assert.equal(ui.get('review-progress').textContent,'No zones to review');
});

test('busy state is exposed to assistive technology and clears after failure',async()=>{
  const ui=await reviewUI();ui.run('busy(true)');
  assert.equal(ui.get('main-content').attributes['aria-busy'],'true');
  ui.context.fetch=async()=>({ok:false,json:async()=>({detail:'Retry later'})});
  await ui.run("state.example='replacement';analyze()");
  assert.equal(ui.get('main-content').attributes['aria-busy'],'false');
  assert.equal(ui.get('scene-tag').textContent,'PREVIOUS RESULT');
});

test('clearing a note and decision does not leave a reviewed badge',async()=>{
  const ui=await reviewUI();ui.run('render()');
  ui.get('review-outcome').value='false_alarm';ui.get('review-outcome').listeners.change();
  ui.get('review-note').value=' ';
  ui.get('review-outcome').value='unreviewed';ui.get('review-outcome').listeners.change();
  ui.run('renderZones()');
  assert.match(ui.get('review-progress').textContent,/0 \/ 2/);
  assert.match(ui.get('zone-list').children[0].children[2].textContent,/not reviewed/);
  assert.doesNotMatch(ui.get('zone-list').children[0].children[2].textContent,/reviewer decision|note only/);
});

test('review plan puts evidence gaps first without changing measurements or input order',()=>{
  const report=reviewFixture();
  report.zones=['water_candidate','low_signal','baseline_required','insufficient_evidence','context_required','repeat_observation'].map((level,i)=>({id:String(i),decision:{level,next_step:level}}));
  const before=JSON.stringify(report),plan=model.reviewPlan(report);
  assert.deepEqual(plan.ordered_zones.map(z=>z.gate),['insufficient_evidence','baseline_required','context_required','water_candidate','repeat_observation','low_signal']);
  assert.equal(plan.next_zone_id,'3');assert.equal(plan.pending,6);
  assert.equal(JSON.stringify(report),before);assert.match(plan.scope,/not flood severity/);
  assert.equal(model.reviewPlan(report,{'3':{outcome:'unreviewed',note:'note only'}}).next_zone_id,'3');
  assert.equal(model.reviewPlan(report,{'3':{outcome:'follow_up'}}).next_zone_id,'2');
});

test('missing gates and prototype-like IDs cannot be classified as low risk or already reviewed',()=>{
  const report={zones:[{id:'__proto__'},{id:'x',decision:{level:'low_signal'}}]};
  const plan=model.reviewPlan(report,{});
  assert.equal(plan.next_zone_id,'__proto__');assert.equal(plan.counts.unknown_gate,1);
  assert.equal(plan.pending,2);assert.equal(model.reviewPlan({zones:[]}).next_zone_id,null);
});

test('scene explanations distinguish single-date, missing baseline and no-signal evidence',()=>{
  const report={summary:{water_observed_ha:1},reference:null};
  assert.match(model.sceneExplanation(report).detail,/Only one date/);
  report.reference={};report.temporal_support={observed_water_baseline_complete:false};
  assert.match(model.sceneExplanation(report).detail,/no usable earlier evidence/);
  report.summary.water_observed_ha=0;
  assert.match(model.sceneExplanation(report).detail,/does not rule out/);
});

test('next-zone action preserves draft and resets a restrictive queue filter',async()=>{
  const ui=await reviewUI();ui.run("state.report.zones[1].decision={level:'baseline_required',next_step:'Get earlier data',reasons:[]};state.filter='resolve_uncertainty'");
  ui.get('review-note').value='Preserve my draft';ui.get('next-zone').click();
  assert.equal(ui.run('state.selected'),'a'); // Unknown gate fails closed before known gates.
  assert.equal(ui.run('state.reviews.a.note'),'Preserve my draft');
  ui.run("state.report.zones[0].decision={level:'water_candidate',next_step:'Cross-check',reasons:[]}");
  ui.get('next-zone').click();assert.equal(ui.run('state.selected'),'b');
  assert.equal(ui.run('state.filter'),'all');
});

test('queue filtering keeps detail selection consistent and preserves notes',async()=>{
  const ui=await reviewUI();ui.run("state.report.zones[1].status='resolve_uncertainty'");
  ui.get('review-note').value='Draft for a';ui.run("setQueueFilter('resolve_uncertainty')");
  assert.equal(ui.run('state.selected'),'b');assert.equal(ui.run('state.reviews.a.note'),'Draft for a');
  assert.equal(ui.get('detail-title').textContent,'b');
  ui.run("state.report.zones[1].status='inspect_water';setQueueFilter('resolve_uncertainty')");
  assert.equal(ui.run('state.selected'),null);assert.equal(ui.get('zone-detail').hidden,true);
});

test('save and continue does not count note-only work as a completed decision',async()=>{
  const ui=await reviewUI();ui.get('review-note').value='Need local context';ui.get('save-review').click();
  assert.equal(ui.run('state.selected'),'a');assert.match(ui.get('message').textContent,/note alone/);
  ui.get('review-outcome').value='follow_up';ui.get('save-review').click();
  assert.equal(ui.run('state.selected'),'b');assert.equal(ui.run('state.reviews.a.note'),'Need local context');
  ui.get('review-outcome').value='false_alarm';ui.get('save-review').click();
  assert.match(ui.get('message').textContent,/Every zone has/);
  assert.equal(ui.get('next-zone').disabled,true);
});

test('export includes versioned guidance but restoration still uses original evidence',async()=>{
  const ui=await reviewUI();ui.get('export-button').click();
  const output=JSON.parse(await ui.captured.blob.text());
  assert.equal(output.review_guidance.policy,'evidence-review-order-v1');
  assert.equal(output.review_guidance.total,2);
  assert.doesNotThrow(()=>model.restoreReviews(ui.context.fixture,output));
});

test('guided workspace hides stale result explanation when cleared',async()=>{
  const ui=await reviewUI();ui.run('render()');
  assert.equal(ui.get('analysis-content').hidden,false);assert.equal(ui.get('getting-started').hidden,true);
  ui.run('clearReport()');
  assert.equal(ui.get('analysis-content').hidden,true);assert.equal(ui.get('getting-started').hidden,false);
});

test('loading the observation library never starts an analysis automatically',async()=>{
  const ui=await reviewUI(),calls=[];
  ui.context.fetch=async url=>{calls.push(url);return {ok:true,json:async()=>[{id:'india',title:'India',date:'2020-01-10',available:true}]};};
  await ui.run('init()');
  assert.deepEqual(calls,['/api/examples']);assert.equal(ui.run('state.report===fixture'),true);
  assert.equal(ui.get('try-example').disabled,false);
});

test('practice summaries retain synthetic and evidence-limit disclosures',()=>{
  const report={summary:{water_observed_ha:1},reference:null,lab:{kind:'synthetic'},zones:[{decision:{level:'insufficient_evidence'}}]};
  const explanation=model.sceneExplanation(report);
  assert.match(explanation.title,/Practice result/);
  assert.match(explanation.detail,/not an actual satellite observation/);
  assert.match(explanation.detail,/1 review zone/);
});

test('no installed imagery still offers practice and does not request missing files',async()=>{
  const ui=await reviewUI(),calls=[];
  ui.context.fetch=async url=>{calls.push(url);return {ok:true,json:async()=>[{id:'india',title:'India',date:'2020-01-10',available:false}]};};
  await ui.run('init()');
  assert.equal(ui.get('try-example').disabled,true);
  assert.equal(ui.get('try-practice').disabled,false);
  assert.match(ui.get('message').textContent,/Try without files/);
  ui.get('examples').children[0].click();
  assert.deepEqual(calls,['/api/examples']);
  assert.equal(ui.run('state.report===fixture'),true);
  assert.match(ui.get('message').textContent,/not installed/);
});

test('practice entry uses generated lab case and preserves replacement guard',async()=>{
  const ui=await reviewUI();
  ui.run('analyze=async()=>{window.practiceRequested=state.lab;}');
  ui.get('review-note').value='Keep this draft';ui.captured.confirm=false;
  ui.get('try-practice').click();
  assert.equal(ui.run('window.practiceRequested'),undefined);
  assert.equal(ui.run('state.report===fixture'),true);
  ui.captured.confirm=true;ui.get('try-practice').click();
  assert.equal(ui.run('window.practiceRequested'),'new-water');
  assert.equal(ui.run('state.example'),null);
  assert.equal(ui.run('state.upload'),null);
});

test('practice cannot replace an in-flight request',async()=>{
  const ui=await reviewUI();ui.run('state.controller=new AbortController();busy(true)');
  assert.equal(ui.get('try-practice').disabled,true);
  ui.run("openLabCase('new-water')");
  assert.equal(ui.run('state.example'),'original');
  ui.run('state.controller=null;busy(false)');
  assert.equal(ui.get('try-practice').disabled,false);
});

test('switching detector reruns the same observation and names the detector in the request',async()=>{
  const ui=await reviewUI();ui.run("state.acceptedInputs.detector='learned'");
  const replacement=structuredClone(ui.run('JSON.parse(JSON.stringify(state.report))'));replacement.engine.policy='other-policy';
  const calls=[];ui.context.fetch=async url=>{calls.push(url);return {ok:true,json:async()=>replacement};};
  ui.get('detector-select').value='threshold';
  await ui.get('detector-select').listeners.change();
  assert.deepEqual(calls,['/api/examples/original/analyze?detector=threshold']);
  assert.equal(ui.run('state.report.engine.policy'),'other-policy');
  assert.equal(ui.run('state.acceptedInputs.detector'),'threshold');
});
test('a declined or failed detector switch keeps the previous result, notes and detector together',async()=>{
  const ui=await reviewUI();ui.run("state.acceptedInputs.detector='learned'");
  ui.get('review-note').value='Keep me';ui.get('detector-select').value='threshold';
  await ui.get('detector-select').listeners.change();
  assert.equal(ui.captured.confirmCalls,1);assert.equal(ui.get('detector-select').value,'learned');
  ui.captured.confirm=true;ui.get('detector-select').value='threshold';
  ui.context.fetch=async()=>({ok:false,json:async()=>({detail:'Detector unavailable.'})});
  await ui.get('detector-select').listeners.change();
  assert.equal(ui.get('detector-select').value,'learned');
  assert.equal(ui.run('state.report===fixture'),true);assert.equal(ui.run('state.reviews.a.note'),'Keep me');
  assert.match(ui.get('message').textContent,/Detector unavailable/);
});

test('experimental detector results carry a visible dry-is-not-clear warning',()=>{
  const report={summary:{water_observed_ha:0},zones:[],engine:{policy:'surface-water-unet-v2'}};
  assert.match(model.sceneExplanation(report).detail,/do not read areas without a signal as clear/);
  report.engine.policy='surface-water-screen-v1';
  assert.doesNotMatch(model.sceneExplanation(report).detail,/Experimental/);
});

function visitReport(...fields){
  return {sample:false,times:['2025-08-15T13:03:29Z','2025-08-27T13:03:29Z'],fields:fields.map((field,index)=>({rank:index+1,id:'A',group:'visit',
    area_ha:4,peak_flooded_ha:1.2,passes_flooded:1,reason:'Flood water on 1 of 2 passes.',lat:31.2,lon:75.1,
    passes:[{state:'flood',flooded_share:.3},{state:'unknown',flooded_share:0}],...field}))};
}
test('visit list CSV carries the ranking, coordinates, every pass and a blank findings column',()=>{
  const [header,row,...rest]=model.visitCsv(visitReport({})).split('\r\n');
  assert.equal(header,'\ufeffrank,field,advice,why,area_ha,peak_flooded_ha,flood_water_distance_m,latitude,longitude,2025-08-15,2025-08-27,found_on_visit');
  assert.equal(row,'1,A,Visit,Flood water on 1 of 2 passes.,4,1.2,,31.2,75.1,30% flooded,cannot tell,');
  assert.deepEqual(rest,['']);
});
test('visit list CSV gives the distance to flood water for fields that cannot be judged',()=>{
  const rows=model.visitCsv(visitReport({group:'cannot_tell',flood_distance_m:60},{group:'cannot_tell',flood_distance_m:0},{group:'cannot_tell',flood_distance_m:null})).split('\r\n').slice(1,4);
  assert.deepEqual(rows.map(row=>row.split(',')[6]),['60','0','']);
});
test('visit list CSV quotes separators and cannot start a spreadsheet formula from a field name',()=>{
  const rows=model.visitCsv(visitReport({id:'=HYPERLINK("x")'},{id:'North, "old"'},{id:'-5'},{id:' @cmd'})).split('\r\n');
  assert.ok(rows[1].startsWith(`1,"'=HYPERLINK(""x"")",`));assert.ok(rows[2].startsWith('2,"North, ""old""",'));
  assert.ok(rows[3].startsWith("3,'-5,"));assert.ok(rows[4].startsWith("4,' @cmd,"));
});
test('visit list CSV labels example fields on every row',()=>{
  const rows=model.visitCsv({...visitReport({},{id:'B'}),sample:true}).trim().split('\r\n');
  assert.equal(rows.length,3);assert.ok(rows.slice(1).every(row=>row.endsWith(',example field - not your own')));
});
test('visit list CSV says when a pass did not cover the field',()=>{
  const passes=[{state:'not_covered',flooded_share:0},{state:'clear',flooded_share:0}];
  assert.match(model.visitCsv(visitReport({passes})),/,not covered,no flood,/);
});
test('visit list CSV keeps negative coordinates as numbers',()=>{
  assert.match(model.visitCsv(visitReport({lat:-1.25,lon:-0.39})),/,-1.25,-0.39,/);
});

const DAYS=['2026-08-07','2026-08-13','2026-08-19'];
const seen=(...states)=>states.map((state,index)=>({state,time:`${DAYS[index]}T00:18:00Z`,flooded_share:state==='flood'?.5:0}));
test('what changed compares the last two passes that covered a field',()=>{
  assert.equal(model.fieldChange({passes:seen('clear','clear','flood')}),'new');
  assert.equal(model.fieldChange({passes:seen('clear','flood','clear')}),'gone');
  assert.equal(model.fieldChange({passes:seen('clear','flood','not_covered')}),'new');
  for(const states of [['clear','flood','flood'],['flood','clear','clear'],['clear','unknown','flood'],['clear','flood','unknown'],['flood'],['not_covered']])
    assert.equal(model.fieldChange({passes:seen(...states)}),null,states.join());
});
test('the age of a satellite pass is given in plain words',()=>{
  const now=Date.parse('2026-08-19T12:00:00Z'),ago=time=>model.passAge(time,now);
  assert.equal(ago('2026-08-19T11:40:00Z'),'less than an hour ago');
  assert.equal(ago('2026-08-19T10:50:00Z'),'1 hour ago');
  assert.equal(ago('2026-08-19T06:10:00Z'),'5 hours ago');
  assert.equal(ago('2026-08-17T11:00:00Z'),'2 days ago');
  assert.equal(ago('2026-08-05T11:00:00Z'),'14 days ago');
});
test('the headline answers which fields need a visit and never calls the rest dry',()=>{
  const answer=(...groups)=>model.headline({fields:groups.map(group=>({group,passes:[{state:group==='visit'?'flood':'clear'}]}))});
  assert.deepEqual(answer('visit','visit','cannot_tell','no_flood_seen'),{title:'2 of 4 fields had flood water',
    detail:'Visit these first. The satellite can’t tell for 1 more, so call or visit to find out.'});
  assert.deepEqual(answer('visit','no_flood_seen'),{title:'1 of 2 fields had flood water',detail:'Visit this one first.'});
  assert.deepEqual(answer('cannot_tell','cannot_tell'),{title:'No flood water seen on 2 fields',
    detail:'That does not prove they stayed dry. The satellite can’t tell for any of them, so call or visit to find out.'});
  assert.match(answer('cannot_tell','no_flood_seen').detail,/can’t tell for 1 of them/);
  assert.deepEqual(answer('no_flood_seen'),{title:'No flood water seen on 1 field',detail:'That does not prove it stayed dry.'});
});
test('fields that only our model found are counted, and a missing model is said plainly',()=>{
  const field=(...only)=>({group:'visit',passes:only.map(only_model=>({state:'flood',flooded_share:.4,only_model}))});
  const detail=(...fields)=>model.headline({fields}).detail;
  assert.equal(detail(field(true),field(true,false)),'Visit these first. Our model found 1 of them, where Copernicus marked no flood.');
  assert.equal(detail(field(true)),'Visit this one first. Our model found it, where Copernicus marked no flood.');
  assert.equal(model.seenText(field(true).passes[0]),'40% flooded, seen only by our model');
  assert.match(model.visitCsv(visitReport(field(true,false))),/,40% flooded \(our model only\),40% flooded,/);
  const note=(...model_ran)=>model.modelNote({model_ran,times:model_ran.map(()=>'2026-08-07T05:49:00+05:30')});
  assert.deepEqual([note(true,true),note(false,true),note(false,false)],['','Our model had no radar image for 1 of 2 passes; those use the Copernicus map only.','Our model could not run this time, so this uses the Copernicus maps only.']);
});
test('a check outside the months our model was tested on says so',()=>{
  const note=(time,ran=true)=>model.modelNote({model_ran:[ran,true],times:[time,'2026-08-07T05:49:00+05:30']});
  for(const time of ['2026-05-31T05:49:00+05:30','2026-11-01T05:49:00+05:30'])assert.match(note(time),/^Our model was tested on June to October/);
  for(const time of ['2026-06-01T05:49:00+05:30','2026-10-31T05:49:00+05:30'])assert.equal(note(time),'');
  assert.doesNotMatch(note('2026-12-01T05:49:00+05:30',false),/tested/);
});
test('a live check says how old the map is and what changed since the pass before',()=>{
  const now=Date.parse('2026-08-19T06:18:00Z'),report={times:DAYS.map(day=>`${day}T00:18:00Z`),fields:[
    {group:'visit',passes:seen('clear','clear','flood')},{group:'visit',passes:seen('clear','flood','clear')},{group:'visit',passes:seen('flood','flood','flood')}]};
  assert.equal(model.liveStatus(report,now),'Latest satellite pass: 19 Aug, 6 hours ago. 2 fields were flooded when last seen, 1 of them newly. Flood is no longer seen on 1 field.');
  assert.equal(model.liveStatus({...report,fields:report.fields.slice(2)},now+5*864e5),
    'Latest satellite pass: 19 Aug, 5 days ago. 1 field was flooded when last seen. Water may have moved since then.');
  assert.equal(model.liveStatus({...report,fields:[{group:'cannot_tell',passes:seen('unknown','unknown','unknown')}]},now),'Latest satellite pass: 19 Aug, 6 hours ago.');
});
test('each satellite pass counts every field once, by what was seen on it',()=>{
  const report={fields:[{passes:seen('flood','unknown')},{passes:seen('flood','clear')},{passes:seen('unknown','not_covered')}]};
  assert.deepEqual(model.passCounts(report,0),{flood:2,unknown:1,clear:0,not_covered:0});
  assert.deepEqual(model.passCounts(report,1),{flood:0,unknown:1,clear:1,not_covered:1});
});
test('dates are read as the service wrote them, whatever zone the browser is in',()=>{
  assert.equal(model.day('2025-08-28T05:20:00+05:30'),'28 Aug');assert.equal(model.day('2025-09-01T00:10:00+05:30'),'1 Sep');
});
test('the period names each year once and counts the passes',()=>{
  const period=(...days)=>model.period({times:days.map(day=>`${day}T05:49:54+05:30`)});
  assert.equal(period('2021-08-07','2021-08-16','2021-08-31'),'7 Aug to 31 Aug 2021, 3 satellite passes');
  assert.equal(period('2020-12-28','2021-01-03'),'28 Dec 2020 to 3 Jan 2021, 2 satellite passes');
  assert.equal(period('2021-08-07'),'7 Aug 2021, 1 satellite pass');
});
test('a list row gives the size and the one fact that places the field',()=>{
  const note=field=>model.rowNote({area_ha:.25,...field});
  assert.equal(note({group:'visit',passes:seen('flood','flood','unknown')}),'0.25 ha, last seen 13 Aug');
  assert.equal(note({group:'visit',passes:seen('clear','flood','not_covered')}),'0.25 ha, still flooded 13 Aug');
  assert.equal(note({group:'cannot_tell',flood_distance_m:2200,passes:seen('unknown')}),'0.25 ha, water 2.2\u00a0km away');
  assert.equal(note({group:'cannot_tell',flood_distance_m:60,passes:seen('unknown')}),'0.25 ha, water 60\u00a0m away');
  assert.equal(note({group:'cannot_tell',flood_distance_m:0,passes:seen('unknown')}),'0.25 ha, water at its edge');
  assert.equal(note({group:'cannot_tell',flood_distance_m:null,passes:seen('unknown')}),'0.25 ha, no water mapped nearby');
  assert.equal(note({group:'no_flood_seen',area_ha:3.36,passes:seen('clear','clear')}),'3.4 ha, no flood on 2 passes');
});
test('a pass that saw only part of the map says so next to its count',()=>{
  const report={covered_share:[1,.62],fields:[{passes:seen('flood','not_covered')},{passes:seen('unknown','flood')}]};
  assert.equal(model.passNote(report,0),'1 of 2 fields flooded');
  assert.equal(model.passNote(report,1),'1 of 2 fields flooded. This pass saw 62% of the map.');
});
test('what one pass says about one field never reads as dry unless it was checked',()=>{
  const say=(state,flooded_share=0)=>model.seenText({state,flooded_share});
  assert.deepEqual([say('flood',.254),say('unknown'),say('not_covered'),say('clear')],['25% flooded','can’t tell','not seen that day','no flood seen']);
});
test('the chart scale is three round steps that hold the largest flood',()=>{
  assert.deepEqual([158.58,0,.4,3,1200].map(model.chartStep),[60,1,.15,1,400]);
  for(const most of [.04,7,19.9,61,333,5120]){const step=model.chartStep(most);assert.ok(step*3>=most&&step*3<most*1.7,`${most}: ${step}`);}
});

const {bounds,cover,hold,aim,clusters,FieldMap}=require('../watertrace/static/map.js');
const view={width:1000,height:500,under:0,size:[1000,1000]};
test('the photo always fills the window, however far the map is dragged or zoomed out',()=>{
  assert.equal(cover(view),1);
  assert.deepEqual(hold({s:1,x:-900,y:5000},view),{s:1,x:500,y:750});
  assert.deepEqual(hold({s:.1,x:500,y:500},view),{s:1,x:500,y:500});
  assert.deepEqual(hold({s:4,x:0,y:1000},view),{s:4,x:125,y:937.5});
});
test('a sheet over the bottom of a phone screen still lets the lowest field rise above it',()=>{
  const phone={width:400,height:800,under:400,size:[1000,1000]};
  assert.equal(cover(phone),.4);
  assert.equal(hold({s:1,x:500,y:5000},phone).y,1000);
});
test('fields are framed inside the space the panels leave free',()=>{
  const free={l:400,r:0,t:0,b:100},camera=aim([600,400,700,440],{...view,size:[2000,2000]},free,9,1);
  assert.equal(camera.s,6);
  const left=(600-camera.x)*camera.s+500,right=(700-camera.x)*camera.s+500,middle=(420-camera.y)*camera.s+250;
  assert.deepEqual([left,right,middle].map(Math.round),[400,1000,200]);
  assert.equal(aim([650,420,650,420],{...view,size:[2000,2000]},free,9,1).s,9);
});
test('pins that would overlap become one, led by the field that comes first',()=>{
  const at={A:[0,0],B:[30,10],C:[80,0],D:[30,40]};
  assert.deepEqual(clusters(Object.keys(at),name=>at[name]).map(group=>group.items.join('')),['AB','C','D']);
});
test('the box around fields spans every outline, holes and all',()=>{
  assert.deepEqual(bounds([{rings:[[[1,2],[5,2],[5,9]]]},{rings:[[[0,4],[3,4]],[[2,20],[2,21]]]}]),[0,2,5,21]);
});
test('going back to a date while the next one loads keeps the first date',async()=>{
  let loaded;const map=Object.assign(Object.create(FieldMap.prototype),{pass:0,next:0,report:{times:[1,2,3]},water:pass=>pass===1?new Promise(done=>{loaded=done;}):Promise.resolve()});
  const forward=map.to(1);
  map.to(0);loaded();await forward;
  assert.equal(map.pass,0);
});
