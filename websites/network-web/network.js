const el = id => document.getElementById(id);
const dataKey = 'ramweave-pilot-v1.';
const local = {
  read(key) { try { return JSON.parse(localStorage.getItem(dataKey + key)); } catch { return null; } },
  save(key, value) { try { value ? localStorage.setItem(dataKey + key, JSON.stringify(value)) : localStorage.removeItem(dataKey + key); return true; } catch { return false; } }
};
if (['127.0.0.1','localhost'].includes(location.hostname)) {
  document.querySelector('.command').textContent = 'python3 ramweave-worker.py --origin ' + location.origin + ' work --offer ramweave-offer.json';
}
let enrolment = local.read('offer');
let receipt = local.read('receipt');
let pending = local.read('pending-job');
let editing = false;
let ticket = 0;
const formatDate = value => new Date(value).toLocaleString([], {dateStyle:'medium',timeStyle:'short'});

function say(id, text, error = false) {
  const node = el(id);
  node.dataset.error = String(error);
  node.textContent = text;
}
async function api(path, {method='GET', body, token} = {}) {
  const headers = new Headers();
  if (body) headers.set('Content-Type', 'application/json');
  if (token) headers.set('Authorization', 'Bearer ' + token);
  const response = await fetch('/api/v1/' + path, {method, headers, body:body && JSON.stringify(body),
    cache:'no-store', credentials:'omit', redirect:'error'});
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(result.error || 'The coordinator is unavailable. Please try again.');
  return result;
}
function newToken() {
  return Array.from(crypto.getRandomValues(new Uint8Array(32)), n=>n.toString(16).padStart(2,'0')).join('');
}
function download(name, value) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], {type:'application/json'}));
  const a = document.createElement('a');
  a.href = url; a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(url), 30000);
}
function busy(button, action, messageId) {
  if(button.disabled) return;
  button.disabled = true;
  Promise.resolve().then(action).catch(e => say(messageId, e.message, true)).finally(() => { button.disabled = false; });
}
function showOffer() {
  const offer = enrolment?.offer;
  const active = offer?.status === 'enrolled' && Date.parse(offer.expiresAt) > Date.now();
  el('offer-form').hidden = Boolean(active && !editing);
  el('offer-state').hidden = !offer || editing;
  el('connect').hidden = !active;
  el('edit').hidden = el('withdraw').hidden = !active;
  el('enrol').textContent = editing ? 'Save new limits' : 'Enrol this offer';
  if (offer) {
    const state = offer.status === 'enrolled' && !active ? 'expired' : offer.status;
    el('offer-title').textContent = active ? 'Your offer is enrolled' : 'Offer ' + state;
    el('offer-summary').textContent = offer.ramMiB + ' MiB · ' + (active ? 'Ends ' : 'End time ') +
      formatDate(offer.expiresAt) + '. ' + (offer.lastSeenAt ? 'Worker last seen ' + formatDate(offer.lastSeenAt) + '.' : 'No worker has checked in yet.');
  }
}
function keepOffer() {
  if (!local.save('offer', enrolment)) say('offer-msg','Browser storage is unavailable. Keep this page open to manage the offer.');
}
el('offer-form').onsubmit = event => {
  event.preventDefault();
  busy(el('enrol'), async () => {
    const body = {ramMiB:Number(new FormData(event.target).get('ram')), minutes:Number(el('minutes').value), consent:el('consent').checked};
    if (editing) {
      const update = await api('offers/' + enrolment.offer.id, {method:'PATCH', body, token:enrolment.manageToken});
      enrolment.offer = update.offer;
    } else {
      const fingerprint = JSON.stringify(body);
      let intent = local.read('pending-offer');
      if (intent?.fingerprint !== fingerprint) {
        intent = {fingerprint,token:newToken()};
        local.save('pending-offer',intent);
      }
      enrolment = await api('offers', {method:'POST',body,token:intent.token});
      keepOffer();
      local.save('pending-offer',null);
    }
    say('offer-msg',editing ? 'Limits updated. Save a fresh pairing file and restart the worker.' : 'Connect the worker below to start contributing.');
    editing = false; el('consent').checked = false; keepOffer(); showOffer();
  }, 'offer-msg');
};
el('edit').onclick = () => {
  editing = true;
  const radio = document.querySelector('input[name=ram][value="' + Number(enrolment.offer.ramMiB) + '"]');
  if (radio) radio.checked = true;
  showOffer(); say('offer-msg','Saving starts a new offer window and releases any running assignment.');
  el('minutes').focus();
};
el('pair').onclick = () => download('ramweave-offer.json',{origin:location.origin, offerId:enrolment.offer.id, workerToken:enrolment.workerToken,
  ramMiB:enrolment.offer.ramMiB, expiresAt:enrolment.offer.expiresAt});
el('withdraw').onclick = () => busy(el('withdraw'),async () => {
  enrolment.offer = (await api('offers/' + enrolment.offer.id, {method:'DELETE',token:enrolment.manageToken})).offer;
  keepOffer(); showOffer(); say('offer-msg','Withdrawn. The coordinator has released this offer. You can close the local worker.');
},'offer-msg');
async function refreshOffer() {
  enrolment.offer = (await api('offers/' + enrolment.offer.id, {token:enrolment.manageToken})).offer;
  showOffer(); keepOffer();
}
el('refresh-offer').onclick = () => busy(el('refresh-offer'),refreshOffer,'offer-msg');

function tab(which) {
  const job = which === 'job';
  el('job-form').hidden = !job; el('receipts').hidden = job;
  el('new-tab').setAttribute('aria-pressed',String(job)); el('receipt-tab').setAttribute('aria-pressed',String(!job));
  say('job-msg','');
}
el('new-tab').onclick = () => tab('job');
el('receipt-tab').onclick = () => { tab('receipt'); if (receipt) reload().catch(e=>say('job-msg',e.message,true)); };
function node(tag,text,cls) { const n = document.createElement(tag); n.textContent = text; if (cls) n.className = cls; return n; }
function render(schedule) {
  const target = el('results'); target.replaceChildren();
  for (const run of schedule.runs) {
    const section = node('div','','receipt');
    section.append(node('strong',run.period + ' · ' + run.status),node('p',formatDate(run.dueAt) + ' · Attempts ' + run.attempts,'fine'));
    if (run.result) {
      section.append(node('p',run.result.rows.toLocaleString() + ' rows reconciled' + (run.result.verified ? ' · Verified against source controls.' : '.')));
      const totals = node('dl','');
      for (const [label,n] of Object.entries(run.result.totals)) {
        totals.append(node('dt',label.replaceAll('_',' ')),node('dd',Number(n).toLocaleString()));
      }
      const detail = node('details','');
      detail.append(node('summary','View the 18 national totals'),totals);
      section.append(detail);
      if (run.result.verified) {
        const exportReport = node('button','Save public report for Oar','textbtn');
        exportReport.type = 'button';
        exportReport.addEventListener('click', () => download('oar-report-' + run.period + '.json', {
          type:'ramweave.monthly-ae.v1', period:run.period, rows:run.result.rows,
          totals:run.result.totals, sourceUrl:run.result.sourceUrl
        }));
        const openReader = node('a','Open the report reader in Oar');
        openReader.href = el('oar-reader').href;
        section.append(exportReport, openReader);
      }
      const source = new URL(run.result.sourceUrl);
      if (source.origin === 'https://www.england.nhs.uk') {
        const link = node('a','Original monthly return'); link.href = source.href; section.append(link);
      }
      if (run.result.worker) section.append(node('p','Worker peak RSS ' + (run.result.worker.peakRssBytes/1048576).toFixed(1) + ' MiB.','fine'));
    }
    target.append(section);
  }
  target.append(node('p','Receipt available until ' + formatDate(schedule.retainUntil) + '.','fine'));
  el('receipt-current').hidden = false;
}
async function reload() {
  if (!receipt) return;
  const current = ++ticket;
  const {schedule} = await api('schedules/' + encodeURIComponent(receipt.id), {token:receipt.token});
  if (ticket === current) render(schedule);
}
function localDatetime(date) { return new Date(date.getTime() - date.getTimezoneOffset()*60000).toISOString().slice(0,19); }
el('start-mode').onchange = () => {
  const scheduled = el('start-mode').value === 'scheduled';
  el('start').hidden = !scheduled;
  el('start').required = scheduled;
  if (scheduled && !el('start').value) el('start').value = localDatetime(new Date(Date.now() + 120000));
};
el('job-form').onsubmit = event => {
  event.preventDefault();
  busy(el('submit-job'), async () => {
    const periods = Array.from(el('periods').querySelectorAll('input:checked'), input=>input.value);
    if (!periods.length) throw new Error('Choose at least one reporting month.');
    const automatic = el('start-mode').value === 'auto';
    const intervalSeconds = Number(el('interval').value);
    const intent = JSON.stringify([periods, intervalSeconds, automatic ? 'auto' : el('start').value]);
    // A lost response may already have created the schedule. Replay its original time and token.
    const startAt = pending?.intent === intent ? JSON.parse(pending.fingerprint).startAt :
      (automatic ? new Date() : new Date(el('start').value)).toISOString();
    const body = {periods, startAt, intervalSeconds, consent:el('job-consent').checked};
    const fingerprint = JSON.stringify(body);
    if (!pending || pending.fingerprint !== fingerprint) {
      const token = newToken();
      pending = {fingerprint, token, intent}; local.save('pending-job',pending);
    }
    const {schedule} = await api('schedules', {method:'POST',token:pending.token,body});
    receipt = {id:schedule.id,token:pending.token}; local.save('receipt',receipt);
    pending = null; local.save('pending-job',null); tab('receipt'); render(schedule);
    say('job-msg','Scheduled. Save your receipt key to check the results on another device.');
  },'job-msg');
};
el('save-receipt').onclick = () => download('ramweave-receipt.json',{origin:location.origin,scheduleId:receipt.id,token:receipt.token});
el('check-result').onclick = () => busy(el('check-result'),reload,'job-msg');
el('receipt-file').onchange = async event => {
  try {
    const file = event.target.files[0];
    if (!file) return;
    if (file.size > 2048) throw new Error('Choose a RamWeave receipt key file.');
    const candidate = JSON.parse(await file.text());
    if (candidate.origin && candidate.origin !== location.origin) throw new Error('This receipt belongs to a different coordinator.');
    candidate.id = candidate.scheduleId || candidate.id;
    if (!/^[a-f0-9]{32}$/.test(candidate.id) || !/^[a-f0-9]{64}$/.test(candidate.token)) throw new Error('This file does not contain a valid receipt key.');
    const {schedule} = await api('schedules/' + encodeURIComponent(candidate.id),{token:candidate.token});
    ++ticket; receipt = {id:candidate.id,token:candidate.token}; local.save('receipt',receipt); render(schedule); say('job-msg','Receipt retrieved.');
  } catch (e) { say('job-msg',e.message,true); }
};
async function catalogue() {
  const {periods} = await api('catalog');
  const list = el('periods'); list.replaceChildren();
  for (const [i,item] of periods.entries()) {
    const label = node('label',''); const input = document.createElement('input');
    input.type = 'checkbox'; input.value = item.id; input.checked = i < 2;
    label.append(input,document.createTextNode(item.label)); list.append(label);
  }
}
showOffer();
if (enrolment?.offer?.status === 'enrolled') refreshOffer().catch(e=>say('offer-msg',e.message,true));
catalogue().catch(e=>{el('periods').textContent=e.message;el('submit-job').disabled=true;});
