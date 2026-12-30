/** What the desktop window's drag regions swallow, run in the page. Electron adds (drag) and subtracts (no-drag) app-region
 *  boxes in tree order and ignores z-index, so at each point the last box wins; a click there never reaches the page.
 *  Returns the elements that are on top of a drag region without belonging to it, and the clickable ones inside it;
 *  `within` limits this to elements inside that selector. */
export function swallowedByDragRegion(within = '*') {
  const region = el => getComputedStyle(el).getPropertyValue('-webkit-app-region');
  const boxes = [...document.querySelectorAll('*')]
    .filter(el => ['drag', 'no-drag'].includes(region(el)) && getComputedStyle(el).visibility === 'visible')
    .map(el => ({ el, drag: region(el) === 'drag', rect: el.getBoundingClientRect() }));
  const bottom = Math.min(innerHeight, 160);
  const found = new Set();
  for (let y = 1; y < bottom; y += 3) for (let x = 1; x < innerWidth; x += 5) {
    const box = boxes.findLast(({ rect }) => x >= rect.left && x < rect.right && y >= rect.top && y < rect.bottom);
    const top = document.elementFromPoint(x, y);
    // Pressing the dimmed backdrop of a dialog or drawer there moves the window, as the title row does.
    if (!box?.drag || !top?.closest(within) || top.matches('.ant-modal-wrap,.ant-modal-mask,.ant-drawer-mask,.ant-image-preview-mask') || top.contains(box.el)) continue;
    if (box.el.contains(top) && getComputedStyle(top).cursor !== 'pointer') continue;
    const named = top.closest('[class]:not(svg):not(svg *)') || top;
    found.add(`${named.className || named.tagName} < ${box.el.className || box.el.id}`);
  }
  return [...found];
}
