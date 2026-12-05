// Swiping pages, on the detail view between crates and in the list between its pages:
// left to the next one, right to the previous one; the arrow keys do the same.
// `nav` holds the links to go to: a[rel=prev] and a[rel=next], either may be missing.
function initSwipePaging(nav) {
  if (!nav) return;
  var start = null;
  var DISTANCE = 70, DURATION = 700;
  function target(dx) { return nav.querySelector(dx < 0 ? 'a[rel=next]' : 'a[rel=prev]'); }
  // A glow at the edge the neighbouring crate comes from shows that the swipe is being picked up;
  // it gets its colour from the theme and is at full strength once letting go would change the page.
  // At the first and the last one there is nothing to come: the glow is red there.
  var glow = {};
  ['prev', 'next'].forEach(function (side) {
    glow[side] = document.body.appendChild(document.createElement('div'));
    glow[side].className = 'swipe-glow ' + side;
  });
  function showGlow(dx, strength) {
    var side = dx < 0 ? 'next' : 'prev';
    glow[side].classList.toggle('blocked', !target(dx));
    glow[side].style.opacity = strength;
    glow[side].classList.toggle('armed', strength >= 1);
    glow[side === 'next' ? 'prev' : 'next'].style.opacity = 0;
  }
  function hideGlow() { glow.prev.style.opacity = glow.next.style.opacity = 0; }
  function scrollsSideways(node) {
    for (; node && node !== document.body; node = node.parentElement) {
      if (node.scrollWidth > node.clientWidth + 1 && /auto|scroll/.test(getComputedStyle(node).overflowX)) return true;
    }
    return false;
  }
  document.addEventListener('touchstart', function (event) {
    start = null;
    if (event.touches.length !== 1) return;
    // not in input fields (placing the cursor, sliders) and not in areas that scroll sideways
    if (event.target.closest('input, textarea, select, [contenteditable]') || scrollsSideways(event.target)) return;
    start = {x: event.touches[0].clientX, y: event.touches[0].clientY, at: Date.now()};
  }, {passive: true});
  document.addEventListener('touchmove', function (event) {
    if (!start) return;
    var dx = event.touches[0].clientX - start.x, dy = event.touches[0].clientY - start.y;
    var sideways = Math.abs(dx) > 12 && Math.abs(dx) >= 2.5 * Math.abs(dy);
    if (!sideways || Date.now() - start.at >= DURATION) return hideGlow();
    showGlow(dx, Math.min(Math.abs(dx) / DISTANCE, 1));
  }, {passive: true});
  document.addEventListener('touchcancel', function () { start = null; hideGlow(); }, {passive: true});
  document.addEventListener('touchend', function (event) {
    if (!start || event.touches.length) return;
    var touch = event.changedTouches[0], dx = touch.clientX - start.x, dy = touch.clientY - start.y;
    var quick = Date.now() - start.at < DURATION;
    start = null;
    // clearly horizontal, quick, and not while selecting text
    var link = target(dx);
    if (!link || !quick || Math.abs(dx) < DISTANCE || Math.abs(dx) < 2.5 * Math.abs(dy) || String(window.getSelection())) return hideGlow();
    // the glow stays until the next page is there
    showGlow(dx, 1);
    location.href = link.href;
  }, {passive: true});
  // coming back with the browser's "back" restores the page as it was left: without the glow
  window.addEventListener('pageshow', hideGlow);
  // Arrow keys left/right page as well – not in input fields and not with Ctrl/Alt/Shift/Meta.
  document.addEventListener('keydown', function (event) {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    if (event.defaultPrevented || event.ctrlKey || event.altKey || event.shiftKey || event.metaKey) return;
    if (event.target.closest('input, textarea, select, [contenteditable]')) return;
    var link = nav.querySelector(event.key === 'ArrowRight' ? 'a[rel=next]' : 'a[rel=prev]');
    if (link) location.href = link.href;
  });
}
