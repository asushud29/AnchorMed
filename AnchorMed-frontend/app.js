const API = '[https://syndication-types-owners-logic.trycloudflare.com](https://syndication-types-owners-logic.trycloudflare.com)';   // change if your FastAPI runs elsewhere
const USER = 'demo_user';

/* Turn optional tools on or off. Each one only costs Scrapingdog credits when the user taps it.
   aiMode costs 10 credits per tap and shows an unreviewed AI answer, so it is off by default. */
const FEATURES = {care: true, trends: true, videos: true, community: true, aiMode: false};

const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const safeUrl = u => /^https?:\/\//i.test(u) ? esc(u) : '#';
let lastCheck = null;   // the most recent check-in (symptoms + clean search term)

/* Severity slider changes the sea: higher severity = rougher swell */
const hints = ['Barely there','Barely there','Mild swell','Mild swell','Moderate chop','Moderate chop','Choppy','Rough','Rough seas','Heavy seas'];
$('severity').addEventListener('input', e => {
  const v = +e.target.value, r = document.documentElement.style;
  $('sevOut').textContent = v;
  $('sevHint').textContent = hints[v - 1];
  r.setProperty('--swell', (0.35 + v * 0.16).toFixed(2));
  r.setProperty('--speed', (16 - v * 1.3).toFixed(1) + 's');
});

/* Quick-add chips: tap to add a symptom to the box */
$('chips').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return;
  const box = $('symptoms'), cur = box.value.trim().replace(/[.,]$/, '');
  box.value = cur ? `${cur}, ${b.dataset.fill}` : b.dataset.fill;
  box.focus();
});

/* Breathing guide + progress stages while research runs.
   The stages now follow the real steps sent by the backend. */
let timers = [];
const STAGE_ORDER = ['reading', 'searching', 'studies', 'writing'];
function setStage(step) {
  const idx = STAGE_ORDER.indexOf(step);
  if (idx < 0) return;
  [...$('stages').children].forEach((li, i) => li.className = i < idx ? 'done' : i === idx ? 'on' : '');
}
function startWaiting() {
  $('research').hidden = false;
  $('research').scrollIntoView({behavior: 'smooth'});
  const items = [...$('stages').children];
  items.forEach(li => li.className = '');
  items[0].className = 'on';
  let inhale = true; $('breathTxt').textContent = 'Breathe in';
  timers.push(setInterval(() => { inhale = !inhale; $('breathTxt').textContent = inhale ? 'Breathe in' : 'Breathe out'; }, 5000));
}
const stopWaiting = () => { timers.forEach(clearInterval); timers = []; $('research').hidden = true; };

/* Submit: read the SSE stream from /api/investigate/stream */
$('checkin').addEventListener('submit', async e => {
  e.preventDefault();
  const body = {user_id: USER, symptoms: $('symptoms').value.trim(), severity: +$('severity').value, duration_days: +$('days').value || 1};
  lastCheck = body;
  $('go').disabled = true; $('go').textContent = 'Anchor dropped, researching…';
  $('report').hidden = true; startWaiting();
  let result = null;
  try {
    const res = await fetch(API + '/api/investigate/stream', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const reader = res.body.getReader(), dec = new TextDecoder();
    let buf = '';
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      const parts = buf.split('\n\n'); buf = parts.pop();
      for (const p of parts) {
        if (!p.startsWith('data: ')) continue;
        const msg = JSON.parse(p.slice(6));
        if (msg.step === 'error') throw new Error(msg.message);
        if (msg.step === 'complete') { result = msg.report; lastCheck.term = msg.search_term || ''; }
        else setStage(msg.step);
      }
    }
    if (!result) throw new Error('No report received');
    $('banner').hidden = true;
  } catch (err) {
    console.error('LIVE INVESTIGATION FAILED:', err);

    $('banner').hidden = false;
    $('banner').textContent =
        'Investigation failed: ' + (err.message || String(err));

    stopWaiting();

    $('go').disabled = false;
    $('go').textContent = 'Drop anchor and check';

    return;
}
  stopWaiting(); renderReport(result);
  $('go').disabled = false; $('go').textContent = 'Drop anchor and check';
  loadHistory();
});

/* Calm report */
const level = l => /very/i.test(l) ? 3 : /less/i.test(l) ? 1 : 2;
function renderReport(r) {
  const causes = (r.common_causes || []).map(c => {
    const n = level(c.likelihood);
    return `<div class="cause"><div class="depth">${[3,2,1].map(k => `<i class="${k <= n ? 'f' : ''}"></i>`).join('')}<b>${esc(c.likelihood)}</b></div>
      <div><h4>${esc(c.cause)}</h4><p>${esc(c.plain_english_explanation)}</p></div></div>`;
  }).join('');
  const sources = r.verified_sources || [];
  const srcs = sources.map(s => `<a class="src" data-type="${esc(s.source_type)}" href="${safeUrl(s.url)}" target="_blank" rel="noopener">
      <span>${esc(s.source_type)}</span><strong>${esc(s.title)}</strong><p>${esc(s.key_takeaway)}</p></a>`).join('');
  const st = esc(r.previous_log_new_status || 'Unchanged');

  /* Filter chips only make sense when there is more than one kind of source */
  const srcFilters = new Set(sources.map(s => s.source_type)).size > 1 ? `
    <div class="filters" id="srcFilters">
      <button class="on" data-f="all">All</button>
      <button data-f="Hospital Guideline">Hospital guidelines</button>
      <button data-f="Peer-Reviewed Study">Studies</button>
    </div>` : '';

  /* "Find care near me" lives inside the when-to-see-a-doctor box */
  const care = FEATURES.care ? `
    <div class="care">
      <p><strong>Want to see someone?</strong> Find places near you.</p>
      <div class="filters" id="careKinds">
        <button class="on" data-k="urgent care clinic">Urgent care</button>
        <button data-k="emergency room hospital">Emergency room</button>
        <button data-k="general physician clinic">Doctor / clinic</button>
        <button data-k="pharmacy">Pharmacy</button>
      </div>
      <button class="copy" id="careBtn">Find care near me</button>
      <div id="careOut" class="places"></div>
    </div>` : '';

  /* Optional tools, each loaded only when tapped */
  const tools = [
    FEATURES.trends && ['trendBtn', 'How common is this search?'],
    FEATURES.videos && ['vidBtn', 'Watch short explainers'],
    FEATURES.community && ['commBtn', 'What are others saying? (stories, not evidence)'],
    FEATURES.aiMode && ['aiBtn', "What does Google's AI say?"],
  ].filter(Boolean);
  const toolsHtml = tools.length ? `
    <h3 style="margin-top:3rem">Explore further <small>(optional)</small></h3>
    <div class="tools">${tools.map(([id, label]) => `<button class="copy" id="${id}">${label}</button>`).join('')}</div>
    <div id="trendOut"></div><div id="vidOut" class="vids"></div><div id="commOut"></div><div id="aiOut"></div>` : '';

  $('report').innerHTML = `
    <h2 class="headline">${esc(r.reassurance_headline)}</h2>
    <div class="insight"><span class="badge ${st}">${st}</span><p>${esc(r.pattern_insight)}</p></div>
    <div class="changed"><strong>What changed:</strong> ${esc(r.what_changed_note)}</div>
    <h3>Most likely explanations, everyday ones first</h3>${causes}
    <h3>Where this comes from</h3>${srcFilters}<div class="srcs" id="srcList">${srcs}</div>
    <h3 style="margin-top:3rem">When to see a doctor</h3>
    <div class="beacon"><ul>${(r.red_flags || []).map(f => `<li>${esc(f)}</li>`).join('')}</ul>${care}</div>
    <h3>Questions to ask your doctor</h3>
    <ol class="qs">${(r.doctor_questions || []).map(q => `<li>${esc(q)}</li>`).join('')}</ol>
    <button class="copy" id="copyQ">Copy questions</button>
    ${toolsHtml}`;
  $('copyQ').onclick = async ev => {
    await navigator.clipboard.writeText((r.doctor_questions || []).map((q, i) => `${i + 1}. ${q}`).join('\n'));
    ev.target.textContent = 'Copied';
  };
  wireReportExtras();
  $('report').hidden = false;
  $('report').scrollIntoView({behavior: 'smooth'});
}

/* Hook up the buttons that renderReport just created */
function wireReportExtras() {
  const on = (id, fn) => { const el = $(id); if (el) el.onclick = fn; };

  // Filter the sources list by type
  on('srcFilters', e => {
    const b = e.target.closest('button'); if (!b) return;
    [...$('srcFilters').children].forEach(x => x.classList.toggle('on', x === b));
    document.querySelectorAll('#srcList .src').forEach(a => {
      a.hidden = b.dataset.f !== 'all' && a.dataset.type !== b.dataset.f;
    });
  });

  // Care finder
  let kind = 'urgent care clinic';
  on('careKinds', e => {
    const b = e.target.closest('button'); if (!b) return;
    kind = b.dataset.k;
    [...$('careKinds').children].forEach(x => x.classList.toggle('on', x === b));
  });
  on('careBtn', () => findCare(kind));

  on('trendBtn', loadTrend);
  on('vidBtn', loadVideos);
  on('commBtn', loadCommunity);
  on('aiBtn', loadAI);
}

/* The phrase to search for: the clean term from the backend if we have it, otherwise the user's words */
const searchTerm = () => lastCheck?.term || lastCheck?.symptoms || '';

/* ---------- Care near me (Google Maps via backend) ---------- */
function findCare(kind) {
  const out = $('careOut');
  if (!navigator.geolocation) {
    out.innerHTML = '<p class="note">Your browser can\'t share location. Try searching your maps app for a nearby clinic.</p>';
    return;
  }
  out.innerHTML = '<p class="note">Asking for your location…</p>';
  navigator.geolocation.getCurrentPosition(async pos => {
    out.innerHTML = '<p class="note">Looking nearby…</p>';
    try {
      const {latitude, longitude} = pos.coords;
      const res = await fetch(`${API}/api/care-nearby?lat=${latitude}&lng=${longitude}&kind=${encodeURIComponent(kind)}`);
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const {places} = await res.json();
      out.innerHTML = places.length ? places.map(p => {
        const dir = (p.lat != null && p.lng != null)
          ? `https://www.google.com/maps/search/?api=1&query=${p.lat},${p.lng}` + (p.place_id ? `&query_place_id=${encodeURIComponent(p.place_id)}` : '')
          : `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent((p.title || '') + ' ' + (p.address || ''))}`;
        const tel = p.phone ? String(p.phone).replace(/[^\d+]/g, '') : '';
        return `<div class="place"><h4>${esc(p.title)}</h4>
          <p>${esc(p.type || '')}${p.rating ? ` · ★ ${esc(p.rating)} (${esc(p.reviews || 0)})` : ''}</p>
          <p>${esc(p.address || '')}</p>
          ${p.open_state ? `<p>${esc(p.open_state)}</p>` : ''}
          <div class="acts"><a href="${esc(dir)}" target="_blank" rel="noopener">Directions</a>
          ${tel ? `<a href="tel:${esc(tel)}">Call ${esc(p.phone)}</a>` : ''}</div></div>`;
      }).join('') + '<p class="note">Listings come from Google Maps. Hours and ratings can be out of date, so call ahead if you can. In an emergency, call your local emergency number.</p>'
        : '<p class="note">Nothing found nearby for that type.</p>';
    } catch {
      out.innerHTML = '<p class="note">Couldn\'t load places right now.</p>';
    }
  }, err => {
    out.innerHTML = err && err.code === 1
      ? '<p class="note">Location permission was denied. You can still search your maps app for a nearby clinic.</p>'
      : '<p class="note">Couldn\'t get your location. You can still search your maps app for a nearby clinic.</p>';
  });
}

/* ---------- Search interest over time (Google Trends via backend) ---------- */
async function loadTrend() {
  const out = $('trendOut');
  out.innerHTML = '<p class="note">Loading…</p>';
  try {
    const res = await fetch(`${API}/api/interest?q=${encodeURIComponent(searchTerm())}`);
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const {points} = await res.json();
    if (points.length < 2) { out.innerHTML = '<p class="note">Not enough search data for this phrase.</p>'; return; }
    const w = 600, h = 120, max = Math.max(...points.map(p => p.value), 1), step = w / (points.length - 1);
    const d = points.map((p, i) => `${(i * step).toFixed(1)},${(h - (p.value / max) * h + 4).toFixed(1)}`).join(' ');
    out.innerHTML = `<svg class="trend-chart" viewBox="0 0 ${w} ${h + 8}" role="img" aria-label="Search interest over the past year">
      <polyline points="${d}" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"/></svg>
      <p class="note">${esc(points[0].date)} to ${esc(points[points.length - 1].date)}. This shows how often people <em>search</em> for this phrase, not how often the condition occurs. It can rise with seasons or news and says nothing about your own situation.</p>`;
  } catch {
    out.innerHTML = '<p class="note">Couldn\'t load search trends right now.</p>';
  }
}

/* ---------- Explainer videos (YouTube via backend) ---------- */
async function loadVideos() {
  const out = $('vidOut');
  out.innerHTML = '<p class="note">Finding explainers…</p>';
  try {
    const q = encodeURIComponent(`${searchTerm() || 'common symptoms'} causes explained NHS Mayo Clinic`);
    const res = await fetch(`${API}/api/videos?q=${q}`);
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const {videos} = await res.json();
    out.innerHTML = videos.length
      ? '<p class="note">These videos are not reviewed by AnchorMed. Treat them as extra reading, not advice.</p>' +
        videos.map(v => `<a class="vid" href="${safeUrl(v.url)}" target="_blank" rel="noopener">
          ${v.thumbnail ? `<img src="${safeUrl(v.thumbnail)}" alt="" loading="lazy">` : ''}
          <span><strong>${esc(v.title)}</strong><small>${esc(v.channel)}</small></span></a>`).join('')
      : '<p class="note">No videos found.</p>';
  } catch {
    out.innerHTML = '<p class="note">Couldn\'t load videos right now.</p>';
  }
}

/* ---------- Community discussions (Reddit/Quora links via backend) ---------- */
async function loadCommunity() {
  const out = $('commOut');
  out.innerHTML = '<p class="note">Looking…</p>';
  try {
    const res = await fetch(`${API}/api/community?q=${encodeURIComponent(searchTerm())}`);
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const {threads} = await res.json();
    out.innerHTML = threads.length
      ? '<p class="note"><strong>Personal stories, not medical evidence.</strong> People online describe their own experiences, which may not match yours and are sometimes wrong. These links are not reviewed by AnchorMed.</p>' +
        threads.map(t => `<div class="place"><h4><a href="${safeUrl(t.url)}" target="_blank" rel="noopener">${esc(t.title)}</a></h4>
          <p>${esc(t.site)}${t.snippet ? ' · ' + esc(t.snippet) : ''}</p></div>`).join('')
      : '<p class="note">No discussions found for this phrase.</p>';
  } catch {
    out.innerHTML = '<p class="note">Couldn\'t load discussions right now.</p>';
  }
}

/* ---------- Google AI Mode (optional, off by default) ---------- */
async function loadAI() {
  const out = $('aiOut');
  out.innerHTML = '<p class="note">Asking Google…</p>';
  try {
    const res = await fetch(`${API}/api/ai-mode?q=${encodeURIComponent((searchTerm() || 'common symptoms') + ' causes')}`);
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const {text, references} = await res.json();
    if (!text.length) { out.innerHTML = '<p class="note">Google had no AI answer for this phrase.</p>'; return; }
    out.innerHTML = `<div class="aibox">
      <p class="note"><strong>Not reviewed by AnchorMed.</strong> This is Google's own AI answer, shown so you can compare it with the sources above. It can be wrong.</p>
      ${text.map(t => `<p>${esc(t)}</p>`).join('')}
      ${references.length ? '<p class="note">Google cites:</p>' + references.map(r => `<p><a href="${safeUrl(r.url)}" target="_blank" rel="noopener">${esc(r.title || r.url)}</a></p>`).join('') : ''}</div>`;
  } catch {
    out.innerHTML = '<p class="note">Couldn\'t load that right now. Google AI answers aren\'t available everywhere.</p>';
  }
}

/* ---------- Logbook from /api/history/{user_id} ---------- */
/* Tiny severity trend line for one case group */
function spark(logs, group) {
  const pts = logs.filter(l => l.case_group === group).sort((a, b) => a.id - b.id).map(l => l.severity);
  if (pts.length < 2) return '<small class="trend">Trend appears after your second check-in</small>';
  const w = 160, h = 36, step = w / (pts.length - 1);
  const d = pts.map((v, i) => `${(i * step).toFixed(1)},${(h - (v / 10) * h + 2).toFixed(1)}`).join(' ');
  const first = pts[0], last = pts[pts.length - 1];
  const word = last < first ? 'easing' : last > first ? 'rising' : 'steady';
  return `<svg class="spark" viewBox="0 0 ${w} ${h + 4}" role="img" aria-label="Severity trend, ${word}">
    <polyline points="${d}" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
    <small class="trend">Severity ${first} → ${last} (${word})</small>`;
}

async function loadHistory() {
  try {
    const h = await (await fetch(`${API}/api/history/${USER}`)).json();
    $('assess').innerHTML = h.living_assessments.map(a => `<article class="card"><h4>${esc(a.case_group.replace(/_/g, ' '))}</h4>
      ${spark(h.timeline_logs, a.case_group)}
      <p>${esc(a.latest_summary)}</p><em>${esc(a.what_changed_note || '')}</em></article>`).join('')
      || '<p class="sub">No assessments yet. Your first check-in will appear here.</p>';
    $('timeline').innerHTML = h.timeline_logs.map(l => `<li class="${esc(l.status)}"><time>${esc(l.timestamp)}</time>
      <p>${esc(l.symptoms)}</p><div class="meta">Severity ${l.severity}/10 · ${l.duration_days} day(s) · ${esc(l.status)}
      ${l.status !== 'Resolved' ? `<button data-id="${l.id}">Mark as better</button>` : ''}</div></li>`).join('');
  } catch { $('assess').innerHTML = '<p class="sub">Connect the backend to see your saved history.</p>'; }
}
$('timeline').addEventListener('click', async e => {
  const id = e.target.dataset.id; if (!id) return;
  await fetch(`${API}/api/history/${id}?status=Resolved`, {method: 'PATCH'});
  loadHistory();
});
loadHistory();

/* Sample data used only when the backend is offline */
const SAMPLE = {
  reassurance_headline: 'Eyelid twitching is very common and almost always harmless.',
  pattern_insight: 'This is your first note about this symptom, so there is no earlier pattern to compare yet.',
  previous_log_new_status: 'Unchanged',
  what_changed_note: 'Nothing has changed yet. Check back if it lasts more than a few weeks.',
  common_causes: [
    {cause: 'Tiredness or poor sleep', likelihood: 'Very Common', plain_english_explanation: 'Small muscles around the eye can fire on their own when you are run down.'},
    {cause: 'Caffeine or screen strain', likelihood: 'Common', plain_english_explanation: 'Stimulants and long hours at a screen can make eyelid muscles twitch.'},
    {cause: 'Nerve or muscle conditions', likelihood: 'Less Common', plain_english_explanation: 'Rarely linked to other symptoms, which is why persistent cases are worth a check.'}
  ],
  verified_sources: [{title: 'Eyelid twitch overview', source_type: 'Hospital Guideline', key_takeaway: 'Most twitches fade on their own within days to weeks.', url: 'https://www.nhs.uk'}],
  red_flags: ['Twitching lasts longer than a few weeks', 'Eyelid droops or the eye stays closed', 'Other parts of the face also twitch'],
  doctor_questions: ['Could my sleep or caffeine be the cause?', 'How long is too long for a twitch to continue?', 'Would an eye exam help?']
};