/* Fanout dashboard */
(function () {
  const { timeseries, sparkline, areaSpark, seqColor, fmt, showTip, hideTip } = window.Charts;
  const $app = document.getElementById("app");
  const state = {
    days: +(localStorage.getItem("fanout.days") || 30),
    heatMetric: localStorage.getItem("fanout.heatMetric") || "views",
    heatScale: localStorage.getItem("fanout.heatScale.v2") || "all",
    heatSort: "views",
    tableSort: { key: "views", asc: false },
    reelSort: { key: "views", asc: false },
    reelChannel: "",
    app: localStorage.getItem("fanout.app") || "all",
    apps: { apps: [], unassigned: 0, channels: [] },
    channel: "",
  };
  const css = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const C = () => ({ views: css("--series-1"), installs: css("--series-2"), reel: css("--series-3"), muted: css("--text-secondary") });
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const sum = a => a.reduce((x, y) => x + (y || 0), 0);
  const ratio = (a, b) => (b ? a / b : null);
  const costRatio = (cost, base) => (cost && base ? cost / base : null);
  const change = (cur, prev) => (prev ? (cur - prev) / prev : null);

  async function api(path, opts) {
    const r = await fetch(path, opts);
    const j = await r.json().catch(() => ({}));
    if (r.status === 401 && j.login) {  // session ended: back to the sign-in page, keeping this view
      location.replace("/login?next=" + encodeURIComponent(location.pathname) + location.hash);
      return new Promise(() => {});
    }
    if (!r.ok) throw new Error(j.error || r.statusText);
    return j;
  }
  const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

  function delta(cur, prev, invert) {
    const c = change(cur, prev);
    if (c == null) return `<span class="delta flat" title="No data for the prior period">–</span>`;
    const good = invert ? c < 0 : c > 0;
    const cls = Math.abs(c) < 0.005 ? "flat" : good ? "up" : "down";
    const arrow = c > 0 ? "▲" : c < 0 ? "▼" : "•";
    return `<span class="delta ${cls}" title="vs the previous ${state.days} days">${arrow} ${fmt.pct(c)}</span>`;
  }
  // A KPI card: label, value, change vs the prior period, and a sparkline of the period's days.
  function kpi(label, value, deltaHtml, hint, hero, spark) {
    const line = spark && spark.values && spark.values.some(v => v) ? `<div class="spark-wrap">${areaSpark(spark.values, spark.color || C().views)}</div>` : `<div class="spark-wrap spark-none" aria-hidden="true"></div>`;
    return `<div class="card kpi${hero ? " hero" : ""}">
      <div class="label">${label}${hint ? ` <span class="info" tabindex="0" role="note" aria-label="${esc(hint.replace(/<[^>]+>/g, ""))}" data-hint="${esc(hint.replace(/<[^>]+>/g, ""))}">i</span>` : ""}</div>
      <div class="value-row"><div class="value">${value}</div>${deltaHtml ? `<div class="delta-wrap">${deltaHtml}</div>` : ""}</div>
      ${line}</div>`;
  }
  // Per-channel manual sync: once per report day, enforced by the server too.
  const localTime = iso => new Date(iso).toLocaleString(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" });
  function syncButton(acc, nextAt) {
    if (state.hosted || acc.is_demo || acc.connected === false) return "";
    if (!acc.active) return `<button type="button" class="btn sync-btn" disabled title="Paused channels don't sync">Sync now</button>`;
    if (acc.synced_today) {
      const when = localTime(acc.next_sync_at || nextAt);
      return `<button type="button" class="btn sync-btn done" disabled title="Channels sync once a day. Next sync possible ${esc(when)}." aria-label="Synced today. Next sync possible ${esc(when)}"><span class="tick" aria-hidden="true">✓</span>Synced today</button>`;
    }
    return `<button type="button" class="btn sync-btn" data-sync-acc="${esc(acc.id)}" data-name="${esc(acc.username)}">Sync now</button>`;
  }
  function bindSyncButtons(root) {
    root.querySelectorAll("[data-sync-acc]").forEach(b => b.onclick = async () => {
      b.disabled = true;
      b.textContent = "Syncing…";
      try {
        await post(`/api/accounts/${encodeURIComponent(b.dataset.syncAcc)}/sync`);
        for (;;) {
          await new Promise(r => setTimeout(r, 1500));
          const j = await api("/api/job");
          if (!j.running) {
            if (j.result && j.result.error) throw new Error(j.result.error);
            break;
          }
        }
        await route();
        alertBox(`Synced @${b.dataset.name}.`);
      } catch (e) {
        b.disabled = false;
        b.textContent = "Sync now";
        alertBox(e.message);
      }
    });
  }
  // Page header (title row above the filter bar).
  function setPage(title, meta) {
    document.getElementById("pageTitle").innerHTML = title;
    document.getElementById("pageMeta").innerHTML = meta || "";
  }
  function kpiGroup(name, tiles) {
    return `<section class="kpi-group" aria-label="${name}"><h2 class="group-label">${name}</h2><div class="kpi-pair">${tiles}</div></section>`;
  }
  function avatar(c) {
    return c.picture ? `<img class="avatar" src="${esc(c.picture)}" alt="" referrerpolicy="no-referrer" loading="lazy">`
      : `<span class="avatar">${esc((c.username || "?").slice(0, 2).toUpperCase())}</span>`;
  }

  function setBanner(demo) {
    document.getElementById("banner").innerHTML = demo
      ? `<div class="note"><span class="pill sim">SIMULATED</span><span>You're looking at <b>simulated demo data</b> for 30 made-up channels. Connect your accounts in <a href="#/settings">Settings</a> and the dashboard switches to real data.</span></div>`
      : "";
  }

  // Sortable table headers: a real button per sortable column, aria-sort on the header cell.
  function sortHeads(cols, s, activeKey) {
    return cols.map(c => {
      const sortable = !!c[2], on = activeKey === c[0];
      const aria = sortable ? ` aria-sort="${on ? (s.asc ? "ascending" : "descending") : "none"}"` : "";
      const inner = sortable
        ? `<button type="button" class="sort-btn">${c[1]}<span class="arrow" aria-hidden="true">${on ? (s.asc ? "↑" : "↓") : ""}</span></button>`
        : c[1];
      return `<th scope="col" data-k="${c[0]}" class="${c[3] || ""}${on ? " sorted" : ""}"${aria}>${inner}</th>`;
    }).join("");
  }
  function bindSortHeads(host, onSort) {
    host.querySelectorAll("th button.sort-btn").forEach(b => b.onclick = () => {
      const k = b.closest("th").dataset.k;
      onSort(k);
      const again = host.querySelector(`th[data-k="${k}"] button`);
      if (again) again.focus();
    });
  }

  function tzLabel(tz) {
    try {
      const part = new Intl.DateTimeFormat("en-US", { timeZone: tz, timeZoneName: "longGeneric" }).formatToParts(new Date()).find(p => p.type === "timeZoneName");
      return part ? part.value : tz;
    } catch { return tz; }
  }
  function ago(iso) {
    const s = (Date.now() - new Date(iso).getTime()) / 1000;
    if (!isFinite(s)) return "unknown";
    if (s < 90) return "just now";
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400 * 2) return `${Math.round(s / 3600)}h ago`;
    return `${Math.round(s / 86400)} days ago`;
  }

  // ------------------------------------------------------------------ apps
  const appName = id => {
    if (id === "all") return "All apps";
    if (id === "none" || id == null) return "No app";
    const a = state.apps.apps.find(x => String(x.id) === String(id));
    return a ? a.name : "Unknown app";
  };
  const appQuery = () => `app=${encodeURIComponent(state.app)}`;
  function setApps(info) {
    state.apps = { apps: info.apps || [], unassigned: info.unassigned || 0, channels: info.channel_list || state.apps.channels || [] };
    const valid = state.app === "all" || (state.app === "none" && state.apps.unassigned) || state.apps.apps.some(a => String(a.id) === String(state.app));
    if (!valid) { state.app = "all"; localStorage.setItem("fanout.app", "all"); }
    const sel = document.getElementById("appSelect");
    const pick = document.getElementById("appPick");
    pick.hidden = !state.apps.apps.length;
    sel.innerHTML = `<option value="all">All apps</option>${state.apps.apps.map(a => `<option value="${a.id}">${esc(a.name)}</option>`).join("")}${state.apps.unassigned && state.apps.apps.length ? `<option value="none">No app</option>` : ""}`;
    sel.value = String(state.app);
    renderChannelPicker();
    return valid;
  }
  // Channel picker: the channels of the selected app (grouped by app when showing all apps).
  function renderChannelPicker() {
    const sel = document.getElementById("chanSelect");
    const pick = document.getElementById("chanPick");
    const chans = state.apps.channels || [];
    pick.hidden = !chans.length;
    const opt = c => `<option value="${esc(c.id)}">@${esc(c.username)}</option>`;
    const inApp = c => state.app === "all" || (state.app === "none" ? c.app_id == null : String(c.app_id) === String(state.app));
    let html = `<option value="">All channels</option>`;
    if (state.app === "all" && state.apps.apps.length) {
      for (const a of state.apps.apps) {
        const list = chans.filter(c => String(c.app_id) === String(a.id));
        if (list.length) html += `<optgroup label="${esc(a.name)}">${list.map(opt).join("")}</optgroup>`;
      }
      const none = chans.filter(c => c.app_id == null);
      if (none.length) html += `<optgroup label="No app">${none.map(opt).join("")}</optgroup>`;
    } else {
      html += chans.filter(inApp).map(opt).join("");
    }
    sel.innerHTML = html;
    sel.value = state.channel && [...sel.options].some(o => o.value === state.channel) ? state.channel : "";
  }
  function chooseApp(v) {
    state.app = String(v);
    localStorage.setItem("fanout.app", state.app);
    document.getElementById("appSelect").value = state.app;
    renderChannelPicker();
  }
  // Open an app from anywhere: channel pages and settings go back to the overview.
  function openApp(v) {
    chooseApp(v);
    const onOverview = !location.hash || location.hash === "#/" || location.hash.startsWith("#/overview");
    if (onOverview) route(); else location.hash = "#/overview";
  }
  async function loadApps() {
    try { setApps(await api("/api/apps")); } catch { /* picker stays hidden */ }
  }

  const METRIC_NAME = { views: "Views", reel_views: "Reel views", installs: "Downloads", ipk: "Downloads / 1K views" };
  const fmtMetric = m => (m === "ipk" ? v => (v == null ? "—" : v.toFixed(2)) : fmt.full);
  function metricAt(c, m, i) {
    if (i < 0) return null;
    if (m === "ipk") return c.cur.views[i] ? (c.cur.installs[i] / c.cur.views[i]) * 1000 : null;
    return c.cur[m][i];
  }

  // ------------------------------------------------------------------ overview
  async function renderOverview() {
    let d = await api(`/api/overview?days=${state.days}&${appQuery()}`);
    if (!setApps(d)) d = await api(`/api/overview?days=${state.days}&${appQuery()}`);
    setBanner(d.demo);
    const byApp = state.app === "all" && state.apps.apps.length > 0;
    if (!d.channels.length) {
      setPage(state.app === "all" ? "Overview" : esc(appName(state.app)), "");
      $app.innerHTML = state.app !== "all"
        ? `<div class="card empty"><h2>No channels in ${esc(appName(state.app))} yet</h2><p>Assign channels to this app in <a href="#/settings">Settings</a>, or <button type="button" class="linklike" data-app="all">show all apps</button>.</p></div>`
        : `<div class="card empty"><h2>No channels yet</h2><p>Connect your Instagram accounts in <a href="#/settings">Settings</a>, or load demo data there to explore.</p></div>`;
      return;
    }
    const n = d.dates.length;
    const settleFrom = Math.max(0, n - (d.settle_days ?? 2));
    const tz = d.report_tz || "America/Los_Angeles";
    const total = key => d.dates.map((_, i) => sum(d.channels.map(c => c.cur[key][i])));
    const T = { views: total("views"), reel_views: total("reel_views"), installs: total("installs"), posts: total("posts"), follows: total("follows"), cost: total("cost"), link_taps: total("link_taps"), clicks: total("clicks"), store_clicks: total("store_clicks") };
    const S = k => sum(T[k]);
    const P = k => sum(d.channels.map(c => c.prev_totals[k]));
    const cpm = costRatio(S("cost"), S("views") / 1000), cpmPrev = costRatio(P("cost"), P("views") / 1000);
    const cpi = costRatio(S("cost"), S("installs")), cpiPrev = costRatio(P("cost"), P("installs"));
    const ipk = d.has_installs ? ratio(S("installs"), S("views") / 1000) : null, ipkPrev = d.has_installs ? ratio(P("installs"), P("views") / 1000) : null;
    const synced = d.channels.map(c => c.last_synced_at).filter(Boolean).sort().pop();
    const errors = d.channels.filter(c => c.last_error).length;
    const heroIpk = d.has_installs && ipk != null;
    const postViews = sum(d.channels.map(c => c.post_views || 0)), postsMeasured = sum(d.channels.map(c => c.posts_measured || 0));
    const avgPost = postsMeasured ? postViews / postsMeasured : null;
    const settleDates = d.dates.slice(settleFrom);
    const daily = f => d.dates.map((_, i) => f(i));
    const SP = {
      ipk: daily(i => (T.views[i] ? T.installs[i] / T.views[i] * 1000 : null)),
      cpm: daily(i => (T.cost[i] && T.views[i] ? T.cost[i] / T.views[i] * 1000 : null)),
      cpi: daily(i => (T.cost[i] && T.installs[i] ? T.cost[i] / T.installs[i] : null)),
    };
    const syncedAbs = synced ? new Date(synced).toLocaleString(undefined, { timeZone: tz, dateStyle: "medium", timeStyle: "short" }) + ` (${tzLabel(tz)})` : "";

    setPage(state.app === "all" ? (byApp ? "All apps" : "All channels") : esc(appName(state.app)),
      synced ? `<span class="updated" title="Last sync ${esc(syncedAbs)}"><svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="6.2"/><path d="M8 4.6V8l2.2 1.4"/></svg>Synced ${ago(synced)}</span>` : "Never synced");
    $app.innerHTML = `
      <p class="sub status">Data through <b>${fmt.dow(d.dates[n - 1])}</b> (${tzLabel(tz)})${settleDates.length ? ` · <span class="settling-note"><span class="hatch-swatch" aria-hidden="true"></span>${settleDates.map(fmt.date).join(" and ")} may still change</span>` : ""} · ${d.channels.length} channel${d.channels.length === 1 ? "" : "s"}${byApp ? ` across ${state.apps.apps.length} apps` : ""}${errors ? ` · <a class="err" href="#/settings">⚠ ${errors} channel${errors > 1 ? "s" : ""} failing</a>` : ""}</p>
      <div class="kpi-groups">
        ${kpiGroup("Conversion",
          kpi("Downloads / 1K views", ipk == null ? "—" : ipk.toFixed(2), ipk == null ? "" : delta(ipk, ipkPrev), ipk == null ? "Needs downloads and views" : "Downloads ÷ views × 1,000: how well views turn into downloads", heroIpk, { values: SP.ipk, color: C().installs }) +
          kpi("Downloads", d.has_installs ? fmt.num(S("installs")) : "—", d.has_installs ? delta(S("installs"), P("installs")) : "", d.has_installs ? "Attributed to the bio link (PostHog)" : "Import downloads from PostHog in Settings", false, { values: T.installs, color: C().installs }))}
        ${kpiGroup("Reach",
          kpi("Views", fmt.num(S("views")), delta(S("views"), P("views")), "Every view of reels, posts and stories", !heroIpk, { values: T.views, color: C().views }) +
          kpi("Reel views", fmt.num(S("reel_views")), delta(S("reel_views"), P("reel_views")), S("views") ? `${Math.round(S("reel_views") / S("views") * 100)}% of all views` : "", false, { values: T.reel_views, color: C().reel }))}
        ${d.has_clicks ? kpiGroup("Bio link",
          kpi("Bio link visits", fmt.num(S("clicks")), delta(S("clicks"), P("clicks")), "People who opened a channel's bio link (PostHog UTM)", false, { values: T.clicks, color: C().reel }) +
          kpi("Store clicks", fmt.num(S("store_clicks")), delta(S("store_clicks"), P("store_clicks")), S("clicks") ? `${Math.round(S("store_clicks") / S("clicks") * 100)}% of visitors tapped an app store button` : "Taps on an app store button", false, { values: T.store_clicks, color: C().installs })) : ""}
        ${kpiGroup("Content",
          kpi("Avg views per post", avgPost == null ? "—" : fmt.num(avgPost), "", "Average lifetime views of the reels posted in this period, as of the latest sync. Recent reels are still growing.", false) +
          kpi("High performers", fmt.full((d.high_performers || []).length), "", `Reels posted in this period with at least ${d.high_rule.factor}× their channel's usual views`, false))}
        ${kpiGroup("Cost",
          kpi("CPM", fmt.money(cpm), cpm == null ? "" : delta(cpm, cpmPrev, true), d.has_costs ? "Your spend ÷ views × 1,000" : "Add spend in Settings", false, { values: SP.cpm, color: C().muted }) +
          kpi("CPI", fmt.money(cpi), cpi == null ? "" : delta(cpi, cpiPrev, true), d.has_costs ? "Your spend ÷ downloads" : "Add spend in Settings", false, { values: SP.cpi, color: C().muted }))}
        ${kpiGroup("Output",
          kpi("Reels posted", fmt.full(S("posts")), delta(S("posts"), P("posts")), "", false, { values: T.posts, color: C().views }) +
          kpi("Net followers", fmt.num(S("follows")), delta(S("follows"), P("follows")), "New follows minus unfollows", false, { values: T.follows, color: C().reel }))}
      </div>
      <div class="grid two">
        <div class="card"><div class="card-head"><h2>Daily views, ${state.app === "all" ? "all channels" : "this app's channels"}</h2>
          <div class="legend"><span><i style="background:${C().views}"></i>All views</span><span><i class="line" style="background:${C().reel}"></i>Reel views</span><span><i style="background:${C().muted};border-radius:50%"></i>Reels posted</span></div></div>
          <div id="chViews"></div></div>
        <div class="card"><div class="card-head"><h2>Daily downloads, ${state.app === "all" ? "all channels" : "this app's channels"}</h2>
          <span class="sub">attributed to the bio link (PostHog)</span></div>
          <div id="chInstalls"></div></div>
      </div>
      ${topReelsCard(d.top_reels || [], { span: `${fmt.date(d.dates[0])} to ${fmt.date(d.dates[n - 1])}`, showChannel: true })}
      ${highPerformersCard(d.high_performers || [], d.high_rule, true)}
      ${byApp ? `<div class="card section">
        <div class="card-head"><h2>Apps</h2><span class="sub">each app's channels added together · open an app to see only its channels</span></div>
        <div class="table-wrap" id="appsBoard"></div>
      </div>` : ""}
      <div class="card section">
        <div class="card-head">
          <div><h2>Daily pulse by channel${byApp ? ", grouped by app" : ""}</h2><div class="sub">Each row is a channel, each square a day; stronger colour means more. A small bar under a square means a reel went up that day. Hatched days may still change. Use arrow keys to move between squares.</div></div>
          <div class="controls">
            <div class="seg" id="heatMetric" role="group" aria-label="Metric">
              <button type="button" data-v="views">Views</button><button type="button" data-v="reel_views">Reel views</button><button type="button" data-v="installs">Downloads</button><button type="button" data-v="ipk">Downloads/1K views</button>
            </div>
            <div class="seg" id="heatScale" role="group" aria-label="Shading" title="How each square is shaded">
              <button type="button" data-v="all">across channels</button><button type="button" data-v="row">vs own range</button>
            </div>
            <div class="seg" id="heatSort" role="group" aria-label="Sort rows"><button type="button" data-v="views">Sort: total</button><button type="button" data-v="trend">Sort: momentum</button><button type="button" data-v="name">A–Z</button></div>
          </div>
        </div>
        <div class="heat-wrap" id="heat"></div>
      </div>
      <div class="card section">
        <div class="card-head"><h2>Channel leaderboard</h2><span class="sub">sort by any column · open a channel from its name or row</span></div>
        <div class="table-wrap" id="board"></div>
      </div>`;

    const dayTip = i => {
      const v = T.views[i];
      return `<div class="t-title">${fmt.dow(d.dates[i])}</div>
        <div class="t-row"><span><i style="background:${C().views}"></i>All views</span><b>${fmt.full(v)}</b></div>
        <div class="t-row"><span><i style="background:${C().reel}"></i>Reel views</span><b>${fmt.full(T.reel_views[i])}</b></div>
        <div class="t-row"><span><i style="background:${C().installs}"></i>Downloads</span><b>${fmt.full(T.installs[i])}</b></div>
        <div class="t-row"><span>Downloads / 1K views</span><b>${v ? (T.installs[i] / v * 1000).toFixed(2) : "—"}</b></div>
        <div class="t-row"><span>Reels posted</span><b>${T.posts[i]}</b></div>
        ${i >= settleFrom ? `<div class="t-note">Still settling: Meta may revise this day</div>` : ""}`;
    };
    const span = `${fmt.date(d.dates[0])} to ${fmt.date(d.dates[n - 1])}`;
    const draw = () => {
      timeseries(document.getElementById("chViews"), {
        dates: d.dates, markers: T.posts, height: 240, settleFrom, sync: "overview", tip: dayTip,
        aria: `Daily views across ${state.app === "all" ? "all channels" : appName(state.app)}, ${span}: ${fmt.num(S("views"))} in total`,
        series: [{ label: "All views", color: C().views, values: T.views, type: "area" }, { label: "Reel views", color: C().reel, values: T.reel_views, type: "line" }],
      });
      timeseries(document.getElementById("chInstalls"), {
        dates: d.dates, height: 240, settleFrom, sync: "overview", tip: dayTip,
        aria: `Daily downloads across ${state.app === "all" ? "all channels" : appName(state.app)}, ${span}: ${d.has_installs ? fmt.num(S("installs")) + " in total" : "no download data"}`,
        series: [{ label: "Downloads", color: C().installs, values: T.installs, type: "bar" }],
      });
    };
    draw();
    onResize(draw);
    if (byApp) renderAppsBoard(d);
    renderHeat(d, settleFrom);
    renderBoard(d);
    bindSeg("heatMetric", state.heatMetric, v => { state.heatMetric = v; localStorage.setItem("fanout.heatMetric", v); renderHeat(d, settleFrom); });
    bindSeg("heatScale", state.heatScale, v => { state.heatScale = v; localStorage.setItem("fanout.heatScale.v2", v); renderHeat(d, settleFrom); });
    bindSeg("heatSort", state.heatSort, v => { state.heatSort = v; renderHeat(d, settleFrom); });
  }

  function bindSeg(id, current, onPick) {
    const root = document.getElementById(id);
    const set = b => root.querySelectorAll("button").forEach(x => { x.classList.toggle("active", x === b); x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
    root.querySelectorAll("button").forEach(b => {
      if (b.dataset.v === current) set(b);
      else { b.classList.remove("active"); b.setAttribute("aria-pressed", "false"); }
      b.onclick = () => { set(b); onPick(b.dataset.v); };
    });
  }

  function metricSeries(c, metric) {
    if (metric === "ipk") return c.cur.views.map((v, i) => (v ? (c.cur.installs[i] / v) * 1000 : null));
    return c.cur[metric];
  }

  // Second half of the range vs the first half, on the selected metric.
  function momentum(c, metric) {
    const len = c.cur.views.length, h = Math.floor(len / 2);
    const part = (from, to) => {
      if (metric === "ipk") return ratio(sum(c.cur.installs.slice(from, to)), sum(c.cur.views.slice(from, to)) / 1000) || 0;
      return sum(c.cur[metric].slice(from, to));
    };
    const a = part(0, h), b = part(len - h, len);
    return a ? (b - a) / a : (b ? 1 : 0);
  }

  // One row per app (plus channels with no app), each the sum of its channels.
  // Top reels strip: the reels that gained the most views in the period, as cover cards.
  function topReelsCard(reels, { span, showChannel }) {
    if (!reels.length) return "";
    const items = reels.map((r, i) => {
      const href = r.permalink || `#/channel/${encodeURIComponent(r.account_id)}`;
      const ext = r.permalink ? ` target="_blank" rel="noopener"` : "";
      const label = `${i + 1}. ${showChannel ? "@" + r.username + ", " : ""}${fmt.full(r.views_in_range)} views this period${r.permalink ? ", opens on Instagram" : ""}`;
      return `<li class="tr-item">
        <a class="tr-media" href="${esc(href)}"${ext} aria-label="${esc(label)}">
          ${r.thumbnail_url ? `<img src="${esc(r.thumbnail_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">` : ""}
          <span class="tr-rank" aria-hidden="true">${i + 1}</span>
          ${r.permalink ? `<span class="tr-open" aria-hidden="true">↗</span>` : ""}
        </a>
        <div class="tr-views"><b>${fmt.num(r.views_in_range)}</b> <span class="sub">this period</span></div>
        <div class="tr-caption">${esc(r.caption || "untitled")}</div>
        <div class="tr-meta sub">${showChannel ? `<a href="#/channel/${encodeURIComponent(r.account_id)}">@${esc(r.username)}</a> · ` : ""}posted ${fmt.date(r.posted_date)}${r.lifetime_views != null ? ` · ${fmt.num(r.lifetime_views)} lifetime` : ""}</div>
      </li>`;
    }).join("");
    return `<div class="card section">
      <div class="card-head"><h2>Top reels</h2><span class="sub">most views gained ${esc(span)}, including older reels still picking up views · open one on Instagram from its cover</span></div>
      <ol class="top-reels">${items}</ol>
    </div>`;
  }

  function highPerformersCard(list, rule, showChannel) {
    const what = `at least ${rule.factor}× the channel's usual views (median of its reels from the last ${rule.baseline_days} days) and ${fmt.full(rule.min_views)}+ views`;
    if (!list.length) return `<div class="card section"><div class="card-head"><h2>High performers</h2><span class="sub">reels posted in this period with ${esc(what)}</span></div><p class="sub">None in this period yet.</p></div>`;
    const items = list.map(r => {
      const href = r.permalink || `#/channel/${encodeURIComponent(r.account_id)}`;
      const ext = r.permalink ? ` target="_blank" rel="noopener"` : "";
      const label = `${showChannel ? "@" + r.username + ", " : ""}${fmt.full(r.views)} views, ${r.multiple} times usual${r.permalink ? ", opens on Instagram" : ""}`;
      return `<li class="tr-item">
        <a class="tr-media" href="${esc(href)}"${ext} aria-label="${esc(label)}">
          ${r.thumbnail_url ? `<img src="${esc(r.thumbnail_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">` : ""}
          <span class="tr-rank" aria-hidden="true">${r.multiple}×</span>
          ${r.permalink ? `<span class="tr-open" aria-hidden="true">↗</span>` : ""}
        </a>
        <div class="tr-views"><b>${fmt.num(r.views)}</b> <span class="sub">views</span></div>
        <div class="tr-caption">${esc(r.caption || "untitled")}</div>
        <div class="tr-meta sub">${showChannel ? `<a href="#/channel/${encodeURIComponent(r.account_id)}">@${esc(r.username)}</a> · ` : ""}usual ${fmt.num(r.usual_views)} · posted ${fmt.date(r.posted_date)}</div>
      </li>`;
    }).join("");
    return `<div class="card section">
      <div class="card-head"><h2>High performers</h2><span class="sub">reels posted in this period with ${esc(what)} · best first</span></div>
      <ol class="top-reels">${items}</ol>
    </div>`;
  }
  function renderAppsBoard(d) {
    const groups = [...state.apps.apps.map(a => ({ id: String(a.id), name: a.name })), { id: "none", name: "No app" }]
      .map(g => ({ ...g, chans: d.channels.filter(c => String(c.app_id ?? "none") === g.id) }))
      .filter(g => g.chans.length);
    const rows = groups.map(g => {
      const s = k => sum(g.chans.map(c => sum(c.cur[k])));
      const p = k => sum(g.chans.map(c => c.prev_totals[k]));
      const daily = d.dates.map((_, i) => sum(g.chans.map(c => c.cur.views[i])));
      const views = s("views"), installs = s("installs"), cost = s("cost");
      return { ...g, views, prevViews: p("views"), installs, prevInstalls: p("installs"), ipk: ratio(installs, views / 1000),
        cpi: costRatio(cost, installs), posts: s("posts"), daily };
    }).sort((a, b) => b.installs - a.installs || b.views - a.views);
    const color = C().views;
    document.getElementById("appsBoard").innerHTML = `<table class="data apps"><thead><tr>
        <th scope="col" class="left">App</th><th scope="col">Channels</th><th scope="col">Views</th><th scope="col">Δ views</th><th scope="col">Daily views</th>
        <th scope="col">Downloads</th><th scope="col">Δ downloads</th><th scope="col">Downloads / 1K views</th><th scope="col">CPI</th><th scope="col">Reels</th></tr></thead><tbody>
      ${rows.map(r => `<tr class="click" data-app-row="${esc(r.id)}">
        <th scope="row" class="left"><button type="button" class="linklike strong" data-app="${esc(r.id)}">${esc(r.name)}</button></th>
        <td>${r.chans.length}</td><td><b>${fmt.num(r.views)}</b></td><td>${delta(r.views, r.prevViews)}</td><td>${sparkline(r.daily, color)}</td>
        <td>${d.has_installs ? fmt.num(r.installs) : "—"}</td><td>${d.has_installs ? delta(r.installs, r.prevInstalls) : ""}</td>
        <td>${r.ipk == null ? "—" : r.ipk.toFixed(2)}</td><td>${fmt.money(r.cpi)}</td><td>${fmt.full(r.posts)}</td></tr>`).join("")}
      </tbody></table>`;
    document.querySelectorAll("#appsBoard tr[data-app-row]").forEach(tr => tr.onclick = ev => { if (!ev.target.closest("button")) openApp(tr.dataset.appRow); });
  }

  function renderHeat(d, settleFrom) {
    const metric = state.heatMetric;
    const rows = d.channels.map(c => ({ c, vals: metricSeries(c, metric) }));
    const tot = r => (metric === "ipk" ? ratio(sum(r.c.cur.installs), sum(r.c.cur.views) / 1000) || 0 : sum(r.vals));
    if (state.heatSort === "name") rows.sort((a, b) => a.c.username.localeCompare(b.c.username));
    else if (state.heatSort === "trend") rows.sort((a, b) => momentum(b.c, metric) - momentum(a.c, metric));
    else rows.sort((a, b) => tot(b) - tot(a));
    const globalMax = Math.max(1e-9, ...rows.flatMap(r => r.vals.map(v => v || 0)));
    const label = { views: "views", reel_views: "reel views", installs: "downloads", ipk: "downloads / 1K views" }[metric];
    const f = fmtMetric(metric);
    const showEvery = Math.max(1, Math.ceil(d.dates.length / 15));
    const last = d.dates.length - 1;
    let html = `<table class="heat" role="grid" aria-label="Daily ${label} by channel"><thead><tr><th scope="col" class="name"><span class="sr-only">Channel</span></th>${d.dates.map((dt, i) => `<th scope="col" class="day${i >= settleFrom ? " settling" : ""}" aria-label="${esc(fmt.dow(dt))}${i >= settleFrom ? ", may still change" : ""}">${(last - i) % showEvery === 0 ? new Date(dt + "T00:00:00").getDate() : ""}</th>`).join("")}<th scope="col" class="day tot">total</th></tr></thead><tbody>`;
    const byApp = state.app === "all" && state.apps.apps.length > 0;
    if (byApp) {
      // keep the chosen order inside each app; order apps by their summed total of this metric
      const key = r => String(r.c.app_id ?? "none");
      const appTot = {};
      rows.forEach(r => { appTot[key(r)] = (appTot[key(r)] || 0) + (metric === "ipk" ? sum(r.c.cur.installs) : tot(r)); });
      const order = Object.keys(appTot).sort((a, b) => (a === "none") - (b === "none") || appTot[b] - appTot[a]);
      rows.sort((a, b) => order.indexOf(key(a)) - order.indexOf(key(b)));
    }
    let lastApp = null;
    rows.forEach((r, ri) => {
      const max = state.heatScale === "row" ? Math.max(1e-9, ...r.vals.map(v => v || 0)) : globalMax;
      if (byApp && String(r.c.app_id ?? "none") !== lastApp) {
        lastApp = String(r.c.app_id ?? "none");
        const count = rows.filter(x => String(x.c.app_id ?? "none") === lastApp).length;
        html += `<tr class="group-row"><th scope="rowgroup" colspan="${d.dates.length + 2}"><span><button type="button" class="linklike strong" data-app="${esc(lastApp)}" tabindex="-1">${esc(appName(lastApp === "none" ? "none" : lastApp))}</button> · ${count} channel${count > 1 ? "s" : ""}</span></th></tr>`;
      }
      html += `<tr><th scope="row" class="name"><a href="#/channel/${encodeURIComponent(r.c.id)}" tabindex="-1">@${esc(r.c.username)}</a></th>`;
      r.vals.forEach((v, i) => {
        const t = v == null ? -1 : v / max;
        const posts = r.c.cur.posts[i];
        const aria = `${f(v)} ${label}${posts ? `, ${posts} reel${posts > 1 ? "s" : ""} posted` : ""}${i >= settleFrom ? ", may still change" : ""}`;
        html += `<td class="cell${posts ? " post" : ""}${i >= settleFrom ? " settling" : ""}" data-c="${esc(r.c.id)}" data-i="${i}" tabindex="${ri === 0 && i === last ? 0 : -1}" aria-label="${aria}" style="background-color:${seqColor(t)}"></td>`;
      });
      html += `<td class="tot">${metric === "ipk" ? (tot(r) ? tot(r).toFixed(2) : "—") : fmt.num(tot(r))}</td></tr>`;
    });
    html += `</tbody></table>`;
    const scale = `<div class="scale">less ${[0, 1, 2, 3, 4, 5, 6, 7].map(k => `<span class="sw" style="background:var(--seq-${k})"></span>`).join("")} more · <span class="sw hatch" aria-hidden="true"></span> may still change · shaded ${state.heatScale === "row" ? "against each channel's own best day, so small channels' good days show up" : "on one scale across all channels"} · ${label}</div>`;
    const host = document.getElementById("heat");
    host.innerHTML = html;
    let sc = host.nextElementSibling;
    if (!sc || !sc.classList.contains("scale")) { host.insertAdjacentHTML("afterend", scale); } else sc.outerHTML = scale;
    host.scrollLeft = host.scrollWidth; // open on the newest days

    const byId = Object.fromEntries(d.channels.map(c => [c.id, c]));
    const tipFor = td => {
      const c = byId[td.dataset.c], i = +td.dataset.i;
      const v = metricAt(c, metric, i), pv = metricAt(c, metric, i - 1);
      const others = ["views", "reel_views", "installs", "ipk"].filter(m => m !== metric);
      return `<div class="t-title">@${esc(c.username)} · ${fmt.dow(d.dates[i])}</div>
        <div class="t-row t-lead"><span>${METRIC_NAME[metric]}</span><b>${f(v)}</b></div>
        <div class="t-row"><span>vs day before</span><b>${v != null && pv ? fmt.pct((v - pv) / pv) : "—"}</b></div>
        ${others.map(m => `<div class="t-row"><span>${METRIC_NAME[m]}</span><b>${fmtMetric(m)(metricAt(c, m, i))}</b></div>`).join("")}
        <div class="t-row"><span>Reels posted</span><b>${c.cur.posts[i]}</b></div>
        ${i >= settleFrom ? `<div class="t-note">Still settling: Meta may revise this day</div>` : ""}`;
    };
    const table = host.querySelector("table");
    table.addEventListener("mousemove", ev => {
      const td = ev.target.closest("td.cell");
      if (td) showTip(tipFor(td), ev.clientX, ev.clientY); else hideTip();
    });
    table.addEventListener("mouseleave", () => { if (!table.contains(document.activeElement)) hideTip(); });
    table.addEventListener("focusin", ev => {
      const td = ev.target.closest("td.cell");
      if (!td) return;
      const r = td.getBoundingClientRect();
      showTip(tipFor(td), r.right, r.bottom);
    });
    table.addEventListener("focusout", () => hideTip());
    // tap or click a square to pin its tooltip (focus keeps it open)
    table.addEventListener("click", ev => {
      const td = ev.target.closest("td.cell");
      if (!td) return;
      table.querySelectorAll('td.cell[tabindex="0"]').forEach(x => (x.tabIndex = -1));
      td.tabIndex = 0; td.focus();
    });
    // roving focus: arrow keys move one square, Home/End jump to the ends of the row
    table.addEventListener("keydown", ev => {
      const td = ev.target.closest("td.cell");
      if (!td) return;
      const tr = td.parentElement, cells = [...tr.querySelectorAll("td.cell")], col = cells.indexOf(td);
      let next = null;
      if (ev.key === "ArrowRight") next = cells[col + 1];
      else if (ev.key === "ArrowLeft") next = cells[col - 1];
      else if (ev.key === "Home") next = cells[0];
      else if (ev.key === "End") next = cells[cells.length - 1];
      else if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        let t = tr;
        do { t = ev.key === "ArrowDown" ? t.nextElementSibling : t.previousElementSibling; } while (t && !t.querySelector("td.cell"));
        next = t && t.querySelectorAll("td.cell")[col];
      }
      else if (ev.key === "Enter") { location.hash = "#/channel/" + encodeURIComponent(td.dataset.c); return; }
      else if (ev.key === "Escape") { hideTip(); return; }
      else return;
      ev.preventDefault();
      if (!next) return;
      table.querySelectorAll('td.cell[tabindex="0"]').forEach(x => (x.tabIndex = -1));
      next.tabIndex = 0; next.focus();
      next.scrollIntoView({ block: "nearest", inline: "nearest" });
    });
  }

  function renderBoard(d) {
    const rows = d.channels.map(c => {
      const views = sum(c.cur.views), installs = sum(c.cur.installs), cost = sum(c.cur.cost);
      return {
        c, views, prevViews: c.prev_totals.views, reelViews: sum(c.cur.reel_views), installs, prevInstalls: c.prev_totals.installs,
        ipk: ratio(installs, views / 1000), posts: sum(c.cur.posts), followers: c.followers, cost,
        cpm: costRatio(cost, views / 1000), cpi: costRatio(cost, installs), chg: change(views, c.prev_totals.views), net: sum(c.cur.follows),
        perReel: ratio(sum(c.cur.reel_views), sum(c.cur.posts)), avgPost: c.avg_views_per_post,
        visits: sum(c.cur.clicks || []),
      };
    });
    const cols = [
      ["channel", "Channel", r => r.c.username, "left"],
      ...(state.app === "all" && state.apps.apps.length ? [["app", "App", r => appName(r.c.app_id ?? "none"), "left"]] : []),
      ["followers", "Followers", r => r.followers],
      ["views", "Views", r => r.views],
      ["chg", "Δ views", r => r.chg],
      ["trend", "Daily views", null],
      ["posts", "Reels", r => r.posts],
      ["perReel", "Reel views / reel", r => r.perReel],
      ["avgPost", "Avg views / post", r => r.avgPost],
      ...(d.has_clicks ? [["visits", "Bio visits", r => r.visits]] : []),
      ["installs", "Downloads", r => r.installs],
      ["ipk", "Downloads / 1K views", r => r.ipk],
      ["cpm", "CPM", r => r.cpm],
      ["cpi", "CPI", r => r.cpi],
      ["net", "Net followers", r => r.net],
      ["top", "Top reel this period", null, "left"],
    ];
    const s = state.tableSort;
    const col = cols.find(c => c[0] === s.key);
    if (col && col[2]) rows.sort((a, b) => {
      const va = col[2](a), vb = col[2](b);
      if (va == null) return 1; if (vb == null) return -1;
      return (typeof va === "string" ? va.localeCompare(vb) : va - vb) * (s.asc ? 1 : -1);
    });
    const color = C().views;
    let html = `<table class="data board"><thead><tr>${sortHeads(cols, s, s.key)}</tr></thead><tbody>`;
    for (const r of rows) {
      const t = r.c.top_reel;
      html += `<tr class="click" data-id="${esc(r.c.id)}">
        <th scope="row" class="left"><div class="chan">${avatar(r.c)}<a href="#/channel/${encodeURIComponent(r.c.id)}">@${esc(r.c.username)}</a>${r.c.last_error ? ` <span class="err" title="${esc(r.c.last_error)}">⚠<span class="sr-only"> sync failing: ${esc(r.c.last_error)}</span></span>` : ""}</div></th>
        ${state.app === "all" && state.apps.apps.length ? `<td class="left"><button type="button" class="linklike" data-app="${esc(String(r.c.app_id ?? "none"))}">${esc(appName(r.c.app_id ?? "none"))}</button></td>` : ""}
        <td>${fmt.num(r.followers)}</td>
        <td><b>${fmt.num(r.views)}</b></td>
        <td>${delta(r.views, r.prevViews)}</td>
        <td>${sparkline(r.c.cur.views, color)}</td>
        <td>${r.posts}</td>
        <td>${fmt.num(r.perReel)}</td>
        <td>${r.avgPost == null ? "—" : fmt.num(r.avgPost)}</td>
        ${d.has_clicks ? `<td>${fmt.num(r.visits)}</td>` : ""}
        <td>${d.has_installs ? fmt.num(r.installs) : "—"}</td>
        <td>${r.ipk == null ? "—" : r.ipk.toFixed(2)}</td>
        <td>${fmt.money(r.cpm)}</td>
        <td>${fmt.money(r.cpi)}</td>
        <td>${fmt.num(r.net)}</td>
        <td class="left">${t ? `<a href="${esc(t.permalink || "#/channel/" + r.c.id)}" target="_blank" rel="noopener" onclick="event.stopPropagation()" class="caption top-reel"><b>${fmt.num(t.views)}</b> ${esc((t.caption || "untitled").slice(0, 60))}</a>` : `<span class="muted">—</span>`}</td>
      </tr>`;
    }
    html += `</tbody></table>`;
    const host = document.getElementById("board");
    host.innerHTML = html;
    bindSortHeads(host, k => {
      state.tableSort = { key: k, asc: state.tableSort.key === k ? !state.tableSort.asc : k === "channel" };
      renderBoard(d);
    });
    host.querySelectorAll("tr.click").forEach(tr => tr.onclick = ev => { if (!ev.target.closest("a, button")) location.hash = "#/channel/" + encodeURIComponent(tr.dataset.id); });
  }

  // ------------------------------------------------------------------ channel
  async function renderChannel(id) {
    const d = await api(`/api/channel/${encodeURIComponent(id)}?days=${state.days}`);
    const a = d.account, D = d.daily;
    setBanner(a.is_demo);
    const views = sum(D.views), installs = sum(D.installs), cost = sum(D.cost);
    const ipkD = d.dates.map((_, i) => (D.views[i] ? D.installs[i] / D.views[i] * 1000 : null));
    const cpmD = d.dates.map((_, i) => (D.cost[i] && D.views[i] ? D.cost[i] / D.views[i] * 1000 : null));
    const cpiD = d.dates.map((_, i) => (D.cost[i] && D.installs[i] ? D.cost[i] / D.installs[i] : null));
    setPage(`<span class="title-avatar">${avatar(a)}</span>@${esc(a.username)}`,
      `<span class="meta-row">${a.last_synced_at ? `<span class="updated"><svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="6.2"/><path d="M8 4.6V8l2.2 1.4"/></svg>Synced ${ago(a.last_synced_at)}</span>` : "Never synced"}${syncButton(a)}</span>`);
    bindSyncButtons(document.getElementById("pageMeta"));
    $app.innerHTML = `
      <p class="sub status">${a.app_id ? `<button type="button" class="linklike" data-app="${a.app_id}">${esc(a.app_name || "App")}</button> · ` : ""}${a.name ? esc(a.name) + " · " : ""}${fmt.num(a.followers)} followers · UTM key <code>${esc(a.utm_key)}</code> · ${a.api_host === "facebook" ? "Unified / Facebook Login" : "Instagram Login"}${a.last_error ? ` · <span class="err">⚠ ${esc(a.last_error)}</span>` : ""}</p>
      <div class="kpi-groups">
        ${kpiGroup("Conversion",
          kpi("Downloads / 1K views", views && installs ? (installs / views * 1000).toFixed(2) : "—", "", installs ? "Downloads ÷ views × 1,000" : "Needs downloads: import them in Settings", !!installs, { values: installs ? ipkD : [], color: C().installs }) +
          kpi("Downloads", fmt.num(installs), "", "Attributed to the bio link (PostHog)", false, { values: D.installs, color: C().installs }))}
        ${kpiGroup("Reach",
          kpi("Views", fmt.num(views), "", "Every view of reels, posts and stories", !installs, { values: D.views, color: C().views }) +
          kpi("Reel views", fmt.num(sum(D.reel_views)), "", views ? `${Math.round(sum(D.reel_views) / views * 100)}% of all views` : "", false, { values: D.reel_views, color: C().reel }))}
        ${kpiGroup("Content",
          kpi("Avg views per post", d.avg_views_per_post == null ? "—" : fmt.num(d.avg_views_per_post), "", "Average lifetime views of this channel's reels posted in this period, as of the latest sync", false) +
          kpi("High performers", fmt.full(d.high_performers.length), "", `Reels posted in this period with at least ${d.high_rule.factor}× this channel's usual views`, false))}
        ${kpiGroup("Cost",
          kpi("CPM", fmt.money(costRatio(cost, views / 1000)), "", cost ? "Your spend ÷ views × 1,000" : "No spend entered", false, { values: cpmD, color: C().muted }) +
          kpi("CPI", fmt.money(costRatio(cost, installs)), "", cost ? "Your spend ÷ downloads" : "No spend entered", false, { values: cpiD, color: C().muted }))}
        ${kpiGroup("Audience",
          kpi("Reach (sum of daily)", fmt.num(sum(D.reach)), "", "Daily reach counts a person once per day", false, { values: D.reach, color: C().views }) +
          (d.has_clicks
            ? kpi("Bio link visits", fmt.num(sum(D.clicks)), "", `People who opened this channel's bio link (PostHog UTM) · ${fmt.num(sum(D.store_clicks))} tapped a store button`, false, { values: D.clicks, color: C().reel })
            : kpi("Bio link taps (Meta)", fmt.num(sum(D.link_taps)), "", "Meta's website_clicks. Meta may under-count taps on Instagram's Links section; import UTM visits from PostHog for your own count", false, { values: D.link_taps, color: C().reel })))}
      </div>
      <div class="stack">
        <div class="card"><div class="card-head"><h2>Daily views</h2><div class="legend"><span><i style="background:${C().views}"></i>All views</span><span><i class="line" style="background:${C().reel}"></i>Reel views</span><span><i style="background:${C().muted};border-radius:50%"></i>Reels posted</span></div></div><div id="cV"></div></div>
        <div class="grid two">
          <div class="card"><div class="card-head"><h2>Daily downloads</h2><span class="sub">link-in-bio UTM</span></div><div id="cI"></div></div>
          <div class="card"><div class="card-head"><h2>${d.has_clicks ? "Bio link visits" : "Bio link taps (Meta)"}</h2>${d.has_clicks
            ? `<div class="legend"><span><i style="background:${C().reel}"></i>Visits (PostHog)</span><span><i class="line" style="background:${C().installs}"></i>Store clicks</span><span><i class="line" style="background:${C().muted}"></i>Taps reported by Meta</span></div>`
            : `<span class="sub">Meta's count, often low · import from PostHog for your own</span>`}</div><div id="cT"></div></div>
        </div>
        ${topReelsCard(d.reels.filter(r => r.views_in_range > 0).sort((x, y) => y.views_in_range - x.views_in_range).slice(0, 8)
          .map(r => ({ ...r, account_id: a.id, username: a.username, lifetime_views: r.lifetime.views })),
          { span: `${fmt.date(d.dates[0])} to ${fmt.date(d.dates[d.dates.length - 1])}`, showChannel: false })}
        ${d.high_performers.length ? highPerformersCard(d.high_performers, d.high_rule, false) : ""}
        <div class="card" id="reelDetail" hidden></div>
        <div class="card"><div class="card-head"><h2>Reels</h2><span class="sub">views gained in this period come from day-over-day snapshots · click a reel for its daily curve</span></div><div class="table-wrap" id="cR"></div></div>
      </div>`;
    const draw = () => {
      timeseries(document.getElementById("cV"), { dates: d.dates, markers: D.posts, height: 240,
        series: [{ label: "All views", color: C().views, values: D.views, type: "area" }, { label: "Reel views", color: C().reel, values: D.reel_views, type: "line" }] });
      timeseries(document.getElementById("cI"), { dates: d.dates, height: 200, series: [{ label: "Downloads", color: C().installs, values: D.installs, type: "bar" }] });
      timeseries(document.getElementById("cT"), { dates: d.dates, height: 200, series: d.has_clicks
        ? [{ label: "Visits", color: C().reel, values: D.clicks, type: "bar" }, { label: "Store clicks", color: C().installs, values: D.store_clicks, type: "line" }, { label: "Meta taps", color: C().muted, values: D.link_taps, type: "line" }]
        : [{ label: "Meta taps", color: C().reel, values: D.link_taps, type: "bar" }] });
    };
    draw();
    onResize(draw);
    renderReelTable(document.getElementById("cR"), d.reels.map(r => ({ ...r, username: a.username })), false);
  }

  // ------------------------------------------------------------------ reels
  async function renderReels() {
    await loadApps();
    const d = await api(`/api/reels?days=${state.days}&${appQuery()}`);
    setBanner(d.reels.length && d.reels[0].account_id.startsWith("demo_"));
    const list = d.reels.filter(r => !state.channel || r.account_id === state.channel);
    const who = state.channel ? `@${esc((list[0] || {}).username || (state.apps.channels.find(c => c.id === state.channel) || {}).username || "")}` : state.app === "all" ? "all channels" : `${esc(appName(state.app))}'s channels`;
    setPage(`Reels${state.app !== "all" ? ` · ${esc(appName(state.app))}` : ""}`, "");
    $app.innerHTML = `
      <p class="sub status">${list.length} reel${list.length === 1 ? "" : "s"} posted in the last ${state.days} days, across ${who} · pick a channel above to narrow it down</p>
      <div class="card" id="reelDetail" hidden></div>
      <div class="card section"><div class="table-wrap" id="rt"></div></div>`;
    const draw = () => renderReelTable(document.getElementById("rt"), list, true);
    draw();
  }

  function renderReelTable(host, reels, showChannel) {
    const cols = [
      ["thumb", "", null],
      ...(showChannel ? [["username", "Channel", r => r.username, "left"]] : []),
      ["caption", "Reel", r => r.caption || "", "left"],
      ["posted", "Posted", r => r.posted_date],
      ["views", "Views (lifetime)", r => r.lifetime.views],
      ...(showChannel ? [] : [["inrange", "Views this period", r => r.views_in_range]]),
      ["d1", "Day-1 views", r => r.first_day_views],
      ...(showChannel ? [["d3", "First 3 days", r => r.first3_views]] : []),
      ["reach", "Reach", r => r.lifetime.reach],
      ["watch", "Avg watch", r => r.avg_watch_time_ms],
      ["shares", "Shares", r => r.lifetime.shares],
      ["saved", "Saves", r => r.lifetime.saved],
      ["er", "Engagement / reach", r => ratio(r.lifetime.total_interactions, r.lifetime.reach)],
    ];
    const s = state.reelSort;
    const col = cols.find(c => c[0] === s.key) || cols.find(c => c[0] === "views");
    const rows = [...reels].sort((a, b) => {
      const va = col[2](a), vb = col[2](b);
      if (va == null) return 1; if (vb == null) return -1;
      return (typeof va === "string" ? va.localeCompare(vb) : va - vb) * (s.asc ? 1 : -1);
    }).slice(0, 500);
    let html = `<table class="data"><thead><tr>${sortHeads(cols, s, col[0])}</tr></thead><tbody>`;
    for (const r of rows) {
      const L = r.lifetime;
      const er = ratio(L.total_interactions, L.reach);
      html += `<tr class="click" data-id="${esc(r.id)}">
        <td>${r.thumbnail_url ? `<img class="thumb" src="${esc(r.thumbnail_url)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : `<span class="thumb"></span>`}</td>
        ${showChannel ? `<td class="left"><a href="#/channel/${encodeURIComponent(r.account_id)}" onclick="event.stopPropagation()">@${esc(r.username)}</a></td>` : ""}
        <td class="left"><span class="caption">${esc(r.caption || "untitled")}</span>${r.permalink ? ` <a href="${esc(r.permalink)}" target="_blank" rel="noopener" onclick="event.stopPropagation()" class="muted">↗</a>` : ""}</td>
        <td>${fmt.date(r.posted_date)}</td>
        <td><b>${fmt.num(L.views)}</b></td>
        ${showChannel ? "" : `<td>${fmt.num(r.views_in_range)}</td>`}
        <td>${fmt.num(r.first_day_views)}</td>
        ${showChannel ? `<td>${fmt.num(r.first3_views)}</td>` : ""}
        <td>${fmt.num(L.reach)}</td>
        <td>${r.avg_watch_time_ms ? (r.avg_watch_time_ms / 1000).toFixed(1) + "s" : "—"}</td>
        <td>${fmt.num(L.shares)}</td>
        <td>${fmt.num(L.saved)}</td>
        <td>${er == null ? "—" : (er * 100).toFixed(1) + "%"}</td>
      </tr>`;
    }
    html += `</tbody></table>${reels.length > 500 ? `<div class="sub" style="margin-top:8px">Showing the top 500 of ${reels.length}.</div>` : ""}${!reels.length ? `<div class="empty">No reels in this period.</div>` : ""}`;
    host.innerHTML = html;
    bindSortHeads(host, k => {
      state.reelSort = { key: k, asc: state.reelSort.key === k ? !state.reelSort.asc : false };
      renderReelTable(host, reels, showChannel);
    });
    host.querySelectorAll("tr.click").forEach(tr => tr.onclick = () => showReel(tr.dataset.id));
  }

  async function showReel(id) {
    const box = document.getElementById("reelDetail");
    const d = await api(`/api/reel/${encodeURIComponent(id)}`);
    box.hidden = false;
    const dates = d.daily_views.map(x => x.date);
    const last = d.snapshots[d.snapshots.length - 1] || {};
    box.innerHTML = `<div class="card-head"><div><h2>@${esc(d.reel.username)} · ${esc((d.reel.caption || "untitled").slice(0, 90))}</h2>
      <div class="sub">posted ${fmt.date(d.reel.posted_date)} · ${fmt.full(last.views)} lifetime views as of ${last.snap_date ? fmt.date(last.snap_date) : "—"}${d.reel.permalink ? ` · <a href="${esc(d.reel.permalink)}" target="_blank" rel="noopener">open on Instagram ↗</a>` : ""}</div></div>
      <button class="btn" id="closeReel">Close</button></div>
      ${dates.length ? `<div id="reelChart"></div>` : `<div class="empty">Not enough snapshots yet. Daily views appear after the second daily sync.</div>`}`;
    document.getElementById("closeReel").onclick = () => (box.hidden = true);
    if (dates.length) timeseries(document.getElementById("reelChart"), { dates, height: 200, series: [{ label: "Views gained", color: C().views, values: d.daily_views.map(x => x.views), type: "bar" }] });
    box.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // ------------------------------------------------------------------ settings
  // The hosted dashboard is view-only: it shows status and can only ask the Mac to sync.
  function requestStatus(r) {
    if (!r) return "No sync requested yet.";
    const at = x => new Date(x.replace(" ", "T") + "Z").toLocaleString();
    if (!r.finished_at && r.started_at) return `Sync running on the Mac since ${esc(at(r.started_at))}…`;
    if (!r.finished_at) return `Sync requested ${esc(at(r.requested_at))}. The Mac picks it up within about 15 minutes, while it's on.`;
    return `Last requested sync finished ${esc(at(r.finished_at))}: ${esc(r.result || "")}.`;
  }
  function renderHostedSettings(d, params) {
    const real = d.accounts.filter(a => !a.is_demo);
    const appOf = id => (d.apps.find(p => String(p.id) === String(id)) || {}).name || "No app";
    const flash = params.get("ok") ? `<div class="flash ok">✓ ${esc(params.get("ok"))}</div>` : params.get("err") ? `<div class="flash bad">⚠ ${esc(params.get("err"))}</div>` : "";
    const pending = d.sync_request && !d.sync_request.finished_at;
    $app.innerHTML = `${flash}
      <div class="stack" style="margin-top:14px">
      <div class="card">
        <div class="card-head"><h2>Refresh the data</h2><span class="sub">This dashboard is view-only. Syncs run on the Mac that holds the Instagram access, every morning and when asked.</span></div>
        <div class="controls"><button type="button" class="btn primary" id="reqSync" ${pending ? "disabled" : ""}>${pending ? "Sync requested" : "Request sync"}</button></div>
        <p class="sub" id="reqStatus" style="margin-top:8px">${requestStatus(d.sync_request)}</p>
        <p class="sub">Each channel syncs once a day (Meta's day, ${esc(d.config.report_tz)}); a request also refreshes downloads from PostHog. Connecting accounts, apps and spend are managed on the Mac.</p>
      </div>
      <div class="card">
        <div class="card-head"><h2>Channels (${real.length})</h2></div>
        ${real.length ? `<div class="table-wrap"><table class="data"><thead><tr><th class="left">Account</th><th class="left">App</th><th class="left">UTM key</th><th>Last sync</th><th class="left">Status</th></tr></thead><tbody>
        ${real.map(a => `<tr><td class="left">@${esc(a.username)}</td><td class="left">${esc(appOf(a.app_id))}</td><td class="left"><code>${esc(a.utm_key || a.username)}</code></td>
          <td>${a.last_synced_at ? new Date(a.last_synced_at).toLocaleString() : "never"}</td>
          <td class="left">${a.last_error ? `<span class="err">⚠ ${esc(a.last_error.slice(0, 90))}</span>` : a.active ? "✓ active" : "paused"}</td></tr>`).join("")}
        </tbody></table></div>` : `<p class="sub">No channels yet.</p>`}
      </div>
      <div class="card">
        <div class="card-head"><h2>Recent runs</h2></div>
        <table class="data"><thead><tr><th class="left">Started</th><th class="left">Kind</th><th class="left">Status</th><th class="left">Detail</th><th>API calls</th></tr></thead><tbody>
        ${d.log.map(l => `<tr><td class="left">${new Date(l.started_at).toLocaleString()}</td><td class="left">${esc(l.kind)}</td><td class="left">${esc(l.status || "")}</td><td class="left">${esc(l.detail || "")}</td><td>${l.api_calls ?? ""}</td></tr>`).join("")}
        </tbody></table>
      </div>
      <div class="card">
        <div class="card-head"><h2>Compliance pages</h2></div>
        <div>Privacy policy: <a href="/privacy" target="_blank">/privacy</a> · Data deletion instructions: <a href="/data-deletion" target="_blank">/data-deletion</a></div>
      </div>
      </div>`;
    document.getElementById("reqSync").onclick = async () => {
      const b = document.getElementById("reqSync");
      b.disabled = true;
      try {
        const r = await post("/api/sync-request");
        b.textContent = "Sync requested";
        document.getElementById("reqStatus").innerHTML = requestStatus(r.request);
      } catch (e) {
        b.disabled = false;
        alertBox(`Couldn't request a sync: ${e.message}`);
      }
    };
  }

  async function renderSettings(params) {
    const d = await api(`/api/settings`);
    setBanner(false);
    setPage("Settings", "");
    if (d.config.hosted) return renderHostedSettings(d, params);
    const real = d.accounts.filter(a => !a.is_demo);
    const demo = d.accounts.filter(a => a.is_demo);
    const now = Date.now() / 1000;
    const flash = params.get("ok") ? `<div class="flash ok">✓ ${esc(params.get("ok"))}</div>` : params.get("err") ? `<div class="flash bad">⚠ ${esc(params.get("err"))}</div>` : "";
    $app.innerHTML = `${flash}
      <div class="stack" style="margin-top:14px">
      <div class="card howto">
        <div class="card-head"><h2>Connect Instagram accounts</h2><span class="sub">official Instagram Graph API ${esc(d.config.graph_version)}, read-only insights</span></div>
        <div class="grid two">
          ${d.config.login_mode === "unified" ? `<div><b>Option A: Unified Login</b> <span class="pill">no Facebook Page needed</span>
            <ol><li>Add the account as an Instagram Tester on your Meta app and accept the invite in Instagram.</li>
            <li>Click <b>Connect</b>, log in, pick the business portfolio that owns the account, and tick the account. Fanout asks only for read-only insights.</li>
            <li>Repeat for each account, or tick several at once if one portfolio owns them. The token doesn't expire unless you set it to.</li></ol>` : `<div><b>Option A: Instagram Login</b> <span class="pill">no Facebook Page needed</span>
            <ol><li>Log in to Instagram in this browser as the account you want to add.</li>
            <li>Click <b>Connect</b>, then approve <code>instagram_business_basic</code> and <code>instagram_business_manage_insights</code>.</li>
            <li>Log out and repeat for each account. Tokens renew automatically every 60 days.</li></ol>`}
            ${d.config.instagram_login ? `<a class="btn primary" href="/connect/instagram">Connect an Instagram account</a>` : `<div class="flash bad">Set <code>IG_APP_ID</code> and <code>IG_APP_SECRET</code> in <code>.env</code> and restart.</div>`}
            <p class="sub">${d.config.login_mode === "unified"
              ? "Uses Meta's <b>Unified Login</b> with your login configuration. In the login window, pick the business portfolio that owns the account, then tick the Instagram account to share."
              : "Uses the older <b>Instagram Login</b>. Apps created since late 2026 can only use Unified Login: set <code>META_LOGIN_CONFIG_ID</code> in <code>.env</code> and restart."}
              Redirect URL to register with Meta: <code>${esc(d.config.redirect_uri)}</code>${d.config.redirect_uri.startsWith("https://") ? "" : ` <span class="err">⚠ Meta only accepts https addresses. Put Fanout behind a tunnel or HTTPS proxy and set <code>FANOUT_PUBLIC_URL</code>.</span>`}</p>
          </div>
          <div><b>Option B: Business Manager system user</b> <span class="pill">one token for all accounts</span>
            <ol><li>Link each Instagram account to a Facebook Page in your Business Portfolio.</li>
            <li>Create a system user, assign it the Pages and Instagram accounts, and generate a token with <code>instagram_basic</code>, <code>instagram_manage_insights</code>, <code>pages_show_list</code> and <code>pages_read_engagement</code>.</li>
            <li>Run <code>python3 -m fanout add-system-user &lt;TOKEN&gt;</code>.</li></ol>
          </div>
        </div>
      </div>

      <div class="card" id="appsCard">
        <div class="card-head"><h2>Apps (${d.apps.length})</h2><span class="sub">group channels by the mobile app they drive downloads to; the top bar then switches between apps</span></div>
        ${d.apps.length ? `<table class="data"><thead><tr><th scope="col" class="left">App name</th><th scope="col">Channels</th><th scope="col"></th></tr></thead><tbody>
          ${d.apps.map(p => `<tr><td class="left"><input type="text" data-app-name="${p.id}" value="${esc(p.name)}" aria-label="Name of app ${esc(p.name)}" size="28" maxlength="80"></td>
            <td>${p.channels}</td>
            <td><button type="button" class="btn" data-app-save="${p.id}">Save name</button> <button type="button" class="btn danger" data-app-del="${p.id}" data-name="${esc(p.name)}">Delete app</button></td></tr>`).join("")}
        </tbody></table>` : `<p class="sub">No apps yet. Add one for each mobile app, then pick its channels in the Accounts table below.</p>`}
        <div class="form-row" style="margin-top:12px">
          <label>New app<input type="text" id="appNew" placeholder="e.g. Roadtrip Planner" maxlength="80"></label>
          <button type="button" class="btn primary" id="appAdd">Add app</button>
        </div>
        ${demo.length && !real.length ? `<p class="sub" style="margin-top:8px">The demo data comes with its own 3 sample apps; apps you add here are for your real channels.</p>` : ""}
      </div>

      <div class="card">
        <div class="card-head"><h2>Accounts (${real.length})</h2>
          <div class="controls"><button class="btn" id="syncBtn" ${real.some(a => a.active && !a.synced_today) ? "" : `disabled title="Every channel has synced today. Next sync possible ${esc(localTime(d.next_sync_at))}."`}>Sync all channels</button>
          <button class="btn" id="mbBtn" ${d.config.posthog ? "" : "disabled title='Set POSTHOG_API_KEY and POSTHOG_PROJECTS in .env'"}>Import from PostHog</button></div></div>
        ${real.length ? `<div class="table-wrap"><table class="data"><thead><tr><th>Account</th><th class="left">App</th><th class="left">UTM key (utm_campaign)</th><th>Login</th><th>Token</th><th>Last sync</th><th class="left">Status</th><th></th></tr></thead><tbody>
        ${real.map(a => `<tr><td>@${esc(a.username)}</td>
          <td class="left"><select data-acc-app="${esc(a.id)}" aria-label="App for @${esc(a.username)}"><option value="">No app</option>${d.apps.map(p => `<option value="${p.id}" ${String(a.app_id) === String(p.id) ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></td>
          <td class="left"><input type="text" data-utm="${esc(a.id)}" value="${esc(a.utm_key || "")}" placeholder="${esc(a.username)}" size="18"></td>
          <td>${a.api_host === "facebook" ? "Facebook" : "Instagram"}</td>
          <td>${a.token_expires_at ? (a.token_expires_at < now ? `<span class="err">expired</span>` : Math.round((a.token_expires_at - now) / 86400) + " days") : "no expiry"}</td>
          <td>${a.last_synced_at ? new Date(a.last_synced_at).toLocaleString() : "never"}</td>
          <td class="left">${a.last_error ? `<span class="err">⚠ ${esc(a.last_error.slice(0, 90))}</span>` : a.active ? "✓ active" : "paused"}</td>
          <td class="row-actions">${syncButton({ ...a, connected: true }, d.next_sync_at)} <button class="btn" data-toggle="${esc(a.id)}" data-active="${a.active}">${a.active ? "Pause" : "Resume"}</button> <button class="btn danger" data-forget="${esc(a.id)}" data-name="${esc(a.username)}">Delete data</button></td></tr>`).join("")}
        </tbody></table></div>
        <p class="sub" style="margin-top:8px">Each channel syncs once a day (Meta's day, ${esc(d.config.report_tz)}), whether from the daily job or a button here. Next window opens ${esc(localTime(d.next_sync_at))}.</p>` : `<div class="empty">No real accounts connected yet.</div>`}
        <pre class="log" id="jobLog" ${d.job.log.length || d.job.running ? "" : "hidden"}>${esc(d.job.log.join("\n"))}</pre>
      </div>

      ${d.unmapped.length ? `<div class="card"><div class="card-head"><h2>UTM values with no channel</h2><span class="sub">downloads PostHog reported for utm_campaign values no account's UTM key matches</span></div>
        <table class="data"><thead><tr><th class="left">UTM value</th><th>Downloads</th><th class="left">Assign to</th></tr></thead><tbody>
        ${d.unmapped.map(u => `<tr><td class="left"><code>${esc(u.utm_value)}</code></td><td>${fmt.full(u.installs)}</td><td class="left"><select data-assign="${esc(u.utm_value)}"><option value="">choose…</option>${real.map(a => `<option value="${esc(a.id)}">@${esc(a.username)}</option>`).join("")}</select></td></tr>`).join("")}
        </tbody></table></div>` : ""}

      <div class="card">
        <div class="card-head"><h2>Spend, for CPM and CPI</h2><span class="sub">Organic reels have no CPM from Meta. Enter what a channel costs you (creators, editing, boosts) and Fanout spreads it over the dates.</span></div>
        <div class="form-row">
          <label>Channel<select id="costAcc">${(real.length ? real : demo).map(a => `<option value="${esc(a.id)}">@${esc(a.username)}</option>`).join("")}</select></label>
          <label>Amount<input type="number" id="costAmt" min="0" step="0.01" placeholder="500"></label>
          <label>From<input type="date" id="costFrom"></label>
          <label>To<input type="date" id="costTo"></label>
          <label>Note<input type="text" id="costNote" placeholder="editor, December"></label>
          <button class="btn primary" id="costAdd">Add spend</button>
        </div>
        <div class="sub" style="margin-top:6px">Bulk: <code>python3 -m fanout import-costs costs.csv</code> (columns username, amount, start, end, note).</div>
      </div>

      <div class="card">
        <div class="card-head"><h2>Recent runs</h2></div>
        <table class="data"><thead><tr><th class="left">Started</th><th class="left">Kind</th><th class="left">Status</th><th class="left">Detail</th><th>API calls</th></tr></thead><tbody>
        ${d.log.map(l => `<tr><td class="left">${new Date(l.started_at).toLocaleString()}</td><td class="left">${esc(l.kind)}</td><td class="left">${esc(l.status || "")}</td><td class="left">${esc(l.detail || "")}</td><td>${l.api_calls ?? ""}</td></tr>`).join("") || `<tr><td colspan="5" class="left muted">No runs yet.</td></tr>`}
        </tbody></table>
      </div>

      <div class="card">
        <div class="card-head"><h2>Demo data</h2><span class="sub">${demo.length} simulated channels loaded</span></div>
        <div class="controls"><button class="btn" id="demoSeed">Load / reset demo data</button><button class="btn danger" id="demoClear" ${demo.length ? "" : "disabled"}>Remove demo data</button></div>
      </div>

      <div class="card">
        <div class="card-head"><h2>Compliance pages</h2><span class="sub">Meta requires these URLs in the App Dashboard</span></div>
        <div>Privacy policy: <a href="/privacy" target="_blank">/privacy</a> · Data deletion instructions: <a href="/data-deletion" target="_blank">/data-deletion</a> · Day boundaries: <code>${esc(d.config.report_tz)}</code></div>
      </div>
      </div>`;

    const t = new Date(), ymd = x => `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}-${String(x.getDate()).padStart(2, "0")}`;
    document.getElementById("costFrom").value = ymd(new Date(t.getFullYear(), t.getMonth(), 1));
    document.getElementById("costTo").value = ymd(new Date(t.getFullYear(), t.getMonth() + 1, 0));

    const watchJob = async () => {
      const log = document.getElementById("jobLog");
      if (!log) return;
      log.hidden = false;
      const j = await api("/api/job");
      log.textContent = j.log.join("\n") + (j.running ? "\n… running" : "\n" + JSON.stringify(j.result));
      if (j.running) setTimeout(watchJob, 1500); else setTimeout(() => route(), 800);
    };
    if (d.job.running) watchJob();
    const start = async (path, body) => { const r = await post(path, body); if (!r.started) alertBox("A job is already running."); watchJob(); };
    document.getElementById("syncBtn").onclick = () => start("/api/sync");
    bindSyncButtons($app);
    document.getElementById("mbBtn").onclick = () => start("/api/import/posthog");
    const appAdd = async () => {
      const name = document.getElementById("appNew").value.trim();
      if (!name) { document.getElementById("appNew").focus(); return; }
      await post("/api/apps", { name });
      await loadApps();
      location.hash = "#/settings?ok=" + encodeURIComponent(`Added ${name}. Now choose its channels in the Accounts table.`);
    };
    document.getElementById("appAdd").onclick = appAdd;
    document.getElementById("appNew").onkeydown = e => { if (e.key === "Enter") appAdd(); };
    $app.querySelectorAll("[data-app-save]").forEach(b => b.onclick = async () => {
      const name = $app.querySelector(`[data-app-name="${b.dataset.appSave}"]`).value.trim();
      if (!name) return;
      await post(`/api/apps/${b.dataset.appSave}/update`, { name });
      await loadApps();
      alertBox(`Renamed to ${name}.`);
    });
    $app.querySelectorAll("[data-app-del]").forEach(b => b.onclick = async () => {
      if (!b.dataset.armed) { b.dataset.armed = "1"; b.textContent = `Confirm: delete ${b.dataset.name}?`; return; }
      await post(`/api/apps/${b.dataset.appDel}/delete`);
      await loadApps();
      route();
    });
    $app.querySelectorAll("[data-acc-app]").forEach(s => s.onchange = async () => {
      await post(`/api/accounts/${encodeURIComponent(s.dataset.accApp)}/update`, { app_id: s.value || null });
      await loadApps();
      alertBox("Saved. The channel now counts under " + (s.value ? s.selectedOptions[0].textContent : "no app") + ".");
    });
    $app.querySelectorAll("[data-utm]").forEach(i => i.onchange = () => post(`/api/accounts/${encodeURIComponent(i.dataset.utm)}/update`, { utm_key: i.value }));
    $app.querySelectorAll("[data-toggle]").forEach(b => b.onclick = async () => { await post(`/api/accounts/${encodeURIComponent(b.dataset.toggle)}/update`, { active: b.dataset.active !== "1" }); route(); });
    $app.querySelectorAll("[data-forget]").forEach(b => b.onclick = async () => {
      if (b.dataset.armed) { await post(`/api/accounts/${encodeURIComponent(b.dataset.forget)}/forget`); route(); return; }
      b.dataset.armed = "1"; b.textContent = `Confirm: delete @${b.dataset.name}`;
    });
    $app.querySelectorAll("[data-assign]").forEach(s => s.onchange = async () => { if (!s.value) return; await post("/api/unmapped/assign", { utm_value: s.dataset.assign, account_id: s.value }); alertBox("Mapped. Re-run the PostHog import to pull those downloads in."); });
    document.getElementById("costAdd").onclick = async () => {
      const amt = document.getElementById("costAmt").value;
      if (!amt) return;
      const r = await post("/api/costs", { account_id: document.getElementById("costAcc").value, amount: amt, start: document.getElementById("costFrom").value, end: document.getElementById("costTo").value, note: document.getElementById("costNote").value });
      alertBox(`Added, spread over ${r.days} days.`);
    };
    document.getElementById("demoSeed").onclick = async () => { await post("/api/demo"); location.hash = "#/overview"; };
    document.getElementById("demoClear").onclick = async () => { await post("/api/demo", { clear: true }); await loadApps(); route(); };
  }

  function alertBox(msg) {
    const el = document.createElement("div");
    el.className = "flash ok";
    el.textContent = msg;
    $app.prepend(el);
    setTimeout(() => el.remove(), 4000);
  }

  // ------------------------------------------------------------------ router
  let resizeFn = null;
  function onResize(fn) { resizeFn = fn; }
  let rt;
  window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => resizeFn && resizeFn(), 150); });

  async function route() {
    const [path, query] = (location.hash.slice(1) || "/overview").split("?");
    const params = new URLSearchParams(query || "");
    const parts = path.split("/").filter(Boolean);
    const tab = parts[0] === "channel" ? "overview" : parts[0] || "overview";
    // The channel chip shows the open channel; on the Reels page it filters instead of navigating.
    if (parts[0] === "channel") {
      state.channel = decodeURIComponent(parts[1] || "");
      const ch = (state.apps.channels || []).find(c => c.id === state.channel);
      const own = ch ? (ch.app_id == null ? "none" : String(ch.app_id)) : null;
      if (ch && state.app !== "all" && own !== state.app) chooseApp(own);
    }
    else if (parts[0] !== "reels") state.channel = "";
    renderChannelPicker();
    document.querySelectorAll("#tabs a").forEach(a => {
      const on = a.dataset.tab === tab;
      a.classList.toggle("active", on);
      if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    });
    document.getElementById("filterbar").hidden = tab === "settings";
    resizeFn = null;
    hideTip();
    $app.setAttribute("aria-busy", "true");
    try {
      if (parts[0] === "channel") await renderChannel(decodeURIComponent(parts[1]));
      else if (parts[0] === "reels") await renderReels();
      else if (parts[0] === "settings") await renderSettings(params);
      else await renderOverview();
    } catch (e) {
      $app.innerHTML = `<div class="card empty"><h2>This page didn't load</h2><p class="sub">The dashboard server answered: ${esc(e.message)}</p><p><button type="button" class="btn primary" id="retry">Try again</button> <a class="btn" href="#/settings">Open the sync log</a></p></div>`;
      document.getElementById("retry").onclick = route;
    } finally {
      $app.removeAttribute("aria-busy");
    }
  }

  const setRange = b => document.querySelectorAll("#range button").forEach(x => {
    x.classList.toggle("active", x === b);
    x.setAttribute("aria-pressed", x === b ? "true" : "false");
  });
  document.querySelectorAll("#range button").forEach(b => {
    if (+b.dataset.days === state.days) setRange(b);
    else b.setAttribute("aria-pressed", "false");
    b.onclick = () => {
      state.days = +b.dataset.days;
      localStorage.setItem("fanout.days", state.days);
      setRange(b);
      route();
    };
  });
  // Collapsible sidebar: icon rail when collapsed, remembered per browser.
  const shell = document.querySelector(".shell"), sideBtn = document.getElementById("sideToggle");
  function setSide(collapsed, redraw) {
    shell.classList.toggle("collapsed", collapsed);
    sideBtn.setAttribute("aria-expanded", String(!collapsed));
    const label = collapsed ? "Expand sidebar" : "Collapse sidebar";
    sideBtn.setAttribute("aria-label", label);
    sideBtn.title = label;
    localStorage.setItem("fanout.side", collapsed ? "collapsed" : "open");
    if (redraw) setTimeout(() => resizeFn && resizeFn(), 220);  // charts re-fit the new width
  }
  setSide(localStorage.getItem("fanout.side") === "collapsed", false);
  sideBtn.onclick = () => setSide(!shell.classList.contains("collapsed"), true);
  api("/api/session").then(s => {
    if (s.hosted && !state.hosted) { state.hosted = true; document.body.classList.add("hosted"); route(); }
    if (!s.auth) return;
    const so = document.getElementById("signOut");
    so.hidden = false;
    if (s.email) { so.title = `Signed in as ${s.email}`; so.setAttribute("aria-label", `Sign out ${s.email}`); }
    document.querySelector(".side-foot").classList.add("has-auth");
  }).catch(() => {});
  const savedTheme = localStorage.getItem("fanout.theme");
  if (savedTheme) document.documentElement.dataset.theme = savedTheme;
  document.getElementById("themeToggle").onclick = () => {
    const dark = document.documentElement.dataset.theme === "dark";  // light unless someone chose dark
    document.documentElement.dataset.theme = dark ? "light" : "dark";
    localStorage.setItem("fanout.theme", document.documentElement.dataset.theme);
    route();
  };
  $app.addEventListener("click", ev => {
    const b = ev.target.closest("[data-app]");
    if (!b) return;
    ev.preventDefault();
    openApp(b.dataset.app);
  });
  document.getElementById("appSelect").onchange = e => {
    chooseApp(e.target.value);
    state.channel = "";
    if (location.hash.startsWith("#/channel")) location.hash = "#/overview"; else route();
  };
  document.getElementById("chanSelect").onchange = e => {
    const id = e.target.value;
    if (location.hash.startsWith("#/reels")) { state.channel = id; route(); return; }
    location.hash = id ? `#/channel/${encodeURIComponent(id)}` : "#/overview";
  };
  window.addEventListener("hashchange", route);
  loadApps().then(route);
})();
