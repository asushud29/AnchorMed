const API = 'http://127.0.0.1:8000';   // change if your FastAPI runs elsewhere
const USER = 'demo_user';
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const safeUrl = u => /^https?:\/\//i.test(u) ? esc(u) : '#';

/* Severity slider changes the sea: higher severity = rougher swell */
const hints = ['Barely there','Barely there','Mild swell','Mild swell','Moderate chop','Moderate chop','Choppy','Rough','Rough seas','Heavy seas'];
$('severity').addEventListener('input', e => {
  const v = +e.target.value, r = document.documentElement.style;
  $('sevOut').textContent = v;
  $('sevHint').textContent = hints[v - 1];
  r.setProperty('--swell', (0.35 + v * 0.16).toFixed(2));
  r.setProperty('--speed', (16 - v * 1.3).toFixed(1) + 's');
});

/* Breathing guide + progress stages while research runs */
let timers = [];
function startWaiting() {
  $('research').hidden = false;
  $('research').scrollIntoView({behavior: 'smooth'});
  const items = [...$('stages').children];
  items.forEach(li => li.className = '');
  let i = 0; items[0].className = 'on';
  timers.push(setInterval(() => {
    if (i < items.length - 1) { items[i].className = 'done'; items[++i].className = 'on'; }
  }, 5000));
  let inhale = true; $('breathTxt').textContent = 'Breathe in';
  timers.push(setInterval(() => { inhale = !inhale; $('breathTxt').textContent = inhale ? 'Breathe in' : 'Breathe out'; }, 5000));
}
const stopWaiting = () => { timers.forEach(clearInterval); timers = []; $('research').hidden = true; };

/* Submit: read the SSE stream from /api/investigate/stream */
$('checkin').addEventListener('submit', async e => {
  e.preventDefault();
  const body = {user_id: USER, symptoms: $('symptoms').value.trim(), severity: +$('severity').value, duration_days: +$('days').value || 1};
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
        if (msg.step === 'complete') result = msg.report;
      }
    }
    if (!result) throw new Error('No report received');
    $('banner').hidden = true;
  } catch (err) {
    console.warn('Falling back to sample report:', err);
    $('banner').hidden = false;
    await new Promise(r => setTimeout(r, 2500));
    result = SAMPLE;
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
  const srcs = (r.verified_sources || []).map(s => `<a class="src" href="${safeUrl(s.url)}" target="_blank" rel="noopener">
      <span>${esc(s.source_type)}</span><strong>${esc(s.title)}</strong><p>${esc(s.key_takeaway)}</p></a>`).join('');
  const st = esc(r.previous_log_new_status || 'Unchanged');
  $('report').innerHTML = `
    <h2 class="headline">${esc(r.reassurance_headline)}</h2>
    <div class="insight"><span class="badge ${st}">${st}</span><p>${esc(r.pattern_insight)}</p></div>
    <div class="changed"><strong>What changed:</strong> ${esc(r.what_changed_note)}</div>
    <h3>Most likely explanations, everyday ones first</h3>${causes}
    <h3>Where this comes from</h3><div class="srcs">${srcs}</div>
    <h3 style="margin-top:3rem">When to see a doctor</h3>
    <div class="beacon"><ul>${(r.red_flags || []).map(f => `<li>${esc(f)}</li>`).join('')}</ul></div>
    <h3>Questions to ask your doctor</h3>
    <ol class="qs">${(r.doctor_questions || []).map(q => `<li>${esc(q)}</li>`).join('')}</ol>
    <button class="copy" id="copyQ">Copy questions</button>`;
  $('copyQ').onclick = async ev => {
    await navigator.clipboard.writeText((r.doctor_questions || []).map((q, i) => `${i + 1}. ${q}`).join('\n'));
    ev.target.textContent = 'Copied';
  };
  $('report').hidden = false;
  $('report').scrollIntoView({behavior: 'smooth'});
}

/* Logbook from /api/history/{user_id} */
async function loadHistory() {
  try {
    const h = await (await fetch(`${API}/api/history/${USER}`)).json();
    $('assess').innerHTML = h.living_assessments.map(a => `<article class="card"><h4>${esc(a.case_group.replace(/_/g, ' '))}</h4>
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