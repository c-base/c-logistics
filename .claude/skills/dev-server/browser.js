#!/usr/bin/env node
// Opens a page of the local dev server in headless Chromium as a logged-in member,
// takes a screenshot and prints where the browser ended up.
//
//   node .claude/skills/dev-server/browser.js [options] <url or path> <out.png>
//
//   --base <url>      server to talk to (default http://127.0.0.1:8000)
//   --user <name>     member to log in as (default: the first superuser)
//   --width <px>      viewport width, below 600 emulates a phone (default 1300)
//   --height <px>     viewport height (default 1000)
//   --wait <ms>       time between loading and the screenshot (default 2500)
//   --eval <js>       expression evaluated in the page before the screenshot; its value is printed
//   --video <file>    .y4m or .mjpeg shown by the fake camera (for /scan/)
//   --pdf <file>      also print the page into this PDF, with the page size of its CSS (print views)
//
// Run from the project root. The login is a temporary session in the local
// database, deleted again at the end. Needs Node 22 (built-in WebSocket).
const { spawn, execFileSync } = require('child_process');
const fs = require('fs'), os = require('os'), path = require('path');

const options = { width: 1300, height: 1000, wait: 2500 };
const rest = [];
for (let args = process.argv.slice(2), i = 0; i < args.length; i++) {
  if (args[i].startsWith('--')) options[args[i].slice(2)] = args[++i]; else rest.push(args[i]);
}
if (rest.length !== 2) {
  console.error('usage: browser.js [--base url] [--user name] [--width px] [--height px] [--wait ms] [--eval js] [--video file] [--pdf file] <url> <out.png>');
  process.exit(2);
}
const BASE = options.base || 'http://127.0.0.1:8000';
const url = rest[0].startsWith('/') ? BASE + rest[0] : rest[0], out = rest[1];

function django(code) {
  return execFileSync('.venv/bin/python', ['manage.py', 'shell', '-c', code], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] })
    .trim().split('\n').pop();
}
const session = django(`
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from members.models import Member
name = ${JSON.stringify(options.user || '')}
member = Member.objects.get(username=name) if name else Member.objects.filter(is_superuser=True).order_by('pk').first()
store = SessionStore()
store[SESSION_KEY] = str(member.pk)
store[BACKEND_SESSION_KEY] = 'django.contrib.auth.backends.ModelBackend'
store[HASH_SESSION_KEY] = member.get_session_auth_hash()
store.create()
print(store.session_key)
`);
function forget() {
  django(`
from django.contrib.sessions.models import Session
Session.objects.filter(session_key=${JSON.stringify(session)}).delete()
`);
}

// Chromium is a snap here: it only reads and writes below ~/snap/chromium/common, not in /tmp.
const port = 9300 + Math.floor(Math.random() * 500);
const work = path.join(os.homedir(), 'snap/chromium/common/c-logistics-browser-' + port);
fs.mkdirSync(work, { recursive: true });
const flags = ['--headless=new', '--disable-gpu', '--hide-scrollbars', '--remote-debugging-port=' + port,
  '--user-data-dir=' + path.join(work, 'profile'), '--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream'];
if (options.video) {
  const copy = path.join(work, 'camera' + path.extname(options.video));
  fs.copyFileSync(options.video, copy);
  flags.push('--use-file-for-fake-video-capture=' + copy);
}
const chrome = spawn('chromium', [...flags, 'about:blank'], { stdio: 'ignore' });
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function cleanUp() {
  chrome.kill();
  try { forget(); } catch (error) { console.error('session not deleted:', session); }
  fs.rmSync(work, { recursive: true, force: true });
}

(async () => {
  let target;
  for (let i = 0; i < 80 && !target; i++) {
    await sleep(250);
    try { target = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find(entry => entry.type === 'page'); } catch (error) {}
  }
  if (!target) throw new Error('Chromium did not start.');
  const socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise(resolve => { socket.onopen = resolve; });
  let id = 0;
  const pending = {};
  socket.onmessage = message => {
    const data = JSON.parse(message.data);
    if (data.id && pending[data.id]) pending[data.id](data);
  };
  const send = (method, params = {}) => new Promise(resolve => {
    pending[++id] = resolve;
    socket.send(JSON.stringify({ id, method, params }));
  });
  const evaluate = async expression =>
    (await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true })).result.result.value;

  await send('Network.enable');
  await send('Network.setCookie', { name: 'sessionid', value: session, url: BASE + '/' });
  await send('Emulation.setDeviceMetricsOverride', {
    width: +options.width, height: +options.height, deviceScaleFactor: 2, mobile: +options.width < 600,
  });
  await send('Page.enable');
  await send('Page.navigate', { url });
  await sleep(+options.wait);
  if (options.eval) console.log('eval:', JSON.stringify(await evaluate(options.eval)));
  console.log('href:', await evaluate('location.href'));
  // wider than the viewport means something overflows sideways
  console.log('width:', await evaluate('document.documentElement.scrollWidth + " of " + innerWidth'));
  const shot = await send('Page.captureScreenshot', { format: 'png' });
  fs.writeFileSync(out, Buffer.from(shot.result.data, 'base64'));
  if (options.pdf) {
    const printed = await send('Page.printToPDF', { preferCSSPageSize: true, printBackground: false });
    fs.writeFileSync(options.pdf, Buffer.from(printed.result.data, 'base64'));
  }
  socket.close();
})().then(() => { cleanUp(); process.exit(0); }, error => { console.error(error); cleanUp(); process.exit(1); });
