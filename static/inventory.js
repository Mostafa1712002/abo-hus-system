(() => {
  const rows = [...document.querySelectorAll('#series tbody tr')];
  const buttons = [...document.querySelectorAll('.states button')];
  const search = document.getElementById('q');
  const plain = (s) => s.toLowerCase().normalize('NFD').replace(/[\u064B-\u065F\u0670\u0640\u0300-\u036f]/g, '')
    .replace(/[أإآٱ]/g, 'ا').replace(/ى/g, 'ي').replace(/ة/g, 'ه').replace(/\s+/g, ' ').trim();
  const names = new Map(rows.map((r) => [r, plain(r.querySelector('a').textContent)]));
  let state = '';

  function apply() {
    const words = plain(search.value).split(' ');
    let shown = 0;
    for (const r of rows) {
      const ok = (!state || r.dataset.has.split(' ').includes(state)) && words.every((w) => names.get(r).includes(w));
      r.hidden = !ok;
      shown += ok;
    }
    document.getElementById('series').dataset.state = state;
    document.getElementById('series').hidden = !shown;
    document.getElementById('nothing').hidden = shown > 0;
    document.getElementById('shown').textContent = shown;
    for (const b of buttons) b.setAttribute('aria-pressed', b.dataset.state === state);
  }
  function choose(value) {
    state = buttons.some((b) => b.dataset.state === value) ? value : '';
    apply();
  }
  for (const b of buttons) {
    b.addEventListener('click', () => {
      choose(b.dataset.state);
      history.replaceState(null, '', state ? `?state=${state}` : location.pathname);
    });
  }
  search.addEventListener('input', apply);
  choose(new URLSearchParams(location.search).get('state') || '');
})();
