// Scans the QR code of a label with the camera and opens its crate – inside the
// installed app, where there is no address bar and no scanner of the browser.
//
// Reading uses the BarcodeDetector of the browser where there is one (Chrome on
// Android). Everywhere else jsQR is loaded and reads the camera image from a
// canvas. The camera needs HTTPS (or localhost) and the permission for this page.
//
// Only codes that point to a crate of this app are followed: the address has to
// be on one of the hosts in data-hosts and consist of nothing but an ID.
//
// With data-action-url the page is a scan mode (/scan/?mode=…): a crate that was
// read is not opened but posted to that address, the answer goes into the list
// below the camera, and the scanner keeps looking for the next one. There, NFC
// tags are read as well where the browser can do it (Chrome on Android).
// "In die Liste übernehmen" opens the list narrowed to the scanned crates.
// data-keep names a mode that remembers them across a reload (sessionStorage);
// data-idle is a mode that still lacks a choice: the camera stays off.
(function () {
  var box = document.getElementById('scanner');
  if (!box || box.dataset.idle !== undefined) return;
  var video = document.getElementById('scan-video');
  var status = document.getElementById('scan-status');
  var torchButton = document.getElementById('scan-torch');
  var hosts = box.dataset.hosts.split(' ');
  var INTERVAL = 150;       // milliseconds between two looks at the camera image
  var REJECT_SECONDS = 3;   // how long a code that led nowhere is not looked at again
  var stream = null;        // the running camera, or null
  var detect = null;        // reads the codes in the current camera image
  var timer = null;
  var starting = false, leaving = false;
  var rejected = {text: '', until: 0};
  var torchOn = false;
  var actionUrl = box.dataset.actionUrl || '';   // set in a scan mode
  var handled = {};                              // scan mode: ID -> 'pending' or 'done'
  var last = {code: '', at: 0};                  // scan mode: the crate still held into the camera
  var HOLD_SECONDS = 3;
  var keepKey = box.dataset.keep || '';          // scan mode that remembers its crates
  var scanned = [];                              // scan mode: what the list below shows, oldest first

  function say(text, kind) {
    status.textContent = text;
    status.className = 'scan-status' + (kind ? ' ' + kind : '');
  }

  function explain(error) {
    switch (error && error.name) {
      case 'NotAllowedError': return 'Der Browser darf die Kamera nicht benutzen. Bitte die Berechtigung für diese Seite erlauben.';
      case 'NotFoundError':
      case 'OverconstrainedError': return 'Es wurde keine Kamera gefunden.';
      case 'NotReadableError': return 'Die Kamera ist gerade nicht verfügbar. Benutzt sie eine andere App?';
      default: return 'Die Kamera lässt sich nicht starten' + (error && error.message ? ': ' + error.message : '.');
    }
  }

  // The ID of the crate a scanned text points to, or null if it is not a label of this app.
  function crateCode(text) {
    var url;
    try { url = new URL(text.trim()); } catch (error) { return null; }
    if (!/^https?:$/.test(url.protocol) || hosts.indexOf(url.host) < 0) return null;
    // /<ID>, and the earlier spellings /<ID>/ and /c/<ID>/
    var match = /^\/(?:c\/)?([0-9A-Fa-f]{1,4})\/?$/.exec(url.pathname);
    if (!match) return null;
    return ('0000' + match[1].toUpperCase()).slice(-4);
  }

  function loadScript(src) {
    return new Promise(function (resolve, reject) {
      var script = document.createElement('script');
      script.src = src;
      script.onload = resolve;
      script.onerror = function () { reject(new Error('Der QR-Leser konnte nicht geladen werden.')); };
      document.head.appendChild(script);
    });
  }

  // A function that returns the texts of the QR codes in the camera image, as a promise.
  async function makeDetector() {
    if ('BarcodeDetector' in window) {
      try {
        var formats = await BarcodeDetector.getSupportedFormats();
        if (formats.indexOf('qr_code') >= 0) {
          var native = new BarcodeDetector({formats: ['qr_code']});
          return function () {
            return native.detect(video).then(function (codes) {
              return codes.map(function (code) { return code.rawValue; });
            });
          };
        }
      } catch (error) {}
    }
    await loadScript(box.dataset.fallback);
    var canvas = document.createElement('canvas');
    var context = canvas.getContext('2d', {willReadFrequently: true});
    var MAX_SIDE = 800;   // more pixels only cost time; the codes on the labels are coarse
    return function () {
      var scale = Math.min(1, MAX_SIDE / Math.max(video.videoWidth, video.videoHeight));
      var width = canvas.width = Math.round(video.videoWidth * scale);
      var height = canvas.height = Math.round(video.videoHeight * scale);
      context.drawImage(video, 0, 0, width, height);
      var found = jsQR(context.getImageData(0, 0, width, height).data, width, height, {inversionAttempts: 'dontInvert'});
      return Promise.resolve(found && found.data ? [found.data] : []);
    };
  }

  function reject(text, message) {
    rejected = {text: text, until: Date.now() + REJECT_SECONDS * 1000};
    say(message, 'error');
  }

  // Opens the crate – after asking the server whether it exists, so that a label
  // of a deleted crate does not end on an error page.
  async function open(text, code) {
    leaving = true;
    box.classList.add('found');
    say('Crate ' + code + ' …', 'ok');
    var target = box.dataset.crateUrl.replace('0000', code);
    try {
      var response = await fetch(target, {method: 'HEAD', credentials: 'same-origin'});
      if (response.status === 404) {
        leaving = false;
        box.classList.remove('found');
        reject(text, 'Die Crate ' + code + ' gibt es nicht.');
        return look();
      }
    } catch (error) {
      // no answer: the page itself says what is wrong
    }
    if (navigator.vibrate) navigator.vibrate(60);
    location.href = target;
  }

  function logged() {
    var list = document.getElementById('scan-list');
    document.getElementById('scan-count').textContent = list.children.length;
    document.getElementById('scan-log-actions').hidden = !scanned.length;
    document.getElementById('scan-to-list').href = box.dataset.listUrl + '?' +
      scanned.map(function (entry) { return 'c=' + entry.code; }).join('&');
    if (keepKey) {
      try { sessionStorage.setItem(keepKey, JSON.stringify(scanned)); } catch (error) {}
    }
  }

  function row(code, name, result, changed) {
    scanned.push({code: code, name: name, result: result, changed: changed});
    var item = document.createElement('li'), link = document.createElement('a');
    var label = document.createElement('span'), outcome = document.createElement('span');
    link.href = box.dataset.crateUrl.replace('0000', code);
    link.className = 'code';
    link.textContent = code;
    label.className = 'name';
    label.textContent = name;
    outcome.className = 'result';
    outcome.textContent = result;
    if (!changed) item.className = 'unchanged';
    item.append(link, label, outcome);
    var list = document.getElementById('scan-list');
    list.insertBefore(item, list.firstChild);
    logged();
  }

  // A mode that collects: what was scanned before a reload is there again, until "Auswahl leeren".
  if (keepKey) {
    var kept = [];
    try { kept = JSON.parse(sessionStorage.getItem(keepKey)) || []; } catch (error) {}
    kept.forEach(function (entry) {
      handled[entry.code] = 'done';
      row(entry.code, entry.name, entry.result, entry.changed);
    });
    document.getElementById('scan-clear').addEventListener('click', function () {
      scanned = [];
      handled = {};
      last.code = '';
      document.getElementById('scan-list').textContent = '';
      logged();
    });
  }

  // Scan mode: hands the crate to the server, once per visit of the page.
  async function act(code) {
    var now = Date.now(), held = code === last.code && now - last.at < HOLD_SECONDS * 1000;
    last = {code: code, at: now};
    if (handled[code] === 'pending' || held) return;
    if (handled[code] === 'done') return say('Crate ' + code + ' ist schon gescannt.');
    handled[code] = 'pending';
    say('Crate ' + code + ' …');
    var body = new URLSearchParams();
    body.append('code', code);
    try {
      var response = await fetch(actionUrl, {method: 'POST', credentials: 'same-origin', headers: {'X-CSRFToken': box.dataset.csrf}, body: body});
      var answer = await response.json();
    } catch (error) {
      delete handled[code];
      last.code = '';
      if (navigator.vibrate) navigator.vibrate([60, 80, 60]);
      return say('Crate ' + code + ' wurde nicht gespeichert – keine Verbindung, oder nicht mehr angemeldet. Bitte noch einmal scannen.', 'error');
    }
    if (!answer.ok) {
      delete handled[code];
      if (navigator.vibrate) navigator.vibrate([60, 80, 60]);
      return say(answer.message, 'error');
    }
    handled[code] = 'done';
    if (navigator.vibrate) navigator.vibrate(60);
    row(answer.code, answer.name, answer.message, answer.changed);
    say('Crate ' + answer.code + ' ' + answer.name + ': ' + answer.message, 'ok');
  }

  // Scan mode: NFC tags carry the same address as the QR code. Reading them needs
  // a tap on the button, and exists only in Chrome on Android.
  var nfcButton = document.getElementById('scan-nfc');
  if (actionUrl && nfcButton && 'NDEFReader' in window) {
    nfcButton.hidden = false;
    nfcButton.addEventListener('click', async function () {
      var reader = new NDEFReader();
      reader.onreading = function (event) {
        var decoder = new TextDecoder(), codes = [];
        event.message.records.forEach(function (record) {
          if (record.recordType !== 'url' && record.recordType !== 'absolute-url') return;
          var code = crateCode(decoder.decode(record.data));
          if (code) codes.push(code);
        });
        if (!codes.length) return say('Dieser NFC-Tag gehört zu keiner Crate.', 'error');
        // a tag is held to the phone on purpose: no waiting as with the camera image
        last.code = '';
        act(codes[0]);
      };
      reader.onreadingerror = function () { say('Der NFC-Tag lässt sich nicht lesen. Bitte noch einmal ans Telefon halten.', 'error'); };
      try {
        await reader.scan();
        nfcButton.disabled = true;
        nfcButton.textContent = 'NFC-Tags werden mitgelesen';
      } catch (error) {
        say(error && error.name === 'NotAllowedError' ? 'Der Browser darf NFC nicht benutzen. Bitte die Berechtigung für diese Seite erlauben.'
          : 'NFC ist nicht verfügbar. Ist es in den Einstellungen eingeschaltet?', 'error');
      }
    });
  }

  function look() {
    clearTimeout(timer);
    timer = setTimeout(async function () {
      if (!stream || leaving) return;
      var texts = [];
      // before the first image arrives there is nothing to read
      if (video.readyState >= 2 && video.videoWidth) {
        try { texts = await detect(); } catch (error) {}
      }
      if (!stream || leaving) return;
      for (var i = 0; i < texts.length; i++) {
        var code = crateCode(texts[i]);
        if (code && !actionUrl) return open(texts[i], code);
        if (code) {
          rejected.text = '';
          act(code);
          return look();
        }
      }
      if (texts.length && (texts[0] !== rejected.text || Date.now() > rejected.until)) {
        var shown = texts[0].length > 80 ? texts[0].slice(0, 80) + '…' : texts[0];
        reject(texts[0], 'Das ist kein Label einer Crate: ' + shown);
      } else if (!texts.length && rejected.text && Date.now() > rejected.until) {
        rejected.text = '';
        say('Den QR-Code auf dem Label in den Rahmen halten.');
      }
      look();
    }, INTERVAL);
  }

  // The light of the phone, where the camera offers it: storage rooms are dark.
  function offerTorch() {
    var track = stream.getVideoTracks()[0];
    var capabilities = track && track.getCapabilities ? track.getCapabilities() : {};
    torchOn = false;
    torchButton.textContent = 'Licht an';
    torchButton.hidden = !capabilities.torch;
  }

  torchButton.addEventListener('click', function () {
    var track = stream && stream.getVideoTracks()[0];
    if (!track) return;
    track.applyConstraints({advanced: [{torch: !torchOn}]}).then(function () {
      torchOn = !torchOn;
      torchButton.textContent = torchOn ? 'Licht aus' : 'Licht an';
    }, function () { torchButton.hidden = true; });
  });

  async function start() {
    if (stream || starting) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      return say(window.isSecureContext ? 'Dieser Browser gibt der Seite keine Kamera.' : 'Die Kamera geht nur über HTTPS.', 'error');
    }
    starting = true;
    leaving = false;
    box.classList.remove('found');
    try {
      if (!detect) detect = await makeDetector();
      var camera = await navigator.mediaDevices.getUserMedia({video: {facingMode: 'environment'}, audio: false});
      // the page was left while the browser asked for the permission
      if (document.hidden) {
        camera.getTracks().forEach(function (track) { track.stop(); });
        return;
      }
      stream = camera;
      video.srcObject = stream;
      await video.play();
      offerTorch();
      say('Den QR-Code auf dem Label in den Rahmen halten.');
      look();
    } catch (error) {
      stop();
      say(error instanceof DOMException ? explain(error) : error.message, 'error');
    } finally {
      starting = false;
    }
  }

  function stop() {
    clearTimeout(timer);
    if (stream) stream.getTracks().forEach(function (track) { track.stop(); });
    stream = null;
    video.srcObject = null;
    torchButton.hidden = true;
  }

  // The camera only runs while the page is in front; coming back with "back" starts it again.
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) stop(); else start();
  });
  window.addEventListener('pagehide', stop);
  window.addEventListener('pageshow', function (event) { if (event.persisted) start(); });
  start();
})();
