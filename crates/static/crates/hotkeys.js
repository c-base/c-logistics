// Hotkeys: pressing a single key does what clicking the element with that key in
// data-hotkey does, e.g. <a data-hotkey="e" …>Bearbeiten</a>.
// Not while typing in a field and not together with Ctrl/Alt/Meta.
(function () {
  'use strict';
  document.addEventListener('keydown', function (event) {
    if (event.defaultPrevented || event.repeat || event.ctrlKey || event.altKey || event.metaKey) return;
    if (event.key.length !== 1) return;
    var target = event.target;
    if (target.closest && target.closest('input, textarea, select, [contenteditable]')) return;
    var key = event.key.toLowerCase();
    var match = Array.prototype.filter.call(document.querySelectorAll('[data-hotkey]'), function (element) {
      // only what is visible and usable right now
      return element.dataset.hotkey.toLowerCase() === key && !element.disabled && element.getClientRects().length;
    })[0];
    if (!match) return;
    event.preventDefault();
    match.click();
  });
})();
