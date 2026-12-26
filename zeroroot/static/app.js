'use strict';

const $ = (id) => document.getElementById(id);
const screenImg = $('screen');
const kbd = $('kbd');

const MODIFIER_CODES = new Set([
  'ShiftLeft', 'ShiftRight', 'ControlLeft', 'ControlRight', 'AltLeft', 'AltRight',
  'MetaLeft', 'MetaRight', 'OSLeft', 'OSRight', 'CapsLock', 'Fn',
]);
// Used when a browser (e.g. iOS soft keyboard) reports an empty KeyboardEvent.code.
const KEY_TO_CODE = {
  Backspace: 'Backspace', Enter: 'Enter', Tab: 'Tab', Escape: 'Escape', Delete: 'Delete',
  ArrowLeft: 'ArrowLeft', ArrowRight: 'ArrowRight', ArrowUp: 'ArrowUp', ArrowDown: 'ArrowDown',
  Home: 'Home', End: 'End', PageUp: 'PageUp', PageDown: 'PageDown',
};
const MOUSE_BUTTONS = { 0: 'left', 1: 'middle', 2: 'right' };
const TAP_SLOP = 10;
const LONG_PRESS_MS = 600;

let connected = false;
let queue = [];
let inflight = false;
let rightNext = false;
let watchdog = null;

// ── Networking ────────────────────────────────────────────────────────────
async function post(path, body) {
  const res = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body || {}),
    credentials: 'same-origin',
  });
  let data = {};
  try { data = await res.json(); } catch (_) { /* empty body */ }
  return { status: res.status, data };
}

function enqueue(ev) {
  if (!connected) return;
  const last = queue[queue.length - 1];
  if (ev.t === 'move' && last && last.t === 'move') {
    queue[queue.length - 1] = ev;
  } else if (ev.t === 'scroll' && last && last.t === 'scroll') {
    last.dx += ev.dx;
    last.dy += ev.dy;
  } else {
    queue.push(ev);
  }
  flush();
}

function setNotice(text) {
  const el = document.getElementById('notice');
  el.textContent = text;
  el.hidden = !text;
}

async function flush() {
  if (inflight || !queue.length || !connected) return;
  inflight = true;
  const batch = queue.splice(0, 100);
  try {
    const r = await post('/api/input', { events: batch });
    if (r.status === 401) showLogin('The session ended.');
    setNotice(r.status === 403
      ? 'View only: the Mac has not allowed remote control. On the Mac, enable Accessibility for the app running ZeroRoot (System Settings > Privacy & Security > Accessibility), then restart ZeroRoot.'
      : '');
  } catch (_) {
    // Network hiccup: drop this batch rather than replaying stale input later.
  } finally {
    inflight = false;
    if (queue.length) flush();
  }
}

// ── Screens ───────────────────────────────────────────────────────────────
function startStream() {
  screenImg.src = '/api/stream?t=' + Date.now();
}

function showViewer() {
  connected = true;
  $('login').hidden = true;
  $('viewer').hidden = false;
  startStream();
  clearInterval(watchdog);
  watchdog = setInterval(checkSession, 5000);
}

function showLogin(message) {
  connected = false;
  queue = [];
  clearInterval(watchdog);
  screenImg.removeAttribute('src');
  $('viewer').hidden = true;
  $('login').hidden = false;
  $('login-status').textContent = message || '';
  $('connect').disabled = false;
}

async function checkSession() {
  if (!connected) return;
  try {
    const res = await fetch('/api/me', { credentials: 'same-origin' });
    if (res.status === 401) showLogin('The session ended.');
  } catch (_) { /* host unreachable; keep trying */ }
}

screenImg.addEventListener('error', async () => {
  if (!connected) return;
  await checkSession();
  if (connected) setTimeout(() => { if (connected) startStream(); }, 1000);
});

$('login-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('connect').disabled = true;
  $('login-status').textContent = 'Waiting for the person at the host to approve…';
  const name = $('name').value.trim() || navigator.platform || 'Browser';
  localStorage.setItem('rd-name', $('name').value.trim());
  let r;
  try {
    r = await post('/api/login', { password: $('password').value, name });
  } catch (_) {
    showLogin('Could not reach the host.');
    return;
  }
  $('password').value = '';
  if (r.status === 200) return showViewer();
  const messages = {
    401: 'Wrong password.',
    403: 'The host declined the connection.',
    429: `Too many attempts. Try again in ${r.data.retry_after || 30} seconds.`,
  };
  showLogin(messages[r.status] || 'Login failed.');
});

$('btn-disconnect').addEventListener('click', async () => {
  try { await post('/api/logout'); } catch (_) { /* ignore */ }
  showLogin('Disconnected.');
});

// ── Mouse and touch ───────────────────────────────────────────────────────
function clamp(v) { return Math.min(1, Math.max(0, v)); }

function pos(e) {
  const r = screenImg.getBoundingClientRect();
  return { x: clamp((e.clientX - r.left) / r.width), y: clamp((e.clientY - r.top) / r.height) };
}

function mods(e) {
  let ctrl = e.ctrlKey;
  let meta = e.metaKey;
  if ($('swap').checked) [ctrl, meta] = [meta, ctrl];
  const m = [];
  if (e.shiftKey) m.push('shift');
  if (ctrl) m.push('ctrl');
  if (e.altKey) m.push('alt');
  if (meta) m.push('meta');
  return m;
}

function click(p, button) {
  enqueue({ t: 'move', x: p.x, y: p.y });
  enqueue({ t: 'down', b: button, x: p.x, y: p.y });
  enqueue({ t: 'up', b: button, x: p.x, y: p.y });
}

function setRightNext(on) {
  rightNext = on;
  $('btn-right').setAttribute('aria-pressed', String(on));
}

// Touch gestures: tap = click, long press = right-click, drag = left-drag, two fingers = scroll.
const touches = new Map();
let gesture = null;

function average(axis) {
  let sum = 0;
  for (const t of touches.values()) sum += t[axis];
  return sum / touches.size;
}

function touchDown(e) {
  touches.set(e.pointerId, { x: e.clientX, y: e.clientY });
  if (touches.size === 1) {
    const p = pos(e);
    gesture = { mode: 'pending', p, last: p, cx: e.clientX, cy: e.clientY };
    gesture.timer = setTimeout(() => {
      if (gesture && gesture.mode === 'pending') {
        gesture.mode = 'done';
        click(p, 'right');
      }
    }, LONG_PRESS_MS);
  } else if (touches.size === 2 && gesture) {
    clearTimeout(gesture.timer);
    if (gesture.mode === 'drag') enqueue({ t: 'up', b: 'left', x: gesture.last.x, y: gesture.last.y });
    gesture.mode = 'scroll';
    gesture.cx = average('x');
    gesture.cy = average('y');
  }
}

function touchMove(e) {
  if (!touches.has(e.pointerId) || !gesture) return;
  touches.set(e.pointerId, { x: e.clientX, y: e.clientY });
  if (gesture.mode === 'scroll') {
    const ax = average('x');
    const ay = average('y');
    enqueue({ t: 'scroll', dx: Math.round((ax - gesture.cx) * 2), dy: Math.round((ay - gesture.cy) * 2) });
    gesture.cx = ax;
    gesture.cy = ay;
    return;
  }
  const p = pos(e);
  if (gesture.mode === 'pending' && Math.hypot(e.clientX - gesture.cx, e.clientY - gesture.cy) > TAP_SLOP) {
    clearTimeout(gesture.timer);
    gesture.mode = 'drag';
    enqueue({ t: 'move', x: gesture.p.x, y: gesture.p.y });
    enqueue({ t: 'down', b: 'left', x: gesture.p.x, y: gesture.p.y });
  }
  if (gesture.mode === 'drag') {
    gesture.last = p;
    enqueue({ t: 'move', x: p.x, y: p.y });
  }
}

function touchUp(e, cancelled) {
  touches.delete(e.pointerId);
  if (!gesture || touches.size > 0) return;
  clearTimeout(gesture.timer);
  if (gesture.mode === 'pending' && !cancelled) {
    click(gesture.p, rightNext ? 'right' : 'left');
    setRightNext(false);
  } else if (gesture.mode === 'drag') {
    enqueue({ t: 'up', b: 'left', x: gesture.last.x, y: gesture.last.y });
  }
  gesture = null;
}

screenImg.addEventListener('pointerdown', (e) => {
  e.preventDefault();
  // Return keyboard focus to the page so key presses go to the remote screen.
  if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
  screenImg.setPointerCapture(e.pointerId);
  if (e.pointerType === 'touch') return touchDown(e);
  const button = MOUSE_BUTTONS[e.button];
  if (!button) return;
  const p = pos(e);
  const b = rightNext && button === 'left' ? 'right' : button;
  if (rightNext) setRightNext(false);
  enqueue({ t: 'down', b, x: p.x, y: p.y, m: mods(e) });
  screenImg.dataset.held = b;
});

screenImg.addEventListener('pointermove', (e) => {
  if (e.pointerType === 'touch') return touchMove(e);
  const p = pos(e);
  enqueue({ t: 'move', x: p.x, y: p.y, m: mods(e) });
});

screenImg.addEventListener('pointerup', (e) => {
  if (e.pointerType === 'touch') return touchUp(e, false);
  const button = screenImg.dataset.held || MOUSE_BUTTONS[e.button];
  delete screenImg.dataset.held;
  if (!button) return;
  const p = pos(e);
  enqueue({ t: 'up', b: button, x: p.x, y: p.y, m: mods(e) });
});

screenImg.addEventListener('pointercancel', (e) => {
  if (e.pointerType === 'touch') touchUp(e, true);
});

$('stage').addEventListener('contextmenu', (e) => e.preventDefault());

$('stage').addEventListener('wheel', (e) => {
  e.preventDefault();
  const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1;
  enqueue({ t: 'scroll', dx: Math.round(-e.deltaX * unit), dy: Math.round(-e.deltaY * unit) });
}, { passive: false });

$('btn-right').addEventListener('click', () => setRightNext(!rightNext));

// ── Keyboard ──────────────────────────────────────────────────────────────
function keyHandler(down) {
  return (e) => {
    if (!connected) return;
    const target = e.target;
    const onKbd = target === kbd;
    if (!onKbd && (target.tagName === 'INPUT' || target.tagName === 'SELECT' || target.tagName === 'TEXTAREA')) return;
    let code = e.code || KEY_TO_CODE[e.key];
    // The soft keyboard's printable characters arrive through the 'input' event instead.
    if (onKbd && !KEY_TO_CODE[e.key]) return;
    if (onKbd) code = KEY_TO_CODE[e.key];
    if (!code || MODIFIER_CODES.has(code)) return;
    e.preventDefault();
    enqueue({ t: 'key', code, down, m: mods(e) });
  };
}

document.addEventListener('keydown', keyHandler(true));
document.addEventListener('keyup', keyHandler(false));

kbd.addEventListener('input', (e) => {
  if (e.inputType === 'insertLineBreak') {
    enqueue({ t: 'key', code: 'Enter', down: true });
    enqueue({ t: 'key', code: 'Enter', down: false });
  } else if (e.inputType === 'deleteContentBackward') {
    enqueue({ t: 'key', code: 'Backspace', down: true });
    enqueue({ t: 'key', code: 'Backspace', down: false });
  } else if (kbd.value) {
    enqueue({ t: 'text', s: kbd.value });
  }
  kbd.value = '';
});

$('btn-keyboard').addEventListener('click', () => kbd.focus());

$('text-form').addEventListener('submit', (e) => {
  e.preventDefault();
  const text = $('text').value;
  if (text) enqueue({ t: 'text', s: text });
  $('text').value = '';
});

$('combo').addEventListener('change', () => {
  const value = $('combo').value;
  $('combo').value = '';
  if (!value) return;
  const parts = value.split('+');
  const code = parts.pop();
  enqueue({ t: 'key', code, down: true, m: parts });
  enqueue({ t: 'key', code, down: false, m: parts });
});

// ── Start ─────────────────────────────────────────────────────────────────
$('name').value = localStorage.getItem('rd-name') || '';
fetch('/api/me', { credentials: 'same-origin' })
  .then((res) => (res.status === 200 ? showViewer() : showLogin('')))
  .catch(() => showLogin('Could not reach the host.'));
