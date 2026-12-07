const reportPilot = document.getElementById('report-pilot');
function openLinkedReport() {
  const target = document.getElementById(location.hash.slice(1));
  if (reportPilot && target && reportPilot.contains(target) && !reportPilot.open) {
    reportPilot.open = true;
    target.scrollIntoView({block: 'start'});
  }
}
openLinkedReport();
window.addEventListener('hashchange', openLinkedReport);

// Each worker owns its ciphertext buffer. The key stays with the page.
function holderProgram() {
  let sealed = null;
  self.onmessage = ({data}) => {
    if (data.operation === 'store' && !sealed && data.buffer instanceof ArrayBuffer) {
      sealed = new Uint8Array(data.buffer);
      const samples = new Uint8Array(256);
      for (let i = 0; i < samples.length; i++) {
        const offset = Math.floor(i * sealed.length / samples.length);
        samples[i] = sealed[offset] >> 5;
      }
      self.postMessage({size: sealed.length, samples}, [samples.buffer]);
    } else if (data.operation === 'release' && sealed) {
      const size = sealed.length;
      sealed.fill(0);
      sealed = null;
      self.postMessage({size});
    } else if (data.operation === 'read' && sealed) {
      const copy = sealed.slice().buffer;
      self.postMessage({buffer: copy}, [copy]);
    } else {
      self.postMessage({error: 'This holder has no copy available.'});
    }
  };
}

function askHolder(worker, operation, buffer) {
  return new Promise((resolve, reject) => {
    const transfer = buffer ? [buffer] : [];
    const deadline = setTimeout(() => finish(new Error('The memory holder did not reply.')), 10000);
    const failed = () => finish(new Error('The memory holder could not complete its operation.'));
    const received = ({data}) => finish(data.error ? new Error(data.error) : null, data);
    function finish(error, data) {
      clearTimeout(deadline);
      worker.removeEventListener('message', received);
      worker.removeEventListener('messageerror', failed);
      worker.removeEventListener('error', failed);
      if (error) reject(error);
      else resolve(data);
    }
    worker.addEventListener('message', received);
    worker.addEventListener('messageerror', failed);
    worker.addEventListener('error', failed);
    try { worker.postMessage({operation, buffer}, transfer); }
    catch (error) { finish(error); }
  });
}

async function sha256(buffer) {
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', buffer));
  return Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('');
}

function mountBench(bench) {
  const byId = name => document.getElementById('handoff-' + name);
  const action = byId('action');
  const reset = byId('reset');
  const save = byId('save');
  const trace = byId('trace');
  const labels = {idle: 'Run the handoff', held: 'Release holder A', released: 'Verify holder B', failedLoad: 'Retry sample'};
  const integer = new Intl.NumberFormat('en-GB');
  const bytes = n => integer.format(n) + ' bytes';
  const names = ['a', 'b'];
  const holders = {};
  let sample, originalDigest, key, workerURL, downloadURL;

  function setStage(stage, message) {
    bench.dataset.stage = stage;
    byId('status').textContent = message;
    if (labels[stage]) action.textContent = labels[stage];
    action.disabled = !labels[stage];
    action.hidden = ['verified', 'failed', 'unsupported'].includes(stage);
    save.hidden = stage !== 'verified';
    reset.hidden = !['held', 'released', 'verified', 'failed'].includes(stage);
  }

  function record(description, start) {
    const row = document.createElement('li');
    const text = document.createElement('span');
    text.textContent = description;
    row.append(text);
    if (start !== undefined) {
      const duration = performance.now() - start;
      const time = document.createElement('span');
      time.textContent = duration < 0.1 ? '<0.1 ms' : duration.toFixed(1) + ' ms';
      row.append(time);
    }
    trace.append(row);
  }

  function mapSamples(name, samples) {
    const chart = byId('map-' + name);
    chart.replaceChildren();
    if (!samples) return;
    // Each path groups the same brightness level at measured ciphertext offsets.
    const paths = Array.from({length: 8}, () => []);
    samples.forEach((level, i) => {
      const x = 13.45 + (i % 32) * 4.5;
      const y = 12.45 + Math.floor(i / 32) * 4.5;
      paths[level].push('M' + x + ' ' + y + 'h3.45v3.45h-3.45z');
    });
    paths.forEach((cells, level) => {
      if (!cells.length) return;
      const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('class', 'level-' + level);
      path.setAttribute('d', cells.join(''));
      chart.append(path);
    });
  }

  function dispose() {
    for (const name of names) {
      holders[name]?.worker.terminate();
      delete holders[name];
      byId('holder-' + name).textContent = 'Empty';
      mapSamples(name);
    }
    key = null;
    if (workerURL) URL.revokeObjectURL(workerURL);
    if (downloadURL) URL.revokeObjectURL(downloadURL);
    workerURL = null;
    downloadURL = null;
    save.removeAttribute('href');
    byId('recovered-sha').textContent = 'Pending';
  }

  function ready() {
    setStage('idle', 'Place an encrypted copy in each of two browser holders.');
  }

  async function loadSample() {
    setStage('loading', 'Loading the sample database…');
    try {
      const started = performance.now();
      const reply = await fetch('/downloads/studio.sqlite', {credentials: 'omit'});
      if (!reply.ok) throw new Error('Sample unavailable');
      const buffer = await reply.arrayBuffer();
      const header = new Uint8Array(buffer, 0, Math.min(16, buffer.byteLength));
      if (new TextDecoder().decode(header) !== 'SQLite format 3\0') throw new Error('Invalid database');
      originalDigest = await sha256(buffer);
      sample = new Blob([buffer], {type: 'application/vnd.sqlite3'});
      byId('size').textContent = bytes(sample.size);
      byId('original-sha').textContent = originalDigest;
      trace.replaceChildren();
      record('Loaded the SQLite sample and calculated its SHA-256.', started);
      ready();
    } catch {
      setStage('failedLoad', 'The sample database could not be loaded. Check the connection and retry.');
    }
  }

  async function run() {
    setStage('sealing', 'Encrypting two copies in this tab…');
    const source = new Uint8Array(await sample.arrayBuffer());
    try {
      const keyStart = performance.now();
      key = await crypto.subtle.generateKey({name: 'AES-GCM', length: 256}, false, ['encrypt', 'decrypt']);
      record('Created a non-exportable AES-256-GCM key.', keyStart);
      // Eleven random bytes plus the holder index guarantee distinct IVs under this key.
      const prefix = crypto.getRandomValues(new Uint8Array(11));
      const program = new Blob(['(', holderProgram.toString(), ')();'], {type: 'text/javascript'});
      workerURL = URL.createObjectURL(program);
      for (const [index, name] of names.entries()) {
        const iv = new Uint8Array(12);
        iv.set(prefix);
        iv[11] = index;
        const worker = new Worker(workerURL, {name: 'RamWeave holder ' + name.toUpperCase()});
        holders[name] = {worker, iv};
        const started = performance.now();
        const sealed = await crypto.subtle.encrypt({name: 'AES-GCM', iv}, key, source);
        const stored = await askHolder(worker, 'store', sealed);
        if (stored.size !== source.length + 16 || sealed.byteLength !== 0) throw new Error('Copy was not transferred');
        holders[name].size = stored.size;
        mapSamples(name, stored.samples);
        byId('holder-' + name).textContent = 'Holding';
        record('Holder ' + name.toUpperCase() + ' received ' + bytes(stored.size) + ' of ciphertext, including its authentication tag.', started);
      }
      URL.revokeObjectURL(workerURL);
      workerURL = null;
      setStage('held', 'Both copies are held. Release A to leave B on its own.');
    } finally {
      source.fill(0);
    }
  }

  async function releaseA() {
    setStage('releasing', 'Releasing holder A…');
    const started = performance.now();
    const result = await askHolder(holders.a.worker, 'release');
    if (result.size !== holders.a.size) throw new Error('Incomplete release');
    holders.a.worker.terminate();
    delete holders.a;
    mapSamples('a');
    byId('holder-a').textContent = 'Released';
    record('Holder A cleared ' + bytes(result.size) + ' and was terminated.', started);
    setStage('released', 'Holder A is gone. Recover the database from B.');
  }

  async function verifyB() {
    setStage('checking', 'Checking holder B against the original SHA-256…');
    const readStart = performance.now();
    const {buffer} = await askHolder(holders.b.worker, 'read');
    if (!(buffer instanceof ArrayBuffer) || buffer.byteLength !== holders.b.size) throw new Error('Incomplete surviving copy');
    record('Read ' + bytes(buffer.byteLength) + ' of ciphertext from B.', readStart);
    const decryptStart = performance.now();
    const plain = new Uint8Array(await crypto.subtle.decrypt({name: 'AES-GCM', iv: holders.b.iv}, key, buffer));
    new Uint8Array(buffer).fill(0);
    try {
      record('Authenticated and decrypted ' + bytes(plain.length) + '.', decryptStart);
      const hashStart = performance.now();
      const actualDigest = await sha256(plain);
      if (plain.length !== sample.size || actualDigest !== originalDigest) throw new Error('Recovered digest mismatch');
      byId('recovered-sha').textContent = actualDigest;
      record('Matched the recovered SHA-256 to the original.', hashStart);
      downloadURL = URL.createObjectURL(new Blob([plain], {type: sample.type}));
      save.href = downloadURL;
      byId('holder-b').textContent = 'Verified';
      const moveFocus = document.activeElement === action;
      setStage('verified', bytes(plain.length) + ' recovered from B. SHA-256 matches.');
      if (moveFocus) save.focus({preventScroll: true});
    } finally {
      plain.fill(0);
    }
  }

  const transitions = {idle: run, held: releaseA, released: verifyB, failedLoad: loadSample};
  action.addEventListener('click', async () => {
    const operation = transitions[bench.dataset.stage];
    if (!operation) return;
    try { await operation(); }
    catch {
      record('The operation failed its checks. No recovered file was issued.');
      dispose();
      setStage('failed', 'The handoff could not be verified. Reset to try again.');
      reset.focus({preventScroll: true});
    }
  });
  reset.addEventListener('click', () => {
    dispose();
    trace.replaceChildren();
    record('Reusing the loaded sample and its original SHA-256.');
    ready();
    action.focus({preventScroll: true});
  });
  if (!globalThis.crypto?.subtle || !globalThis.Worker) {
    setStage('unsupported', 'This browser needs Web Crypto and web workers to run the handoff. You can use the Mac kit instead.');
    return;
  }
  loadSample();
}

const bench = document.getElementById('handoff');
if (bench) mountBench(bench);
