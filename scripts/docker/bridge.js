// SPDX-License-Identifier: GPL-3.0-only
// The page's window.pywebview.api in a browser (scripts/docker/server.py): requests go to the server, files are
// chosen and dropped in the browser and sent there, and main.py's events are asked for every second.
(() => {
  const tab = Array.from(crypto.getRandomValues(new Uint32Array(3)), n => n.toString(36)).join('');
  const send = async (path, options) => {
    const r = await fetch(location.origin + path, options);  // without the name and password an address may have in it
    if (!r.ok) throw new Error(`The server answered ${r.status}`);
    return r.json();
  };
  let underWay = 0;
  const post = (path, body) => send(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const upload = file => send('/upload/' + encodeURIComponent(file.name), { method: 'PUT', body: file });
  const uploadAll = files => Promise.all([...files].map(upload));

  // The browser's file dialog: the files chosen, or none when it's closed.
  const chooseFiles = () => new Promise(resolve => {
    const input = document.createElement('input');
    input.type = 'file';
    input.multiple = true;
    input.accept = '.csv,.qfx,.ofx,.qbo,.zip';
    input.onchange = () => resolve(input.files);
    input.oncancel = () => resolve([]);
    input.click();
  });

  const CHOOSING = ['choose_and_import', 'learn_actual_file'];  // service.py's CHOOSING_REQUESTS
  const PAGES = { open_release_notes: 'https://github.com/DigitalN/I-Need-A-Budget/releases', open_license: '/license' };
  // The page names keys as this browser's system does.
  const platform = /Mac|iPhone|iPad/.test(navigator.platform) ? 'mac' : 'windows';

  async function call(name, args) {
    if (name === 'window_action' && PAGES[args[0]]) {
      window.open(PAGES[args[0]], '_blank', 'noopener');
      return { ok: true, result: true };
    }
    underWay++;
    try {
      const files = CHOOSING.includes(name) ? await uploadAll(await chooseFiles()) : [];
      const r = await post('/api', { name, args, files, tab });
      const app = r.ok && (name === 'bootstrap' ? r.result.app : name === 'app_info' ? r.result : null);
      if (app) app.platform = platform;
      return r;
    } catch (e) {
      console.error(name, e);
      return { ok: false, error: 'Couldn\'t reach the server. Check that it\'s running, then try again.' };
    } finally { underWay--; }
  }

  window.pywebview = { api: {
    call,
    log_error: message => { post('/log', { message }).catch(() => {}); },
    choose_folder: async start => (window.prompt('A folder on the server, as the container sees it:', start || '') || '').trim() || null,
    // Closing the tab stops nothing: beforeunload, below, asks when something isn't saved yet.
    quit: () => {},
    asking_before_quit: () => {},
  } };

  // As the app's quitRequested: a pop-up with changes, a box still being typed in, or a request under way.
  let typing = null;
  document.addEventListener('input', e => { typing = e.target; }, true);
  for (const done of ['change', 'focusout']) document.addEventListener(done, () => { typing = null; }, true);
  window.addEventListener('beforeunload', e => {
    const d = document.getElementById('dlg');
    if (underWay || (typing && typing.isConnected) || (d && d.open && d.quitCheck && d.quitCheck.changed())) e.preventDefault();
  });

  const tell = (name, payload) => {
    if (name === 'changed') return refreshWhenIdle();  // in another tab
    return window.appEvent && window.appEvent(name, payload);
  };
  let asking = false, known = false;
  setInterval(async () => {
    if (asking) return;
    asking = true;
    try {
      const events = await post('/events', { tab });
      // The server restarted, or this tab slept too long to be told what changed: start again from what's there now.
      if (!events && known) location.reload();
      known = true;
      for (const [name, payload] of events || []) tell(name, payload);
    }
    catch (_) { /* the server is restarting: asked again in a second */ }
    asking = false;
  }, 1000);

  // main.py's _on_drop
  const withFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
  document.addEventListener('dragover', e => { if (withFiles(e)) e.preventDefault(); });
  document.addEventListener('drop', async e => {
    if (!withFiles(e)) return;
    e.preventDefault();
    try {
      const r = await call('import_files', [await uploadAll(e.dataTransfer.files)]);
      tell('imported', r.ok ? { ...r.result, ...('step' in r ? { step: r.step } : {}) } : { error: r.error });
    } catch (_) { tell('imported', { error: 'Couldn\'t send the files to the server.' }); }
  });
})();
