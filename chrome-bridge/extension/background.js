// Agy Chrome Bridge (v2) - drives Chrome/Edge tabs via chrome.debugger without taking mouse/keyboard.
// Supports per-tab Console/Network ring buffers, JS dialog tracking, fileChooser interception, OOPIF auto-attach,
// downloads listing, and chrome.storage.session persistence across 30s MV3 service-worker idles.
const HOST = 'agy.chrome.bridge';
const IDLE_DETACH_MS = 120000;
const MAX_CONSOLE = 300;
const MAX_NETWORK = 500;
const STATIC_TYPES = new Set(['Image', 'Font', 'Stylesheet', 'Media', 'Other']);

let port = null;
let agentWindowId = null;     // isolated Chrome window for background agent tabs
const attached = new Map();   // tabId -> idle timeout handle
const tabState = new Map();   // tabId -> { console:[], network:[], reqs:Map, pendingDialog:null, fcWaiter:null, sessions:Set, domainsReady:boolean }
const downloadsLog = [];      // recent download events

try {
  chrome.storage?.session?.get(['agentWindowId'], (res) => {
    if (res && res.agentWindowId != null) agentWindowId = res.agentWindowId;
  });
} catch (e) { /* ignore */ }

function stateOf(tabId) {
  let st = tabState.get(tabId);
  if (!st) {
    st = {
      console: [],
      network: [],
      reqs: new Map(),
      pendingDialog: null,
      fcWaiter: null,
      lastChooser: null,
      sessions: new Set(),
      domainsReady: false,
    };
    tabState.set(tabId, st);
  }
  return st;
}

function pushRing(arr, item, max) {
  arr.push(item);
  if (arr.length > max) arr.splice(0, arr.length - max);
}

function saveAttachedSession() {
  try {
    chrome.storage?.session?.set({ attachedTabs: [...attached.keys()] });
  } catch (e) { /* ignore */ }
}

let _syncDone = false;
let _syncPromise = null;

async function syncAttachedFromTargets(force = false) {
  if (_syncDone && !force) return;
  if (_syncPromise && !force) return _syncPromise;
  _syncPromise = (async () => {
    try {
      const [targets, sess] = await withTimeout(
        Promise.all([
          chrome.debugger?.getTargets ? chrome.debugger.getTargets().catch(() => []) : Promise.resolve([]),
          chrome.storage?.session?.get ? chrome.storage.session.get(['attachedTabs']).catch(() => ({})) : Promise.resolve({}),
        ]),
        2000,
        'syncAttachedFromTargets timeout'
      );
      const sessionAttachedSet = new Set(Array.isArray(sess?.attachedTabs) ? sess.attachedTabs : []);
      const myId = chrome.runtime?.id;
      for (const t of (targets || [])) {
        if (!t || !t.attached || t.tabId == null) continue;
        const owned = (myId && t.extensionId === myId) || (!t.extensionId && sessionAttachedSet.has(t.tabId));
        if (!owned) continue;
        stateOf(t.tabId);
        if (!attached.has(t.tabId)) {
          attached.set(t.tabId, null);
        }
        touch(t.tabId);
      }
      _syncDone = true;
    } catch (e) {
      /* ignore */
    } finally {
      _syncPromise = null;
    }
  })();
  return _syncPromise;
}

function connect() {
  if (port) return;
  try {
    port = chrome.runtime.connectNative(HOST);
  } catch (e) {
    port = null;
    return;
  }
  port.onMessage.addListener(onMessage);
  port.onDisconnect.addListener(() => { port = null; setTimeout(connect, 5000); });
}

function withTimeout(promise, ms, label) {
  return Promise.race([
    promise,
    new Promise((_, rej) => setTimeout(() => rej(new Error(label || `timeout after ${ms}ms`)), ms)),
  ]);
}

function sendCdp(tabId, method, params, sessionId) {
  const target = sessionId ? { tabId, sessionId } : { tabId };
  return chrome.debugger.sendCommand(target, method, params || {});
}

async function enableDomains(tabId, sessionId) {
  await withTimeout(sendCdp(tabId, 'Page.enable', {}, sessionId), 1500, 'Page.enable timeout (modal dialog may be open)');
  await Promise.allSettled([
    withTimeout(sendCdp(tabId, 'Runtime.enable', {}, sessionId), 1500),
    withTimeout(sendCdp(tabId, 'Log.enable', {}, sessionId), 1500),
    withTimeout(sendCdp(tabId, 'Network.enable', { maxTotalBufferSize: 16 * 1024 * 1024, maxResourceBufferSize: 4 * 1024 * 1024 }, sessionId), 1500),
    withTimeout(sendCdp(tabId, 'Target.setAutoAttach', {
      autoAttach: true, waitForDebuggerOnStart: false, flatten: true,
      filter: [{ type: 'iframe', exclude: false }],
    }, sessionId), 1500),
  ]);
}

function touch(tabId) {
  clearTimeout(attached.get(tabId));
  attached.set(tabId, setTimeout(() => detach(tabId), IDLE_DETACH_MS));
  saveAttachedSession();
}

async function attach(tabId) {
  await syncAttachedFromTargets();
  if (!attached.has(tabId)) {
    try {
      await withTimeout(
        chrome.debugger.attach({ tabId }, '1.3'),
        4000,
        `chrome.debugger.attach timed out on tab ${tabId} (tab renderer may be frozen)`
      );
      attached.set(tabId, null);
      saveAttachedSession();
    } catch (e) {
      const msg = String((e && e.message) || e || '');
      if (msg.includes('Another debugger is already attached')) {
        const [targets, sess] = await Promise.all([
          chrome.debugger?.getTargets ? chrome.debugger.getTargets().catch(() => []) : Promise.resolve([]),
          chrome.storage?.session?.get ? chrome.storage.session.get(['attachedTabs']).catch(() => ({})) : Promise.resolve({}),
        ]);
        const sessionAttachedSet = new Set(Array.isArray(sess?.attachedTabs) ? sess.attachedTabs : []);
        const myId = chrome.runtime?.id;
        const owned = (targets || []).some((t) =>
          t && t.tabId === tabId && t.attached &&
          ((myId && t.extensionId === myId) || (!t.extensionId && sessionAttachedSet.has(tabId)))
        );
        if (!owned) {
          throw new Error(`Another debugger (e.g. F12 DevTools) is attached to tab ${tabId}: ${msg}`);
        }
        attached.set(tabId, null);
        saveAttachedSession();
      } else {
        throw e;
      }
    }
  }
  const st = stateOf(tabId);
  if (!st.domainsReady) {
    st.domainsReady = true;
    try {
      await enableDomains(tabId, undefined);
    } catch (e) {
      // Keep attached even if a JS alert blocked Page.enable; caller can invoke dialog/attach recovery.
    }
  }
  touch(tabId);
}

async function detach(tabId) {
  clearTimeout(attached.get(tabId));
  const had = attached.has(tabId);
  attached.delete(tabId);
  const st = tabState.get(tabId);
  if (st) {
    st.domainsReady = false;
    st.sessions.clear();
  }
  saveAttachedSession();
  if (!had) return;
  try { await chrome.debugger.detach({ tabId }); } catch (e) { /* tab gone or already detached */ }
}

// Synchronous top-level listeners (MV3 SW lifecycle safe)
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
chrome.alarms.create('agy-keep', { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener(connect);

chrome.debugger.onDetach.addListener((src) => {
  clearTimeout(attached.get(src.tabId));
  attached.delete(src.tabId);
  const st = tabState.get(src.tabId);
  if (st) {
    st.domainsReady = false;
    st.sessions.clear();
    if (st.fcWaiter) {
      st.fcWaiter.reject(new Error('Debugger detached while waiting for file chooser'));
      st.fcWaiter = null;
    }
  }
  saveAttachedSession();
});

chrome.tabs.onRemoved.addListener((tabId) => {
  clearTimeout(attached.get(tabId));
  attached.delete(tabId);
  tabState.delete(tabId);
  saveAttachedSession();
});

if (chrome.windows?.onRemoved) {
  chrome.windows.onRemoved.addListener((winId) => {
    if (winId === agentWindowId) {
      agentWindowId = null;
      try { chrome.storage?.session?.remove?.('agentWindowId'); } catch (e) { /* ignore */ }
    }
  });
}

if (chrome.downloads) {
  chrome.downloads.onCreated.addListener((item) => {
    pushRing(downloadsLog, {
      id: item.id, filename: item.filename || '', url: (item.url || '').slice(0, 300),
      state: item.state || 'in_progress', totalBytes: item.totalBytes || 0, ts: Date.now(),
    }, 50);
  });
  chrome.downloads.onChanged.addListener((delta) => {
    const row = downloadsLog.find((d) => d.id === delta.id);
    if (!row) return;
    if (delta.filename?.current) row.filename = delta.filename.current;
    if (delta.state?.current) row.state = delta.state.current;
    if (delta.error?.current) row.error = delta.error.current;
  });
}

chrome.debugger.onEvent.addListener((source, method, params) => {
  const tabId = source.tabId;
  if (!tabId) return;
  const st = stateOf(tabId);
  const p = params || {};

  if (method === 'Target.attachedToTarget' && p.sessionId) {
    st.sessions.add(p.sessionId);
    enableDomains(tabId, p.sessionId).catch(() => {});
    return;
  }
  if (method === 'Target.detachedFromTarget' && p.sessionId) {
    st.sessions.delete(p.sessionId);
    return;
  }

  if (method === 'Runtime.consoleAPICalled') {
    const args = (p.args || []).map((a) => (a.value !== undefined ? String(a.value) : (a.description || a.type || ''))).join(' ');
    const frame = (p.stackTrace && p.stackTrace.callFrames && p.stackTrace.callFrames[0]) || {};
    const where = frame.url ? ` (${frame.url.split('/').pop().slice(0, 50)}:${(frame.lineNumber || 0) + 1})` : '';
    pushRing(st.console, `[${p.type || 'log'}] ${args.slice(0, 500)}${where}`, MAX_CONSOLE);
  } else if (method === 'Runtime.exceptionThrown') {
    const d = p.exceptionDetails || {};
    const msg = (d.exception && d.exception.description) || d.text || 'Exception';
    pushRing(st.console, `[pageerror] ${String(msg).slice(0, 500)}`, MAX_CONSOLE);
  } else if (method === 'Log.entryAdded' && p.entry) {
    const e = p.entry;
    if (e.level === 'error' || e.level === 'warning') {
      pushRing(st.console, `[${e.level}:${e.source || 'log'}] ${String(e.text || '').slice(0, 500)}`, MAX_CONSOLE);
    }
  } else if (method === 'Network.requestWillBeSent') {
    if (p.requestId && p.request) {
      if (st.reqs.size > 1000) {
        const firstKey = st.reqs.keys().next().value;
        st.reqs.delete(firstKey);
      }
      st.reqs.set(p.requestId, {
        method: p.request.method || 'GET',
        url: String(p.request.url || '').slice(0, 300),
        type: p.type || 'Other',
      });
    }
  } else if (method === 'Network.responseReceived') {
    const req = st.reqs.get(p.requestId) || {};
    const r = p.response || {};
    const rtype = p.type || req.type || 'Other';
    pushRing(st.network, {
      type: rtype,
      line: `${r.status || 0} ${req.method || 'GET'} ${rtype.toLowerCase()} ${String(r.url || req.url || '').slice(0, 300)}`,
    }, MAX_NETWORK);
  } else if (method === 'Network.loadingFailed') {
    const req = st.reqs.get(p.requestId) || {};
    const rtype = p.type || req.type || 'Other';
    pushRing(st.network, {
      type: rtype,
      line: `FAILED(${String(p.errorText || 'error').slice(0, 80)}) ${req.method || 'GET'} ${rtype.toLowerCase()} ${req.url || ''}`,
    }, MAX_NETWORK);
    st.reqs.delete(p.requestId);
  } else if (method === 'Network.loadingFinished') {
    st.reqs.delete(p.requestId);
  } else if (method === 'Page.javascriptDialogOpening') {
    st.pendingDialog = {
      type: p.type || 'alert',
      message: p.message || '',
      defaultPrompt: p.defaultPrompt || '',
      url: p.url || '',
      ts: Date.now(),
    };
  } else if (method === 'Page.javascriptDialogClosed') {
    st.pendingDialog = null;
  } else if (method === 'Page.fileChooserOpened') {
    st.lastChooser = { backendNodeId: p.backendNodeId, frameId: p.frameId, mode: p.mode || 'selectSingle' };
    if (st.fcWaiter) {
      const w = st.fcWaiter;
      st.fcWaiter = null;
      w.resolve(st.lastChooser);
    }
  }
});

connect();
syncAttachedFromTargets();

async function onMessage(msg) {
  let reply;
  try {
    reply = { id: msg.id, result: await handle(msg) };
  } catch (e) {
    reply = { id: msg.id, error: String((e && e.message) || e) };
  }
  if (port) port.postMessage(reply);
}

async function handle(m) {
  switch (m.op) {
    case 'ping':
      await syncAttachedFromTargets();
      return {
        version: chrome.runtime.getManifest().version,
        attachedTabs: [...attached.keys()],
      };
    case 'tabs': {
      await syncAttachedFromTargets();
      if (agentWindowId == null && chrome.storage?.session?.get) {
        const s = await chrome.storage.session.get(['agentWindowId']).catch(() => ({}));
        if (s && s.agentWindowId != null) agentWindowId = s.agentWindowId;
      }
      const wins = chrome.windows?.getAll ? await chrome.windows.getAll({ populate: false }).catch(() => []) : [];
      const winById = new Map(wins.map((w) => [w.id, w]));
      const [focused] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      return (await chrome.tabs.query({})).map((t) => {
        const st = tabState.get(t.id);
        const w = winById.get(t.windowId);
        return {
          tabId: t.id, windowId: t.windowId,
          windowType: w ? w.type : 'normal',
          windowState: w ? w.state : 'normal',
          windowFocused: !!(w && w.focused),
          active: t.active,
          focused: !!focused && focused.id === t.id,
          audible: !!t.audible,
          muted: !!(t.mutedInfo && t.mutedInfo.muted),
          pinned: !!t.pinned,
          incognito: !!t.incognito,
          isAgentWindow: agentWindowId != null && t.windowId === agentWindowId,
          title: t.title || '', url: t.url || t.pendingUrl || '',
          attached: attached.has(t.id),
          dialog: st ? st.pendingDialog : null,
        };
      });
    }
    case 'create': {
      if (m.windowId) {
        const t = await chrome.tabs.create({ url: m.url || 'about:blank', active: !!m.active, windowId: m.windowId });
        return { tabId: t.id, windowId: t.windowId };
      }
      if (m.isolate || m.newWindow) {
        if (agentWindowId == null && chrome.storage?.session?.get) {
          const s = await chrome.storage.session.get(['agentWindowId']).catch(() => ({}));
          if (s && s.agentWindowId != null) agentWindowId = s.agentWindowId;
        }
        let targetWin = null;
        if (!m.newWindow && agentWindowId != null && chrome.windows?.get) {
          try {
            const w = await chrome.windows.get(agentWindowId, { populate: true });
            const hasCall = (w.tabs || []).some((x) => x.audible && !(x.mutedInfo && x.mutedInfo.muted));
            if (w && w.type === 'normal' && !w.incognito && w.state !== 'minimized' && !hasCall) {
              targetWin = w;
            }
          } catch (e) { agentWindowId = null; }
        }
        if (targetWin) {
          const t = await chrome.tabs.create({ url: m.url || 'about:blank', active: !!m.active, windowId: targetWin.id });
          return { tabId: t.id, windowId: targetWin.id, reusedAgentWindow: true };
        }
        const prevWin = chrome.windows?.getLastFocused ? await chrome.windows.getLastFocused({ populate: false }).catch(() => null) : null;
        const w = await chrome.windows.create({
          url: m.url || 'about:blank',
          focused: false,
          type: 'normal',
          state: 'normal',
          width: 1200,
          height: 840,
        });
        agentWindowId = w.id;
        try { chrome.storage?.session?.set({ agentWindowId }); } catch (e) { /* ignore */ }
        if (prevWin && prevWin.id && prevWin.id !== w.id && prevWin.focused) {
          await chrome.windows.update(prevWin.id, { focused: true }).catch(() => {});
        }
        const firstTab = (w.tabs && w.tabs[0]) || null;
        return { tabId: firstTab ? firstTab.id : null, windowId: w.id, newWindow: true };
      }
      const t = await chrome.tabs.create({ url: m.url || 'about:blank', active: !!m.active });
      return { tabId: t.id, windowId: t.windowId };
    }
    case 'activate': {
      const tab = await chrome.tabs.get(m.tabId);
      await chrome.tabs.update(m.tabId, { active: true });
      if (tab?.windowId) {
        try { await chrome.windows.update(tab.windowId, { focused: true }); } catch (e) { /* ignore */ }
      }
      return true;
    }
    case 'restore_window': {
      if (m.windowId == null) throw new Error('restore_window needs windowId');
      const win = await chrome.windows.update(Number(m.windowId), { state: 'normal', focused: false });
      return { windowId: win ? win.id : Number(m.windowId), state: win ? win.state : 'normal' };
    }
    case 'close':
      await detach(m.tabId);
      await chrome.tabs.remove(m.tabId);
      return true;
    case 'detach':
      await detach(m.tabId);
      return true;
    case 'cdp_sessions': {
      const st = tabState.get(m.tabId);
      return st ? [...st.sessions] : [];
    }
    case 'cdp_batch': {
      await attach(m.tabId);
      const st = stateOf(m.tabId);
      const cmds = Array.isArray(m.commands) ? m.commands : [];
      if (!cmds.length) return [];
      const ms = Math.max(1000, Math.min(Number(m.timeoutMs) || 18000, 60000));
      const results = [];
      for (const cmd of cmds) {
        const method = cmd && cmd.method;
        if (!method) throw new Error('cdp_batch item missing method');
        if (st.pendingDialog && method !== 'Page.handleJavaScriptDialog') {
          throw new Error(`JS ${st.pendingDialog.type} dialog open: ${JSON.stringify(st.pendingDialog.message)}. Use action='dialog' first.`);
        }
        const res = await withTimeout(
          sendCdp(m.tabId, method, cmd.params || {}, cmd.sessionId || m.sessionId),
          ms,
          `CDP ${method} timed out after ${ms}ms on tab ${m.tabId} (page main thread may be frozen/heavy or JS dialog open; try action='dialog', 'reload', or 'done')`
        );
        results.push(res);
      }
      return results;
    }
    case 'cdp': {
      await attach(m.tabId);
      const st = stateOf(m.tabId);
      if (st.pendingDialog && m.method !== 'Page.handleJavaScriptDialog') {
        throw new Error(`JS ${st.pendingDialog.type} dialog open: ${JSON.stringify(st.pendingDialog.message)}. Use action='dialog' first.`);
      }
      const ms = Math.max(1000, Math.min(Number(m.timeoutMs) || 18000, 60000));
      return await withTimeout(
        sendCdp(m.tabId, m.method, m.params || {}, m.sessionId),
        ms,
        `CDP ${m.method} timed out after ${ms}ms on tab ${m.tabId} (page main thread may be frozen/heavy or JS dialog open; try action='dialog', 'reload', or 'done')`
      );
    }
    case 'logs': {
      const st = stateOf(m.tabId);
      const flt = String(m.filter || '').toLowerCase();
      const errorsOnly = Boolean(m.errorsOnly);
      const limit = Math.max(1, Math.min(Number(m.limit) || 40, 200));
      const out = { pendingDialog: st.pendingDialog };
      if (m.console !== false) {
        const rows = st.console.filter((ln) => {
          if (errorsOnly && !/^\[(error|warning|pageerror|assert)(?::|\])/i.test(ln)) return false;
          return !flt || ln.toLowerCase().includes(flt);
        });
        out.console_total = rows.length;
        out.console = rows.slice(-limit);
      }
      if (m.network !== false) {
        const rows = st.network
          .filter((n) => {
            if (errorsOnly) {
              const sm = /^(\d{3})\s/.exec(n.line);
              const isErr = n.line.startsWith('FAILED(') || (sm && Number(sm[1]) >= 400);
              if (!isErr) return false;
              return !flt || n.line.toLowerCase().includes(flt);
            }
            return (!flt || n.line.toLowerCase().includes(flt)) && (flt || m.allResources || !STATIC_TYPES.has(n.type));
          })
          .map((n) => n.line);
        out.network_total = rows.length;
        out.network = rows.slice(-limit);
      }
      if (m.clear) {
        st.console = [];
        st.network = [];
      }
      return out;
    }
    case 'dialog': {
      await attach(m.tabId);
      const st = stateOf(m.tabId);
      const info = st.pendingDialog;
      await withTimeout(sendCdp(m.tabId, 'Page.handleJavaScriptDialog', {
        accept: m.accept !== false,
        ...(m.promptText !== undefined ? { promptText: String(m.promptText) } : {}),
      }), 5000);
      st.pendingDialog = null;
      return { handled: info || { type: 'unknown', message: '' }, accept: m.accept !== false };
    }
    case 'upload': {
      await attach(m.tabId);
      const st = stateOf(m.tabId);
      const files = Array.isArray(m.files) ? m.files : [m.files];
      if (!files.length) throw new Error('upload needs files');
      await withTimeout(sendCdp(m.tabId, 'Page.setInterceptFileChooserDialog', { enabled: true }), 4000);
      try {
        const chooserPromise = new Promise((resolve, reject) => {
          const timer = setTimeout(() => {
            if (st.fcWaiter) { st.fcWaiter = null; reject(new Error('File chooser did not open after clicking upload trigger')); }
          }, Math.max(2000, Math.min(Number(m.waitMs) || 6000, 15000)));
          st.fcWaiter = {
            resolve: (v) => { clearTimeout(timer); resolve(v); },
            reject: (err) => { clearTimeout(timer); reject(err); },
          };
        });
        if (m.clickX !== undefined && m.clickY !== undefined) {
          const pt = { x: Number(m.clickX), y: Number(m.clickY), button: 'left', clickCount: 1 };
          await sendCdp(m.tabId, 'Input.dispatchMouseEvent', { type: 'mouseMoved', x: pt.x, y: pt.y }, m.sessionId);
          await sendCdp(m.tabId, 'Input.dispatchMouseEvent', { type: 'mousePressed', ...pt }, m.sessionId);
          await sendCdp(m.tabId, 'Input.dispatchMouseEvent', { type: 'mouseReleased', ...pt }, m.sessionId);
        } else if (m.clickExpr) {
          await sendCdp(m.tabId, 'Runtime.evaluate', { expression: m.clickExpr, userGesture: true, returnByValue: true }, m.sessionId);
        }
        const chooser = await chooserPromise;
        if (!chooser || !chooser.backendNodeId) {
          throw new Error('File chooser opened without backendNodeId');
        }
        await sendCdp(m.tabId, 'DOM.setFileInputFiles', { backendNodeId: chooser.backendNodeId, files });
        return { uploaded: files, mode: chooser.mode };
      } finally {
        await sendCdp(m.tabId, 'Page.setInterceptFileChooserDialog', { enabled: false }).catch(() => {});
      }
    }
    case 'downloads': {
      const items = chrome.downloads ? await chrome.downloads.search({ limit: 20, orderBy: ['-startTime'] }) : [];
      return {
        items: (items || []).map((d) => ({
          id: d.id, filename: d.filename, url: (d.url || '').slice(0, 200),
          state: d.state, bytesReceived: d.bytesReceived, totalBytes: d.totalBytes,
        })),
        recentEvents: downloadsLog.slice(-10),
      };
    }
    default:
      throw new Error('unknown op ' + m.op);
  }
}
