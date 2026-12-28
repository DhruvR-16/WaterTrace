(function(root) {
  'use strict';
  /* A map of one satellite photo with flood water, field outlines and numbered pins.
     Positions are in 20 m map pixels. A camera is the map pixel at the middle of the window and its scale. */
  const MOST = 14, FIELD_LINES = 2.6, WATER = ['flood','unknown'];

  function bounds(fields) {
    const points = fields.flatMap(field=>field.rings.flat()), xs = points.map(p=>p[0]), ys = points.map(p=>p[1]);
    return [Math.min(...xs),Math.min(...ys),Math.max(...xs),Math.max(...ys)];
  }
  // view: window width and height, the height hidden under a bottom sheet, and the map size.
  const cover = view => Math.max(view.width/view.size[0],(view.height-view.under)/view.size[1]);
  function hold(camera, view) {
    const s = Math.max(camera.s,cover(view)), across = view.width/2/s, down = view.height/2/s;
    const keep = (value,from,to) => Math.min(Math.max(value,from),to);
    return {s,x:keep(camera.x,across,view.size[0]-across),y:keep(camera.y,down,view.size[1]-down+view.under/s)};
  }
  // Frame a box inside the part of the window that the panels leave free.
  function aim([left,top,right,bottom], view, free, most, room) {
    const width = view.width-free.l-free.r, height = view.height-free.t-free.b;
    const s = Math.max(cover(view),Math.min(most,width/((right-left)*room),height/((bottom-top)*room)));
    return hold({s,x:(left+right)/2-(free.l-free.r)/2/s,y:(top+bottom)/2-(free.t-free.b)/2/s},view);
  }
  function clusters(items, place) {
    const groups = [];
    for (const item of items) {
      const at = place(item), near = groups.find(group=>Math.abs(group.at[0]-at[0])<54 && Math.abs(group.at[1]-at[1])<25);
      if (near) near.items.push(item); else groups.push({at,items:[item]});
    }
    return groups;
  }

  class FieldMap {
    /* free(): space taken by panels. under(): height of a bottom sheet. label(field): words for its pin. */
    constructor(host, options) {
      Object.assign(this,options,{host,report:null,fields:[],chosen:null,pass:0,from:0,mix:1,layers:{flood:true,unknown:true},pointers:new Map()});
      this.still = matchMedia('(prefers-reduced-motion:reduce)');
      this.canvas = document.createElement('canvas');this.ink = this.canvas.getContext('2d');
      this.sheet = document.createElement('canvas');this.wash = this.sheet.getContext('2d');
      this.pins = document.createElement('div');this.pins.className = 'pins';
      host.append(this.canvas,this.pins);
      this.listen();
      new ResizeObserver(()=>this.resize()).observe(host);
    }
    load(report) {
      this.report = report;this.asked = {};this.pictures = {};this.base = null;this.pass = this.from = 0;this.mix = 1;this.chosen = null;this.fields = [];
      this.paths = new Map(report.fields.map(field=>[field,new Path2D(field.rings.map(ring=>`M${ring.join('L')}Z`).join(''))]));
      this.middles = new Map(report.fields.map(field=>{const [l,t,r,b] = bounds([field]);return [field,[(l+r)/2,(t+b)/2]];}));
      this.camera = {s:1,x:report.size[0]/2,y:report.size[1]/2};
      this.resize();
      return Promise.all([this.photo(report.images.photo),this.water(0)]).then(()=>this.draw());
    }

    /* Pictures */
    async photo(address) {
      if (!address) return;
      const image = new Image();image.src = address;await image.decode();
      const base = document.createElement('canvas'), g = base.getContext('2d');
      base.width = image.width;base.height = image.height;g.drawImage(image,0,0);
      // Quieter colours, so water and pins stand out.
      g.globalCompositeOperation = 'saturation';g.fillStyle = 'rgb(128 128 128 / .22)';g.fillRect(0,0,base.width,base.height);
      g.globalCompositeOperation = 'multiply';g.fillStyle = 'rgb(203 206 204)';g.fillRect(0,0,base.width,base.height);
      this.base = base;
    }
    water(pass) {
      const {pictures,report} = this;
      return this.asked[pass] ??= Promise.all(WATER.map(async kind=>{
        const image = new Image();image.src = report.images[kind][pass];await image.decode();return image;
      })).then(images=>pictures[pass] = images);
    }
    stripes() {
      const size = Math.round(7*this.dots), tile = document.createElement('canvas'), g = tile.getContext('2d');
      tile.width = tile.height = size;g.strokeStyle = 'rgb(255 255 255 / .25)';g.lineWidth = 1.1*this.dots;
      for (const shift of [-size,0,size]) {g.moveTo(shift-2,size+2);g.lineTo(shift+size+2,-2);}
      g.stroke();
      this.hatch = Object.assign(this.wash.createPattern(tile,'repeat'),{size});
    }

    /* Camera */
    view() {return {width:this.width,height:this.height,under:this.under(),size:this.report.size};}
    resize() {
      const box = this.host.getBoundingClientRect();
      this.width = box.width;this.height = box.height;this.dots = window.devicePixelRatio || 1;
      for (const canvas of [this.canvas,this.sheet]) {canvas.width = Math.round(box.width*this.dots);canvas.height = Math.round(box.height*this.dots);}
      if (!this.report || !box.width) return;
      this.stripes();this.camera = hold(this.camera,this.view());this.render();
    }
    show(fields, most=9, room=1.25, time=900) {if (fields.length) this.fly(aim(bounds(fields),this.view(),this.free(),most,room),time);}
    zoom(factor) {this.fly(this.limit({...this.camera,s:this.camera.s*factor}),300);}
    limit(camera) {const view = this.view();return hold({...camera,s:Math.min(Math.max(MOST,cover(view)),camera.s)},view);}
    fly(to, time) {
      const from = {...this.camera}, start = performance.now(), swell = Math.log(to.s/from.s);
      cancelAnimationFrame(this.flight);
      if (!time || this.still.matches) {this.camera = to;this.draw();return;}
      const step = now => {
        const t = Math.min(1,(now-start)/time), ease = t<.5?4*t**3:1-(2-2*t)**3/2, s = from.s*Math.exp(swell*ease);
        const part = Math.abs(swell)<1e-3 ? ease : (1/from.s-1/s)/(1/from.s-1/to.s);  // Straight on screen while the scale changes.
        this.camera = hold({s,x:from.x+(to.x-from.x)*part,y:from.y+(to.y-from.y)*part},this.view());
        this.render();
        if (t<1) this.flight = requestAnimationFrame(step);
      };
      this.flight = requestAnimationFrame(step);
    }
    async to(pass) {
      this.next = pass;  // Also when it is already shown: an earlier request may still be loading.
      if (pass===this.pass) return;
      await Promise.all([this.water(this.pass),this.water(pass)]);
      if (this.next!==pass) return;
      this.from = this.pass;this.pass = pass;
      cancelAnimationFrame(this.fade);
      const start = performance.now(), time = this.still.matches?0:700;
      const step = now => {this.mix = time?Math.min(1,(now-start)/time):1;this.render();if (this.mix<1) this.fade = requestAnimationFrame(step);};
      step(start);
      if (pass+1<this.report.times.length) this.water(pass+1);  // Ready for the replay.
    }

    /* Drawing */
    draw() {cancelAnimationFrame(this.frame);this.frame = requestAnimationFrame(()=>this.render());}
    spot([x,y]) {return [(x-this.camera.x)*this.camera.s+this.width/2,(y-this.camera.y)*this.camera.s+this.height/2];}
    render() {
      if (!this.report || !this.width) return;
      const {ink,wash,dots} = this, [left,top] = this.spot([0,0]), [across,down] = this.report.size.map(side=>side*this.camera.s);
      const put = (g,image,alpha=1) => {g.globalAlpha = alpha;g.drawImage(image,left,top,across,down);g.globalAlpha = 1;};
      const clean = g => {g.setTransform(1,0,0,1,0,0);g.globalCompositeOperation = 'source-over';g.clearRect(0,0,this.canvas.width,this.canvas.height);g.setTransform(dots,0,0,dots,0,0);g.imageSmoothingQuality = 'high';};
      const flatten = () => {ink.setTransform(1,0,0,1,0,0);ink.drawImage(this.sheet,0,0);ink.setTransform(dots,0,0,dots,0,0);};
      const now = this.pictures[this.pass], before = this.pictures[this.from];
      clean(ink);
      if (this.base) put(ink,this.base);
      if (now && this.layers.flood) {
        clean(wash);wash.globalCompositeOperation = 'lighter';  // Adds up to a true fade, with no dip where both are wet.
        if (this.mix<1) put(wash,before[0],1-this.mix);
        put(wash,now[0],this.mix);
        flatten();
      }
      if (now && this.layers.unknown) {
        clean(wash);put(wash,now[1]);
        const {size} = this.hatch;
        wash.globalCompositeOperation = 'source-in';wash.setTransform(1,0,0,1,left*dots%size,top*dots%size);
        wash.fillStyle = this.hatch;wash.fillRect(-size,-size,this.sheet.width+2*size,this.sheet.height+2*size);
        flatten();
      }
      if (this.camera.s>FIELD_LINES) this.outlines(ink,left,top,this.camera.s,dots,this.report.fields);
      this.mark();
    }
    outlines(g, left, top, s, dots, fields) {
      g.setTransform(dots*s,0,0,dots*s,left*dots,top*dots);
      for (const field of fields) {
        g.lineWidth = (field===this.chosen?2.5:1.25)/s;g.strokeStyle = field===this.chosen?'#fff':'rgb(255 255 255 / .8)';
        g.stroke(this.paths.get(field));
      }
    }
    mark() {
      const groups = clusters(this.fields,field=>this.spot(this.middles.get(field))), lift = this.camera.s>FIELD_LINES?22:0;
      const key = groups.map(group=>group.items.map(field=>field.rank)).join('|')+`>${this.chosen?.rank}`;
      if (key!==this.key) {
        this.key = key;this.onHover([]);  // The pin under the mouse may be gone.
        this.pins.replaceChildren(...groups.map(({items})=>{
          const pin = document.createElement('button'), face = document.createElement('span'), one = items.length===1;
          pin.type = 'button';pin.className = `pin ${items[0].group}${one?'':' many'}${items.includes(this.chosen)?' on':''}`;
          face.textContent = one?items[0].rank:`${items.length} fields`;
          pin.setAttribute('aria-label',one?this.label(items[0]):`${items.length} fields here. Zoom in.`);
          pin.append(face);pin.fields = items;
          pin.addEventListener('click',()=>one?this.onPick(items[0]):this.show(items,9,2));
          pin.addEventListener('mouseenter',()=>this.onHover(items));pin.addEventListener('mouseleave',()=>this.onHover([]));
          return pin;
        }));
      }
      groups.forEach(({at},index)=>{this.pins.children[index].style.transform = `translate(${at[0]}px,${at[1]-lift}px)`;});
    }
    glow(field) {for (const pin of this.pins.children) pin.classList.toggle('hot',pin.fields.includes(field));}
    // One small picture of a field on one pass.
    async crop(field, pass, side, span=34) {
      const images = await this.water(pass), canvas = document.createElement('canvas'), g = canvas.getContext('2d'), dots = 2;
      const s = side/span, [x,y] = this.middles.get(field), left = side/2-x*s, top = side/2-y*s, [across,down] = this.report.size.map(length=>length*s);
      canvas.width = canvas.height = side*dots;g.scale(dots,dots);g.imageSmoothingQuality = 'high';
      g.drawImage(images[1],left,top,across,down);
      g.globalCompositeOperation = 'source-in';g.fillStyle = this.hatch;g.fillRect(0,0,side,side);
      g.globalCompositeOperation = 'destination-over';g.drawImage(images[0],left,top,across,down);
      if (this.base) g.drawImage(this.base,left,top,across,down);
      g.globalCompositeOperation = 'source-over';
      this.outlines(g,left,top,s,dots,[field]);
      return canvas;
    }

    /* Mouse and touch: drag, wheel, pinch, and a click on an outline */
    listen() {
      const {canvas,pointers} = this, at = event => {const box = canvas.getBoundingClientRect();return [event.clientX-box.left,event.clientY-box.top];};
      const middle = () => {const all = [...pointers.values()];return [0,1].map(axis=>all.reduce((sum,point)=>sum+point[axis],0)/all.length);};
      const gap = () => {const [a,b] = [...pointers.values()];return b?Math.hypot(a[0]-b[0],a[1]-b[1]):0;};
      const zoomAt = ([x,y],factor) => {
        const {camera} = this, s = this.limit({...camera,s:camera.s*factor}).s, dx = x-this.width/2, dy = y-this.height/2;
        this.camera = hold({s,x:camera.x+dx/camera.s-dx/s,y:camera.y+dy/camera.s-dy/s},this.view());
      };
      canvas.addEventListener('pointerdown',event=>{
        if (!this.report || event.button) return;
        canvas.setPointerCapture(event.pointerId);cancelAnimationFrame(this.flight);
        pointers.set(event.pointerId,at(event));this.moved = pointers.size>1?99:0;
      });
      canvas.addEventListener('pointermove',event=>{
        if (!pointers.has(event.pointerId)) return;
        const before = middle(), wide = gap();
        pointers.set(event.pointerId,at(event));
        const after = middle(), {s} = this.camera;
        this.moved += Math.hypot(after[0]-before[0],after[1]-before[1]);
        this.camera = hold({s,x:this.camera.x-(after[0]-before[0])/s,y:this.camera.y-(after[1]-before[1])/s},this.view());
        if (wide) zoomAt(after,gap()/wide);
        this.draw();
      });
      canvas.addEventListener('pointerup',event=>{
        if (pointers.delete(event.pointerId) && !pointers.size && this.moved<5) this.press(at(event));
      });
      canvas.addEventListener('pointercancel',event=>pointers.delete(event.pointerId));
      canvas.addEventListener('wheel',event=>{
        event.preventDefault();
        if (!this.report) return;
        cancelAnimationFrame(this.flight);zoomAt(at(event),Math.exp(-event.deltaY*.002));this.draw();
      },{passive:false});
    }
    press([x,y]) {
      if (this.camera.s<=FIELD_LINES) return;
      const [left,top] = this.spot([0,0]), {s} = this.camera;
      this.ink.setTransform(1,0,0,1,0,0);
      const field = this.report.fields.find(one=>this.ink.isPointInPath(this.paths.get(one),(x-left)/s,(y-top)/s,'evenodd'));
      if (field) this.onPick(field);
    }
  }

  const api = {bounds,cover,hold,aim,clusters,FieldMap};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.WaterTraceMap = api;
})(typeof window !== 'undefined' ? window : globalThis);
