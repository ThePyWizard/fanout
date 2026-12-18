/* Minimal SVG charts: line/area with crosshair, daily bars, sparklines. No dependencies. */
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const tip = () => document.getElementById("tooltip");

  const fmt = {
    num(v) {
      if (v == null || isNaN(v)) return "—";
      const a = Math.abs(v);
      if (a >= 1e9) return (v / 1e9).toFixed(a >= 1e10 ? 0 : 1) + "B";
      if (a >= 1e6) return (v / 1e6).toFixed(a >= 1e7 ? 0 : 1) + "M";
      if (a >= 1e4) return (v / 1e3).toFixed(0) + "K";
      if (a >= 1e3) return (v / 1e3).toFixed(1) + "K";
      return Math.round(v).toLocaleString();
    },
    full(v) { return v == null || isNaN(v) ? "—" : Math.round(v).toLocaleString(); },
    money(v) { return v == null || !isFinite(v) ? "—" : "$" + (v >= 100 ? Math.round(v).toLocaleString() : v.toFixed(2)); },
    pct(v) { return v == null || !isFinite(v) ? "—" : (v >= 0 ? "+" : "") + (v * 100).toFixed(Math.abs(v) < 0.1 ? 1 : 0) + "%"; },
    date(s) { const d = new Date(s + "T00:00:00"); return d.toLocaleDateString(undefined, { month: "short", day: "numeric" }); },
    dow(s) { const d = new Date(s + "T00:00:00"); return d.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" }); },
  };

  function el(name, attrs, parent) {
    const e = document.createElementNS(NS, name);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }

  function niceMax(v) {
    if (!v || v <= 0) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    for (const m of [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) if (m * p >= v) return m * p;
    return 10 * p;
  }

  function showTip(html, x, y) {
    const t = tip();
    t.innerHTML = html;
    t.hidden = false;
    const r = t.getBoundingClientRect();
    let left = x + 14, top = y + 14;
    if (left + r.width > window.innerWidth - 8) left = x - r.width - 14;
    if (top + r.height > window.innerHeight - 8) top = y - r.height - 14;
    t.style.left = left + "px";
    t.style.top = top + "px";
  }
  function hideTip() { tip().hidden = true; }

  function tickIdx(n, maxTicks) {
    const step = Math.max(1, Math.ceil(n / maxTicks));
    const out = [];
    for (let i = n - 1; i >= 0; i -= step) out.unshift(i);
    return out;
  }

  /* Charts that share a sync key move their crosshairs together. */
  const groups = {};
  let uid = 0;

  /* Time series. opts: {dates, series:[{label,color,values,type:'line'|'area'|'bar'}], height, format, markers:[bool], markerLabel,
     aria, settleFrom (index where still-settling days start), sync (key shared by charts that hover together), tip(i) (full tooltip html)} */
  function timeseries(container, opts) {
    container.innerHTML = "";
    container.classList.add("chart");
    const W = Math.max(280, container.clientWidth || 600);
    const H = opts.height || 220;
    const hasSettle = opts.settleFrom != null && opts.settleFrom < opts.dates.length;
    const m = { l: 46, r: 12, t: hasSettle ? 24 : 10, b: opts.markers ? 40 : 24 };
    const iw = W - m.l - m.r, ih = H - m.t - m.b;
    const n = opts.dates.length;
    const f = opts.format || fmt.num;
    const max = niceMax(Math.max(0, ...opts.series.flatMap(s => s.values.map(v => v || 0))));
    const svg = el("svg", { width: W, height: H, role: "img", "aria-label": opts.aria || "Daily chart" }, container);
    const isBar = opts.series.some(s => s.type === "bar");
    const band = iw / n;
    const x = i => m.l + (isBar ? band * (i + 0.5) : (n === 1 ? iw / 2 : (i / (n - 1)) * iw));
    const y = v => m.t + ih - (v / max) * ih;

    // still-settling days: hatched band behind the data
    const settle = opts.settleFrom != null && opts.settleFrom < n ? Math.max(0, opts.settleFrom) : null;
    if (settle != null) {
      const id = "settle" + ++uid;
      const pat = el("pattern", { id, width: 6, height: 6, patternUnits: "userSpaceOnUse", patternTransform: "rotate(45)" }, el("defs", {}, svg));
      el("line", { x1: 0, y1: 0, x2: 0, y2: 6, stroke: "var(--axis)", "stroke-width": 2 }, pat);
      const x0 = isBar ? m.l + band * settle : (settle === 0 ? m.l : m.l + ((settle - 0.5) / Math.max(1, n - 1)) * iw);
      el("rect", { x: x0, y: m.t, width: W - m.r - x0, height: ih, fill: `url(#${id})`, opacity: 0.55 }, svg);
      const lbl = el("text", { x: W - m.r, y: m.t - 8, "text-anchor": "end", class: "settle-label" }, svg);
      lbl.textContent = "may still change";
    }

    // grid + y ticks
    for (let k = 0; k <= 4; k++) {
      const v = (max / 4) * k, yy = y(v);
      el("line", { x1: m.l, x2: W - m.r, y1: yy, y2: yy, stroke: k === 0 ? "var(--axis)" : "var(--grid)", "stroke-width": 1 }, svg);
      const t = el("text", { x: m.l - 8, y: yy + 3.5, "text-anchor": "end" }, svg);
      t.textContent = f(v);
    }
    // x ticks
    for (const i of tickIdx(n, Math.max(2, Math.floor(iw / 70)))) {
      const t = el("text", { x: x(i), y: H - 6, "text-anchor": "middle" }, svg);
      t.textContent = fmt.date(opts.dates[i]);
    }

    for (const s of opts.series) {
      if (s.type === "bar") {
        const bw = Math.max(1, Math.min(18, band - 2));
        s.values.forEach((v, i) => {
          if (!v) return;
          const h = Math.max(1, (v / max) * ih), bx = x(i) - bw / 2, by = m.t + ih - h;
          const r = Math.min(4, bw / 2, h);
          el("path", { d: `M${bx},${m.t + ih}V${by + r}Q${bx},${by} ${bx + r},${by}H${bx + bw - r}Q${bx + bw},${by} ${bx + bw},${by + r}V${m.t + ih}Z`, fill: s.color }, svg);
        });
      } else {
        const pts = s.values.map((v, i) => [x(i), y(v || 0)]);
        const d = pts.map((p, i) => (i ? "L" : "M") + p[0].toFixed(1) + "," + p[1].toFixed(1)).join("");
        if (s.type === "area") {
          el("path", { d: d + `L${x(n - 1)},${m.t + ih}L${x(0)},${m.t + ih}Z`, fill: s.color, opacity: 0.12 }, svg);
        }
        el("path", { d, fill: "none", stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);
      }
    }
    // post markers under the axis
    if (opts.markers) {
      opts.markers.forEach((c, i) => {
        if (!c) return;
        el("circle", { cx: x(i), cy: m.t + ih + 10, r: Math.min(4, 2 + c), fill: "var(--text-secondary)" }, svg);
      });
    }

    // hover layer
    const cross = el("line", { y1: m.t, y2: m.t + ih, stroke: "var(--axis)", "stroke-width": 1, visibility: "hidden" }, svg);
    const dots = opts.series.filter(s => s.type !== "bar").map(s => el("circle", { r: 4, fill: s.color, stroke: "var(--surface-1)", "stroke-width": 2, visibility: "hidden" }, svg));
    const hit = el("rect", { x: m.l, y: 0, width: iw, height: H, fill: "transparent" }, svg);
    function mark(i) {
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
      let di = 0;
      opts.series.forEach(s => {
        if (s.type === "bar") return;
        const c = dots[di++];
        c.setAttribute("cx", x(i)); c.setAttribute("cy", y(s.values[i] || 0)); c.setAttribute("visibility", "visible");
      });
    }
    function unmark() {
      cross.setAttribute("visibility", "hidden");
      dots.forEach(c => c.setAttribute("visibility", "hidden"));
    }
    const handle = { container, mark, unmark };
    let peers = [];
    if (opts.sync) {
      const g = (groups[opts.sync] = groups[opts.sync] || []);
      for (let k = g.length - 1; k >= 0; k--) if (g[k].container === container || !g[k].container.isConnected) g.splice(k, 1);
      g.push(handle);
      peers = g; // shared array: charts drawn later join the same group
    }
    hit.addEventListener("mousemove", ev => {
      const r = svg.getBoundingClientRect();
      const px = ev.clientX - r.left - m.l;
      const i = Math.max(0, Math.min(n - 1, isBar ? Math.floor(px / band) : Math.round((px / iw) * (n - 1))));
      mark(i);
      peers.forEach(h => h !== handle && h.mark(i));
      let html;
      if (opts.tip) html = opts.tip(i);
      else {
        html = `<div class="t-title">${fmt.dow(opts.dates[i])}</div>`;
        for (const s of opts.series) html += `<div class="t-row"><span><i style="background:${s.color}"></i>${s.label}</span><b>${(s.tipFormat || fmt.full)(s.values[i])}</b></div>`;
        if (opts.extraTip) html += opts.extraTip(i);
        if (opts.markers && opts.markers[i]) html += `<div class="t-row"><span>${opts.markerLabel || "Reels posted"}</span><b>${opts.markers[i]}</b></div>`;
        if (settle != null && i >= settle) html += `<div class="t-note">Still settling: Meta may revise this day</div>`;
      }
      showTip(html, ev.clientX, ev.clientY);
    });
    hit.addEventListener("mouseleave", () => {
      unmark();
      peers.forEach(h => h !== handle && h.unmark());
      hideTip();
    });
  }

  function sparkline(values, color, w = 96, h = 24) {
    const n = values.length;
    if (!n) return "";
    const max = Math.max(1, ...values);
    const pts = values.map((v, i) => `${(n === 1 ? w / 2 : (i / (n - 1)) * (w - 4) + 2).toFixed(1)},${(h - 2 - ((v || 0) / max) * (h - 4)).toFixed(1)}`);
    return `<svg width="${w}" height="${h}" aria-hidden="true"><polyline points="${pts.join(" ")}" fill="none" stroke="${color}" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"/></svg>`;
  }

  /* Card sparkline: stretches to its container, soft area fill, dot on the latest value.
     Nulls (no data) are drawn at the baseline so the shape stays honest. */
  let sparkId = 0;
  function areaSpark(values, color, h = 44) {
    const n = values.length;
    if (n < 2) return "";
    const W = 300, pad = 3;
    const nums = values.map(v => (v == null || !isFinite(v) ? 0 : v));
    const max = Math.max(...nums), min = Math.min(0, ...nums);
    const span = max - min || 1;
    const x = i => (i / (n - 1)) * (W - pad * 2) + pad;
    const y = v => h - pad - ((v - min) / span) * (h - pad * 2);
    const pts = nums.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`);
    const id = `spk${++sparkId}`;
    return `<svg class="spark" viewBox="0 0 ${W} ${h}" preserveAspectRatio="none" aria-hidden="true">
      <defs><linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${color}" stop-opacity=".22"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>
      <path d="M${pts[0]} L${pts.join(" L")} L${x(n - 1).toFixed(1)},${h} L${x(0).toFixed(1)},${h} Z" fill="url(#${id})"/>
      <polyline points="${pts.join(" ")}" fill="none" stroke="${color}" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>
    </svg><span class="spark-dot" style="--y:${(y(nums[n - 1]) / h * 100).toFixed(1)}%;background:${color}"></span>`;
  }

  /* 8-step sequential ramp (one hue). t in [0,1]; t<0 = no data. */
  function seqColor(t) {
    if (t == null || t < 0) return "var(--seq-0)";
    const k = Math.min(7, Math.max(1, Math.ceil(t * 7)));
    return t === 0 ? "var(--seq-0)" : `var(--seq-${k})`;
  }

  window.Charts = { timeseries, sparkline, areaSpark, seqColor, fmt, showTip, hideTip };
})();
