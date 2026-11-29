// Managers write the address of the crate onto an NFC tag and lock it – straight
// from the page, with Web NFC. That exists only in Chrome on Android, over HTTPS.
//
// The steps: write, read the tag back and compare, and only after that offer
// locking. Locking is final, so the tag is read and compared once more right
// before it, and the lock only gets a few seconds: a tag that has been taken
// away is not replaced by whichever tag comes next.
//
// From the first tap on "beschreiben" until "Fertig" the page keeps reading
// (one scan for the whole time). While it does, the tags go to this page and
// not to Android, which would otherwise open the address on the tag just
// written and so reload the page. Between the steps every tag held to the
// phone is checked and reported – the reading mode.
(function () {
  var box = document.getElementById('nfc-write');
  if (!box) return;
  if (!('NDEFReader' in window)) {
    document.getElementById('nfc-unsupported').hidden = false;
    return;
  }
  box.hidden = false;

  var url = box.dataset.url, lockable = box.dataset.lockable === '1';
  var writeButton = document.getElementById('nfc-write-button');
  var lockButton = document.getElementById('nfc-lock-button');
  var cancelButton = document.getElementById('nfc-cancel-button');
  var status = document.getElementById('nfc-status');
  var TAP_SECONDS = 30, LOCK_SECONDS = 10;
  var CONFIRMED_KEY = 'nfc-lock-confirmed';
  var checked = null;   // {serial} of the tag that last carried the address of this crate
  var session = null;   // AbortController of the scan that runs from the first step until "Fertig"
  var reader = null;    // the NDEFReader of that scan
  var running = null;   // AbortController of the step in progress
  var waiting = null;   // takes the next tag while a step waits for one
  var timer = null;
  var locked = {};      // serial numbers of the tags locked since the page was opened

  function say(text, kind) {
    status.textContent = text;
    status.className = 'nfc-status' + (kind ? ' ' + kind : '');
  }

  function explain(error) {
    switch (error && error.name) {
      case 'AbortError': return 'Abgebrochen – es wurde kein Tag erkannt.';
      case 'NotAllowedError': return 'Der Browser darf NFC nicht benutzen. Bitte die Berechtigung für diese Seite erlauben.';
      case 'NotSupportedError': return 'NFC ist ausgeschaltet, oder der Tag lässt sich so nicht verwenden.';
      case 'NotReadableError': return 'NFC ist gerade nicht verfügbar. Ist es in den Einstellungen eingeschaltet?';
      case 'NetworkError': return 'Die Übertragung ist abgebrochen. Den Tag ruhig ans Telefon halten und noch einmal versuchen.';
      case 'InvalidStateError': return 'Es läuft schon ein Vorgang. Bitte noch einmal versuchen.';
      default: return 'Das hat nicht geklappt' + (error && error.message ? ': ' + error.message : '.');
    }
  }

  // What is wrong with the tag, or '' if it carries exactly the address of this crate.
  function problemWith(event) {
    var records = event.message.records;
    if (!records.length) return 'Der Tag ist leer.';
    if (records.length !== 1) return 'Der Tag enthält ' + records.length + ' Einträge statt genau einem.';
    if (records[0].recordType !== 'url') return 'Der Eintrag auf dem Tag ist keine Adresse.';
    var found = new TextDecoder().decode(records[0].data);
    if (found !== url) return 'Auf dem Tag steht „' + found + '“ statt der Adresse dieser Crate.';
    return '';
  }

  function isOtherTag(event) {
    return Boolean(checked && checked.serial && event.serialNumber && event.serialNumber !== checked.serial);
  }

  function named(event) {
    return event.serialNumber ? 'Tag ' + event.serialNumber : 'Tag';
  }

  // The tag carries the address of this crate: it may be locked.
  function accept(event) {
    checked = {serial: event.serialNumber || ''};
    lockButton.hidden = !lockable;
    var next = lockable ? 'Er lässt sich noch überschreiben, bis er gesperrt wird.' : 'Sperren geht erst, wenn PUBLIC_BASE_URL gesetzt ist.';
    say('Geprüft – ' + named(event) + ' zeigt auf diese Crate. ' + next + ' ' + READING_HINT, 'ok');
  }

  var READING_HINT = 'Lesemodus: Tags zum Prüfen ans Telefon halten, die Seite bleibt dabei stehen. „Fertig“ beendet ihn.';

  // Reading mode: a tag held to the phone between the steps is checked and reported.
  function report(event) {
    var problem = problemWith(event);
    if (!problem && event.serialNumber && locked[event.serialNumber]) {
      return say('Gesperrt und geprüft – ' + named(event) + ' zeigt dauerhaft auf diese Crate. ' + READING_HINT, 'ok');
    }
    if (!problem) return accept(event);
    if (!isOtherTag(event)) {
      // the tag checked before no longer carries the address, or nothing was checked yet
      checked = null;
      lockButton.hidden = true;
    }
    say(named(event) + ': ' + problem + ' ' + READING_HINT, 'error');
  }

  // Starts the scan that lasts until "Fertig", unless it runs already.
  async function open() {
    if (session) return;
    var control = new AbortController(), scanner = new NDEFReader();
    scanner.onreading = function (event) {
      if (waiting) waiting.tag(event); else if (!running) report(event);
    };
    scanner.onreadingerror = function () {
      if (waiting) waiting.fail(new DOMException('Der Tag lässt sich nicht lesen.', 'DataError'));
      else if (!running) say('Der Tag lässt sich nicht lesen. ' + READING_HINT, 'error');
    };
    await scanner.scan({signal: control.signal});
    session = control;
    reader = scanner;
  }

  function close() {
    if (running) running.abort();
    if (session) session.abort();
    session = reader = null;
    checked = null;
    lockButton.hidden = true;
    cancelButton.hidden = true;
  }

  function begin() {
    running = new AbortController();
    writeButton.disabled = lockButton.disabled = true;
    cancelButton.textContent = 'Abbrechen';
    cancelButton.hidden = false;
    return running.signal;
  }

  // The step fails with a timeout unless it is done within the given time.
  function limit(seconds) {
    clearTimeout(timer);
    var step = running;
    timer = setTimeout(function () { step.abort(); }, seconds * 1000);
  }

  // The step is over; the scan goes on in reading mode.
  function end() {
    clearTimeout(timer);
    if (running) running.abort();
    running = waiting = null;
    writeButton.disabled = lockButton.disabled = false;
    cancelButton.textContent = 'Fertig';
    cancelButton.hidden = !session;
  }

  // The next tag held to the phone, as a reading event. onOther is called for every tag after it.
  function nextTag(signal, onOther) {
    return new Promise(function (resolve, reject) {
      var first = true;
      waiting = {
        tag: function (event) {
          if (first) { first = false; resolve(event); } else if (onOther) { onOther(event); }
        },
        fail: function (error) { if (first) reject(error); },
      };
      signal.addEventListener('abort', function () { reject(new DOMException('', 'AbortError')); });
    });
  }

  async function write() {
    checked = null;
    lockButton.hidden = true;
    var signal = begin();
    try {
      // reading first: from here on the tag belongs to this page, not to Android
      await open();
      say('Tag ans Telefon halten …');
      limit(TAP_SECONDS);
      await new NDEFReader().write({records: [{recordType: 'url', data: url}]}, {signal: signal});

      say('Geschrieben. Jetzt wird geprüft – Tag am Telefon lassen. Passiert nichts, kurz wegnehmen und wieder hinhalten …');
      limit(TAP_SECONDS);
      var event = await nextTag(signal);
      var problem = problemWith(event);
      if (problem) {
        say('Prüfung fehlgeschlagen: ' + problem + ' Bitte neu beschreiben.', 'error');
        return;
      }
      accept(event);
    } catch (error) {
      say(explain(error) + (session ? ' ' + READING_HINT : ''), 'error');
    } finally {
      end();
    }
  }

  // Asks once per device whether locking is understood to be final; the button says so every time.
  function lockConfirmed() {
    try { if (localStorage.getItem(CONFIRMED_KEY)) return true; } catch (error) {}
    if (!confirm('Tag endgültig sperren?\n\nDanach lässt er sich nie wieder beschreiben. Diese Frage kommt auf diesem Gerät nur einmal.')) return false;
    try { localStorage.setItem(CONFIRMED_KEY, '1'); } catch (error) {}
    return true;
  }

  async function lock() {
    if (!checked || !lockConfirmed()) return;
    var signal = begin(), step = running, wrongTag = false;
    try {
      await open();
      say('Tag ans Telefon halten und liegen lassen – er wird erst noch einmal geprüft …');
      limit(TAP_SECONDS);
      var event = await nextTag(signal, function (other) {
        // another tag turns up while the lock is waiting: stop, as far as that is still possible
        if (isOtherTag(other) || problemWith(other)) { wrongTag = true; step.abort(); }
      });
      var problem = isOtherTag(event)
        ? 'Das ist ein anderer Tag als der eben geprüfte (' + event.serialNumber + ' statt ' + checked.serial + ').'
        : problemWith(event);
      if (problem) {
        checked = null;
        lockButton.hidden = true;
        say('Nicht gesperrt. ' + problem + ' Bitte neu beschreiben.', 'error');
        return;
      }
      say('Geprüft. Sperre – Tag liegen lassen …');
      limit(LOCK_SECONDS);
      await reader.makeReadOnly({signal: signal});
      if (event.serialNumber) locked[event.serialNumber] = true;
      checked = null;
      lockButton.hidden = true;
      say('Gesperrt. ' + named(event) + ' zeigt dauerhaft auf diese Crate. ' + READING_HINT, 'ok');
    } catch (error) {
      if (wrongTag) {
        say('Abgebrochen: Es wurde ein anderer Tag ans Telefon gehalten. Bitte prüfen, ob er gesperrt wurde.', 'error');
      } else if (error && error.name === 'AbortError') {
        say('Nicht gesperrt: Der Tag war nicht mehr am Telefon. Bitte noch einmal versuchen und ihn liegen lassen.', 'error');
      } else {
        say('Nicht gesperrt. ' + explain(error), 'error');
      }
    } finally {
      end();
    }
  }

  writeButton.addEventListener('click', write);
  lockButton.addEventListener('click', lock);
  cancelButton.addEventListener('click', function () {
    if (running) return running.abort();
    close();
    say('Lesemodus beendet. Tags, die jetzt ans Telefon gehalten werden, öffnet wieder Android.');
  });
})();
