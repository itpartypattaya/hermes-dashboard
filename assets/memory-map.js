/* Memory map view (gen_memory_map.py): its pages and the drawing of the connections. Inlined only when
   views.memory_map is on. Plain ES5 like the rest of the page, no library, no request. Stored text is only ever put
   in as text.
   In a separate installation the map has an address, #mmap/<page>. Inside Hermes it is in
   a frame without an address, a "Back" and a scrollbar: the page that is open is kept here, and Hermes is asked to scroll. */
(function(){
  var root = document.getElementById("v-mmap"); if(!root) return;
  var inside = !!window.hdFrame, here = "#mmap", left = {}, followed = "";
  function address(){ return inside ? here : location.hash; }
  function all(sel, el){ return [].slice.call((el || root).querySelectorAll(sel)); }

  /* ── pages: #mmap/<page>, #mmap/graph/<id> ── */
  var pages = all(".mm-pg"), links = all(".mm-nav a"), graph = null;
  var MOVED = {ents: "home", conflicts: "pending", weak: "pending", removed: "week"};   // addresses of the first version
  function open(path){
    var bits = path.split("/"), pg = MOVED[bits[0]] || bits[0];
    if(!pages.some(function(p){ return p.getAttribute("data-pg") === pg; })) pg = "home";
    var nav = /^([ef]\d+|loose)$/.test(pg) ? "home" : pg;
    pages.forEach(function(p){ p.classList.toggle("on", p.getAttribute("data-pg") === pg); });
    links.forEach(function(a){
      var on = a.getAttribute("data-pg") === nav, bar = a.parentNode; a.classList.toggle("on", on);
      if(on) bar.scrollLeft += a.getBoundingClientRect().left - bar.getBoundingClientRect().left - (bar.clientWidth - a.offsetWidth) / 2;
    });
    if(pg === "graph"){ graph = graph || makeGraph(root.querySelector(".mm-gr")); if(graph) graph.show(bits[1] || ""); }
  }
  function route(){
    var h = (address() || "").replace("#", "");
    if(h !== "mmap" && h.indexOf("mmap/") !== 0){
      // "Back" from the map to another view: the base script reads the hash only on load, so switch here
      if(root.classList.contains("on") && /^[a-z]+$/.test(h) && document.getElementById("v-" + h)){
        all(".view", document).forEach(function(v){ v.classList.toggle("on", v.id === "v-" + h); });
        all("[data-v]", document).forEach(function(b){ b.classList.toggle("on", b.getAttribute("data-v") === h); });
      }
      return false;
    }
    all(".view", document).forEach(function(v){ v.classList.toggle("on", v.id === "v-mmap"); });
    all("[data-v]", document).forEach(function(b){ b.classList.toggle("on", b.getAttribute("data-v") === "mmap"); });
    open(h.slice(5) || "home");
    return true;
  }
  // a followed link opens its page from the top; "Back" (inside Hermes the link "←") returns to the place in the list it was followed from
  if(inside) document.addEventListener("click", function(e){
    var a = e.target.closest && e.target.closest('a[href^="#mmap"]');
    if(!a) return;
    e.preventDefault();
    if(root.contains(a)) left[here] = a;      // not a link of another tab
    here = a.getAttribute("href").replace("/home", "");      // one page, two addresses
    route(); hdFrame.went("mmap", a.classList.contains("mm-back") && left[here] || root);
  });
  else root.addEventListener("click", function(e){
    var a = e.target.closest && e.target.closest('a[href^="#mmap"]');
    if(a && !e.ctrlKey && !e.metaKey && !e.shiftKey){ left[location.hash] = scrollY; followed = a.getAttribute("href"); }
  });
  if(!inside) addEventListener("hashchange", function(){
    if(route()) scrollTo({top: followed === location.hash ? 0 : left[location.hash] || 0, behavior: "instant"});
    followed = "";
  });
  all('[data-v="mmap"]', document).forEach(function(b){ b.addEventListener("click", function(){ open("home"); }); });

  /* ── connections ── */
  function makeGraph(box){
    if(!box) return null;
    var NS = "http://www.w3.org/2000/svg", cv = box.querySelector(".mm-cv"), tip = box.querySelector(".mm-tip"),
        head = box.querySelector(".mm-gt"), list = box.querySelector(".mm-gl"), rows = all("li", list),
        nodes = [], by = {}, edges = [], W = 0, H = 0, view = {k: 1, x: 0, y: 0}, chosen = null, timer = 0, heat = 0, held = null,
        TOP = 58;   // the zoom buttons' strip
    function el(name, attrs, parent){
      var e = document.createElementNS(NS, name);
      for(var k in attrs) e.setAttribute(k, attrs[k]);
      if(parent) parent.appendChild(e);
      return e;
    }
    function ids(li, key){ return (li.getAttribute("data-" + key) || "").split(" ").filter(Boolean); }
    var svg = el("svg", {"class": "mm-g"}), stage = el("g", {}, svg), lines = el("g", {}, stage), dots = el("g", {}, stage);
    cv.insertBefore(svg, cv.firstChild); cv.hidden = false;

    all(".mm-gh li", box).forEach(function(li){
      var name = li.textContent, n = {id: li.getAttribute("data-n"), hub: true, kind: li.getAttribute("data-k"), text: name, near: {}, deg: 0};
      nodes.push(n); by[n.id] = n;
    });
    rows.forEach(function(li){
      var n = {id: li.getAttribute("data-n"), hub: false, kind: ids(li, "s").join(" "), row: li, r: 5.5, near: {}, deg: 0,
               text: li.querySelector("a").textContent};
      nodes.push(n); by[n.id] = n;
    });
    rows.forEach(function(li){
      var f = by[li.getAttribute("data-n")];
      function tie(id, cls){
        var o = by[id]; if(!o || f.near[id]) return;
        f.near[id] = o.near[f.id] = cls || "l"; f.deg++; o.deg++;
        edges.push({a: f, b: o, cls: cls, el: el("line", {"class": "e " + cls}, lines)});
      }
      ids(li, "x").forEach(function(id){ tie(id, "odd"); });
      ids(li, "r").forEach(function(id){ tie(id, "odd"); });
      ids(li, "l").forEach(function(id){ tie(id, ""); });
    });
    nodes.forEach(function(n){
      n.el = el("g", {"class": "n " + (n.hub ? "hub " : "fact ") + n.kind}, dots);
      if(n.hub){
        n.r = 8 + 3.2 * Math.sqrt(n.deg);
        n.el.setAttribute("tabindex", "0"); n.el.setAttribute("role", "button"); n.el.setAttribute("aria-label", n.text);
        n.el.addEventListener("keydown", function(e){ if(e.key === "Enter" || e.key === " "){ e.preventDefault(); choose(n.id); } });
      }
      el("circle", {r: n.r}, n.el);
      if(n.hub){
        n.label = el("text", {y: n.r + 16}, n.el);
        n.label.textContent = n.text.length > 24 ? n.text.slice(0, 23) + "…" : n.text;
      }
    });

    /* Where things go: names push each other apart, a fact is held by its names, and nothing may lie on a name's
       label. Starts from a spiral, not from chance, so the same memory gives the same picture. */
    function place(){
      var hubs = nodes.filter(function(n){ return n.hub; }), seen = {};
      hubs.forEach(function(n, i){
        var a = i * 2.39996, d = Math.sqrt((i + .4) / hubs.length);
        n.x = W / 2 + Math.cos(a) * d * W * .4; n.y = H / 2 + Math.sin(a) * d * H * .4; n.vx = n.vy = 0;
        n.w = Math.max(n.r, n.label.getComputedTextLength() / 2) + 5;
      });
      nodes.forEach(function(n){
        if(n.hub) return;
        var home = null; for(var id in n.near) if(by[id].hub){ home = by[id]; break; }
        var k = seen[home.id] = (seen[home.id] || 0) + 1, a = k * 2.39996;
        n.x = home.x + Math.cos(a) * (home.r + 22); n.y = home.y + Math.sin(a) * (home.r + 22); n.vx = n.vy = 0; n.w = n.r;
      });
    }
    function step(h){
      var i, j, a, b, dx, dy, d, f, n = nodes.length;
      for(i = 0; i < n; i++){
        a = nodes[i];
        if(a.hub){ a.vx += (W / 2 - a.x) * .008 * h * Math.min(1, H / W); a.vy += (H / 2 - a.y) * .008 * h * Math.min(1, W / H); }
        for(j = i + 1; j < n; j++){
          b = nodes[j]; dx = b.x - a.x; dy = b.y - a.y; d = dx * dx + dy * dy;
          if(d > 90000) continue;
          if(d < 1){ dx = (i % 3) - 1 || .5; dy = (j % 3) - 1 || .5; d = 1; }
          f = h * (a.hub && b.hub ? 26000 : a.hub || b.hub ? 700 : 260) / Math.max(d, 200); d = Math.sqrt(d);
          a.vx -= f * dx / d; a.vy -= f * dy / d; b.vx += f * dx / d; b.vy += f * dy / d;
        }
      }
      edges.forEach(function(e){
        a = e.a; b = e.b; dx = b.x - a.x; dy = b.y - a.y; d = Math.sqrt(dx * dx + dy * dy) || 1;
        var want = b.hub ? b.r + 22 + Math.sqrt(b.deg) * 6 : 34;
        f = (d - want) / d * h * (b.hub ? .35 : .12);
        a.vx += f * dx; a.vy += f * dy;
        f *= b.hub ? .12 : 1; b.vx -= f * dx; b.vy -= f * dy;
      });
      nodes.forEach(function(m){ if(m !== held){ m.x += m.vx *= .62; m.y += m.vy *= .62; } });
      apart();
    }
    function apart(){
      var i, j, a, b, dx, dy, ox, oy, d;
      function move(m, x, y){ if(m !== held){ m.x += x; m.y += y; } }
      for(i = 0; i < nodes.length; i++) for(j = i + 1; j < nodes.length; j++){
        a = nodes[i]; b = nodes[j]; if(!a.hub && b.hub){ var t = a; a = b; b = t; }
        dx = b.x - a.x; dy = b.y - a.y;
        if(Math.abs(dx) > a.w + b.w + 14 || Math.abs(dy) > 90) continue;
        d = Math.sqrt(dx * dx + dy * dy) || 1; ox = a.r + b.r + (b.hub ? 16 : a.hub ? 9 : 4) - d;
        if(ox > 0){ dx *= ox / d / 2; dy *= ox / d / 2; move(a, -dx * (b.hub ? 1 : .2), -dy * (b.hub ? 1 : .2)); move(b, dx, dy); }
        if(!a.hub) continue;
        // the label below a name is a box: another name with its own label, or a dot, leaves it by the shorter way
        dx = b.x - a.x; dy = b.y - a.y;
        var top = a.r + 1, bottom = a.r + 23, up = b.hub ? b.r + 2 : b.r + 1, down = b.hub ? b.r + 23 : b.r + 1;
        ox = a.w + b.w - Math.abs(dx); oy = Math.min(bottom - (dy - up), (dy + down) - (b.hub ? -a.r : top));
        if(ox <= 0 || oy <= 0) continue;
        if(ox < oy){ dx = (dx < 0 ? -1 : 1) * ox / 2; if(b.hub) move(a, -dx, 0); move(b, b.hub ? dx : dx * 2, 0); }
        else { dy = (bottom - (dy - up) < (dy + down) - (b.hub ? -a.r : top) ? 1 : -1) * oy / 2; if(b.hub) move(a, 0, -dy); move(b, 0, b.hub ? dy : dy * 2); }
      }
      nodes.forEach(function(m){
        if(m === held) return;
        m.x = Math.max(m.w + 6, Math.min(W - m.w - 6, m.x)); m.y = Math.max(m.r + TOP, Math.min(H - m.r - (m.hub ? 28 : 8), m.y));
      });
    }
    function draw(){
      edges.forEach(function(e){
        e.el.setAttribute("x1", e.a.x.toFixed(1)); e.el.setAttribute("y1", e.a.y.toFixed(1));
        e.el.setAttribute("x2", e.b.x.toFixed(1)); e.el.setAttribute("y2", e.b.y.toFixed(1));
      });
      nodes.forEach(function(n){ n.el.setAttribute("transform", "translate(" + n.x.toFixed(1) + " " + n.y.toFixed(1) + ")"); });
      stage.setAttribute("transform", "translate(" + view.x + " " + view.y + ") scale(" + view.k + ")");
    }
    /* The forces find who stands beside whom; the sheet is then filled edge to edge, so the labels get the room. */
    function fill(){
      var l = 1e9, t = 1e9, r = -1e9, b = -1e9;
      nodes.forEach(function(n){ l = Math.min(l, n.x - n.w); r = Math.max(r, n.x + n.w); t = Math.min(t, n.y - n.r); b = Math.max(b, n.y + n.r + (n.hub ? 24 : 0)); });
      var kx = Math.min(2.4, (W - 24) / (r - l)), ky = Math.min(2.4, (H - TOP - 16) / (b - t));
      nodes.forEach(function(n){ n.x = W / 2 + (n.x - (l + r) / 2) * kx; n.y = (H + TOP) / 2 + (n.y - (t + b) / 2) * ky; });
      for(var i = 0; i < 60; i++) apart();
    }
    function run(){
      cancelAnimationFrame(timer);
      (function tick(){
        if(!cv.offsetWidth) return;
        step(heat); heat *= .95; draw();
        if(heat > .02 || held) timer = requestAnimationFrame(tick);
      })();
    }
    function layout(){
      var w = cv.clientWidth, h = cv.clientHeight; if(!w || w === layout.w && h === layout.h) return;
      layout.w = w; layout.h = h; svg.classList.remove("near");
      // more dots than the frame holds: a larger sheet, shown smaller, and the zoom buttons bring it closer
      var s = Math.max(1, Math.sqrt(nodes.length * 3600 / (w * h)));
      W = w * s; H = h * s; svg.setAttribute("viewBox", "0 0 " + W + " " + H);
      view = {k: 1, x: 0, y: 0}; place();
      var n = nodes.length > 200 ? 160 : 320; heat = 1;
      for(var i = 0; i < n; i++){ step(heat); heat *= .985; }
      fill(); draw();
    }

    /* choosing: the picture dims what is not near, the list shows the texts of what is */
    function near(n){
      var set = {}; set[n.id] = 1;
      for(var id in n.near) set[id] = 1;
      // one step further: the other names of a name's facts, the other facts of a fact's names
      for(id in n.near) if(by[id].hub !== n.hub) for(var o in by[id].near) if(by[o].hub === n.hub) set[o] = set[o] || 2;
      return set;
    }
    function light(n){
      var set = n ? near(n) : null;
      svg.classList.toggle("sel", !!n);
      nodes.forEach(function(m){ m.el.classList.toggle("on", !!set && !!set[m.id]); m.el.classList.toggle("me", m === n); });
      edges.forEach(function(e){ e.el.classList.toggle("on", !!set && !!set[e.a.id] && !!set[e.b.id]); });
      return set;
    }
    function hubsOf(n){ var k = 0; for(var id in n.near) if(by[id].hub) k++; return k; }
    function pick(id){
      chosen = by[id] || null;
      var set = light(chosen), any = false;
      rows.forEach(function(li){
        var f = by[li.getAttribute("data-n")], on = chosen ? !!set[f.id] : hubsOf(f) > 1 || f.deg > hubsOf(f);
        li.hidden = !on; any = any || on;
        li.classList.toggle("me", f === chosen);
        li.style.order = f === chosen ? -2 : chosen && !chosen.hub && chosen.near[f.id] ? -1 : 0;
      });
      while(head.firstChild) head.removeChild(head.firstChild);
      if(!chosen) head.textContent = box.getAttribute(any ? "data-many" : "data-few");
      else if(chosen.hub){
        head.textContent = chosen.text;
        if(chosen.kind === "name"){
          var a = document.createElement("a"); a.href = "#mmap/" + chosen.id; a.textContent = box.getAttribute("data-card") + " →";
          head.appendChild(a);
        }
      } else head.textContent = box.getAttribute("data-near");
      list.scrollTop = 0;
    }
    function choose(id){
      var want = "#mmap/graph" + (id ? "/" + id : "");
      if(inside) here = want;
      else if(location.hash !== want && history.replaceState) history.replaceState(null, "", want);
      pick(id);
    }

    /* pointer: a press chooses the nearest thing, a drag moves a node or the sheet */
    function sheet(x, y){ var m = svg.getScreenCTM(); return {x: (x - m.e) / m.a, y: (y - m.f) / m.a, s: 1 / m.a}; }
    function spot(e){
      var p = sheet(e.clientX, e.clientY);
      return {x: (p.x - view.x) / view.k, y: (p.y - view.y) / view.k, s: p.s / view.k};
    }
    function hit(p, reach){
      var best = null, far = 1e9;
      nodes.forEach(function(n){
        var dx = Math.abs(n.x - p.x), dy = p.y - n.y, d = Math.sqrt(dx * dx + dy * dy) - n.r;
        if(n.hub && dx < n.w && dy > 0 && dy < n.r + 24) d = Math.min(d, 2);
        if(d < far){ far = d; best = n; }
      });
      return far < reach * p.s ? best : null;
    }
    function hush(){ tip.hidden = true; }
    function tell(n){
      if(!n || n.hub){ hush(); return; }
      tip.textContent = n.text; tip.hidden = false;
      var m = svg.getScreenCTM(), r = cv.getBoundingClientRect(),
          x = (n.x * view.k + view.x) * m.a + m.e - r.left, y = (n.y * view.k + view.y) * m.a + m.f - r.top;
      tip.style.left = Math.max(8, Math.min(cv.clientWidth - tip.offsetWidth - 8, x - tip.offsetWidth / 2)) + "px";
      tip.style.top = (y - tip.offsetHeight - 14 < 4 ? y + 14 : y - tip.offsetHeight - 14) + "px";
    }
    var from = null, fingers = {}, span = 0;
    function pinch(){   // two fingers: closer or further, round the point between them
      var ids = Object.keys(fingers); if(ids.length !== 2) return false;
      var a = fingers[ids[0]], b = fingers[ids[1]], d = Math.sqrt((a.x - b.x) * (a.x - b.x) + (a.y - b.y) * (a.y - b.y)) || 1,
          p = sheet((a.x + b.x) / 2, (a.y + b.y) / 2);
      if(span) zoom(d / span, p.x, p.y);
      span = d; return true;
    }
    svg.addEventListener("pointerdown", function(e){
      if(e.button) return;
      if(e.pointerType === "touch"){ fingers[e.pointerId] = {x: e.clientX, y: e.clientY}; if(pinch()){ held = from = null; return; } }
      var p = spot(e), n = hit(p, e.pointerType === "mouse" ? 10 : 22);
      from = {p: p, n: n, cx: e.clientX, cy: e.clientY, x: view.x, y: view.y, moved: false};
    });
    svg.addEventListener("pointermove", function(e){
      if(fingers[e.pointerId]){ fingers[e.pointerId] = {x: e.clientX, y: e.clientY}; if(pinch()) return; }
      if(from && !e.buttons) drop(e);   // let go outside the frame, before the drag began: nobody told the frame
      var p = spot(e);
      if(!from){ var n = hit(p, 10); svg.style.cursor = n ? "pointer" : ""; if(e.pointerType === "mouse"){ light(n || chosen); tell(n); } return; }
      if(!from.moved && Math.abs(e.clientX - from.cx) + Math.abs(e.clientY - from.cy) < 6) return;
      if(!from.moved){ from.moved = true; hush(); try { svg.setPointerCapture(e.pointerId); } catch(x){ /* the pointer is already up */ } }
      if(from.n){
        from.n.x = p.x; from.n.y = p.y; from.n.vx = from.n.vy = 0;
        if(!held){ held = from.n; heat = .3; run(); } else heat = Math.max(heat, .2);
      } else { view.x = from.x + (p.x - from.p.x) * view.k + (view.x - from.x); view.y = from.y + (p.y - from.p.y) * view.k + (view.y - from.y); draw(); }
    });
    function drop(e){ held = from = null; delete fingers[e.pointerId]; span = 0; }
    svg.addEventListener("pointerup", function(e){
      if(from && !from.moved){
        choose(from.n ? from.n.id : ""); tell(from.n);
        if(from.n && head.getBoundingClientRect().top > innerHeight - 200) head.scrollIntoView({block: "end", behavior: "smooth"});
      }
      drop(e);
    });
    svg.addEventListener("pointercancel", drop);
    svg.addEventListener("pointerleave", function(){ if(!from){ light(chosen); hush(); } });
    function zoom(by, x, y){
      var k = Math.max(1, Math.min(5, view.k * by));
      view.x = k === 1 ? 0 : x - (x - view.x) * k / view.k; view.y = k === 1 ? 0 : y - (y - view.y) * k / view.k; view.k = k;
      svg.classList.toggle("near", k > 1); hush(); draw();
    }
    all(".mm-zoom button", cv).forEach(function(b){
      b.addEventListener("click", function(){ var z = +b.getAttribute("data-z"); zoom(z > 0 ? 1.4 : z < 0 ? 1 / 1.4 : 0, W / 2, H / 2); });
    });
    svg.addEventListener("wheel", function(e){   // with Ctrl (a trackpad pinch sends it too): the plain wheel scrolls the page
      if(!e.ctrlKey) return;
      e.preventDefault();
      var p = sheet(e.clientX, e.clientY);
      zoom(e.deltaY < 0 ? 1.15 : 1 / 1.15, p.x, p.y);
    }, {passive: false});
    rows.forEach(function(li){
      var n = by[li.getAttribute("data-n")];
      li.addEventListener("mouseenter", function(){ n.el.classList.add("hot"); });
      li.addEventListener("mouseleave", function(){ n.el.classList.remove("hot"); });
    });
    addEventListener("resize", function(){ clearTimeout(layout.t); layout.t = setTimeout(layout, 150); });
    return {show: function(id){ layout(); pick(id); }};
  }
  if(!inside) route();        // Hermes says itself which tab is open
})();
