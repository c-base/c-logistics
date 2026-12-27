// Signs (/signs/): sets the sheet from the form, shrinks the lines until they fit,
// scales the sheet into the page and keeps the sign in the address.
(function () {
  var form = document.getElementById('sign-form');
  var sheet = document.getElementById('sign-sheet');
  var stage = document.getElementById('sign-stage');
  if (!form || !sheet) return;
  var config = JSON.parse(document.getElementById('sign-config').textContent);
  var assets = sheet.dataset.assets;
  var band = sheet.querySelector('.sign-band');
  var slots = { left: band.querySelector('.left'), center: band.querySelector('.center'), right: band.querySelector('.right') };
  var content = sheet.querySelector('.sign-content');
  var textbox = sheet.querySelector('.sign-textbox');
  var qr = sheet.querySelector('.sign-qr');
  var inner = sheet.querySelector('.sign-inner');
  var head = sheet.querySelector('.sign-head');
  var text = sheet.querySelector('.sign-text');
  var pageRule = document.getElementById('sign-page');

  function value(name) { return form.elements[name].value; }

  function setLines(target, typed) {
    target.textContent = '';
    var lines = typed.replace(/\r/g, '').replace(/\s+$/, '').split('\n');
    if (lines.length === 1 && !lines[0].trim()) return;
    lines.forEach(function (line) {
      var row = document.createElement('div'), span = document.createElement('span');
      row.className = 'sign-line';
      // an empty line keeps its height, as an empty paragraph does
      span.textContent = line.trim() ? line : ' ';
      row.appendChild(span);
      target.appendChild(row);
    });
  }

  function image(path, className) {
    var img = document.createElement('img');
    img.src = assets + path;
    img.alt = '';
    img.className = className;
    img.addEventListener('load', fit);
    return img;
  }

  function points(name, fallback) {
    var field = form.elements[name], number = parseFloat(field.value);
    if (!isFinite(number)) return fallback;
    return Math.min(Math.max(number, parseFloat(field.min)), parseFloat(field.max));
  }

  function widest(block) {
    var width = 0;
    block.querySelectorAll('span').forEach(function (span) { width = Math.max(width, span.offsetWidth); });
    return width;
  }

  // what the QR code leaves of the sheet
  function room() { return { width: textbox.clientWidth, height: textbox.clientHeight }; }

  // The picture of the QR code comes from the server; while typing, only once the content rests.
  var qrTimer, qrShown = null;
  function showQr(code) {
    clearTimeout(qrTimer);
    if (code === qrShown) return;
    function load() { qrShown = code; qr.src = sheet.dataset.qr + '?c=' + encodeURIComponent(code); }
    if (qrShown === null) load(); else qrTimer = setTimeout(load, 350);
  }

  // Every block as large as asked for, smaller only when its widest line or the whole text does not fit.
  function fit() {
    var sizes = { head: points('hs', 180), text: points('ts', 72) };
    function apply() { head.style.fontSize = sizes.head + 'pt'; text.style.fontSize = sizes.text + 'pt'; }
    apply();
    var space = room();
    [['head', head], ['text', text]].forEach(function (pair) {
      var width = widest(pair[1]);
      if (width > space.width) sizes[pair[0]] *= space.width / width * 0.995;
    });
    apply();
    for (var round = 0; round < 6 && inner.offsetHeight > space.height; round++) {
      var factor = space.height / inner.offsetHeight * 0.995;
      sizes.head *= factor;
      sizes.text *= factor;
      apply();
    }
    scale();
  }

  // On the screen the sheet is as wide as the space next to the form, never larger than life.
  function scale() {
    var factor = Math.min(1, stage.clientWidth / sheet.offsetWidth);
    sheet.style.transform = 'scale(' + factor + ')';
    stage.style.height = sheet.offsetHeight * factor + 'px';
  }

  function render() {
    var scheme = config.schemes[value('s')] || config.schemes.white;
    var portrait = value('f') === 'portrait';
    var position = value('p'), top = position.charAt(0) === 't';
    var side = { l: 'left', c: 'center', r: 'right' }[position.charAt(1)] || 'right';
    sheet.className = 'sign-sheet' + (portrait ? ' portrait' : '') + (top ? ' logo-top' : '') +
      (value('s') === 'dark' ? ' dark' : '') + (form.elements.b.checked ? ' framed' : '');
    sheet.style.setProperty('--paper', scheme.paper);
    sheet.style.setProperty('--ink', scheme.ink);
    pageRule.textContent = '@page { size: A4 ' + (portrait ? 'portrait' : 'landscape') + '; margin: 0; }';

    Object.keys(slots).forEach(function (key) { slots[key].textContent = ''; });
    var logo = value('l'), deco = form.elements.d, color = value('lc');
    if (config.logoFiles[logo]) {
      slots[side].appendChild(image('logos/' + config.logoFiles[logo] + (color === 'auto' ? scheme.logo : color) + '.svg', 'sign-logo'));
    }
    if (deco.value) {
      var className = 'sign-deco' + (deco.selectedOptions[0].dataset.mono ? ' mono' : '');
      // opposite the logo; around a logo in the middle, or without one, on both sides
      var places = !config.logoFiles[logo] || side === 'center' ? ['left', 'right'] : [side === 'left' ? 'right' : 'left'];
      places.forEach(function (place) { slots[place].appendChild(image(deco.value, className)); });
    }
    band.classList.toggle('empty', !config.logoFiles[logo] && !deco.value);

    var code = value('q').trim();
    content.className = 'sign-content' + (code ? ' qr-' + value('qp') : '');
    qr.hidden = !code;
    if (code) {
      var edge = points('qs', 60);
      qr.style.width = qr.style.height = edge + 'mm';
      showQr(code);
    }

    setLines(head, value('h'));
    setLines(text, value('t'));
    text.className = 'sign-text ' + value('tf');
    fit();
  }

  // The address describes the sign, so that it can be reloaded, bookmarked and passed on.
  var remember;
  function keep() {
    clearTimeout(remember);
    remember = setTimeout(function () {
      history.replaceState(null, '', location.pathname + '?' + new URLSearchParams(new FormData(form)).toString());
    }, 400);
  }

  form.addEventListener('input', function () { render(); keep(); });
  form.addEventListener('change', function () { render(); keep(); });
  form.addEventListener('submit', function (event) { event.preventDefault(); });
  document.getElementById('sign-print').addEventListener('click', function () { fit(); window.print(); });
  window.addEventListener('resize', scale);
  window.addEventListener('beforeprint', fit);
  render();
  // the sizes are only right once the fonts are there
  if (document.fonts && document.fonts.ready) {
    document.fonts.load('180pt "Jersey 10"');
    document.fonts.load('72pt "Hack"');
    document.fonts.load('bold 72pt "Hack"');
    document.fonts.ready.then(fit);
  }
  window.addEventListener('load', fit);
})();
