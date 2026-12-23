// Improves the pages; every button and link works without it.
(() => {
  // --- Forms: no double click, and the page stays where it was
  const spot = `scroll:${location.pathname}`;
  document.addEventListener('submit', (e) => {
    const form = e.target;
    if (e.defaultPrevented || form.method !== 'post') return;
    sessionStorage.setItem(spot, scrollY);
    setTimeout(() => {            // after the browser has read the pressed button's value
      for (const b of form.querySelectorAll('button')) b.disabled = true;
      const pressed = e.submitter;
      if (pressed) pressed.setAttribute('aria-busy', 'true');
      if (pressed && form.dataset.busy) pressed.textContent = form.dataset.busy;
    });
  });
  addEventListener('pageshow', (e) => {
    if (e.persisted) location.reload();
  });
  const saved = sessionStorage.getItem(spot);
  sessionStorage.removeItem(spot);
  if (saved !== null && !location.hash) scrollTo(0, Number(saved));

  // --- One player for the whole page
  const box = document.getElementById('player');
  if (box) {
    const video = box.querySelector('video');
    document.addEventListener('click', (e) => {
      const link = e.target.closest('a[data-play]');
      if (!link || e.ctrlKey || e.metaKey || e.shiftKey) return;
      e.preventDefault();
      box.querySelector('h2').textContent = link.dataset.play;
      box.classList.toggle('audio', 'audio' in link.dataset);
      video.src = link.href;
      box.showModal();
      video.play().catch(() => {});
    });
    box.addEventListener('click', (e) => { if (e.target === box) box.close(); });
    box.addEventListener('close', () => {
      video.pause();
      video.removeAttribute('src');
      video.load();
    });
  }
  for (const img of document.querySelectorAll('.poster img')) {
    const broken = () => img.closest('.poster').classList.add('no-picture');
    if (img.complete && !img.naturalWidth && img.src && img.loading !== 'lazy') broken();
    img.addEventListener('error', broken);
  }

  // --- Log lines
  const log = document.getElementById('log');
  if (log) {
    log.scrollTop = log.scrollHeight;
    setInterval(async () => {
      if (document.hidden) return;
      const reply = await fetch(log.dataset.from).catch(() => null);
      if (!reply?.ok) return;
      const end = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
      log.innerHTML = await reply.text();
      if (end) log.scrollTop = log.scrollHeight;
    }, 10000);
  }

  // --- Downloads from Google Drive
  const jobs = document.getElementById('jobs');
  if (jobs) {
    const names = { queued: 'في الانتظار', downloading: 'يُحمَّل', done: 'تم', error: 'فشل' };
    let before = 0;
    const el = (tag, cls, text) => Object.assign(document.createElement(tag), { className: cls, textContent: text });
    const show = async () => {
      const reply = await fetch('/media/jobs', { headers: { accept: 'application/json' } }).catch(() => null);
      if (!reply?.ok) return;
      const list = (await reply.json()).jobs;
      jobs.hidden = !list.length;
      jobs.querySelector('ul').replaceChildren(...list.map((j) => {
        const row = document.createElement('li');
        const text = document.createElement('div');
        text.append(el('bdi', 'title', j.name || ''));
        if (j.status === 'error' && j.message) text.append(el('span', 'bad', j.message));
        else text.append(el('span', 'sub', [j.folder, j.status === 'done' && j.size_mb ? `${j.size_mb} MB` : ''].filter(Boolean).join(' · ')));
        row.append(text, el('span', 'tag', names[j.status] || j.status));
        return row;
      }));
      const active = list.filter((j) => j.status === 'queued' || j.status === 'downloading').length;
      if (before && !active) location.reload();      // the new file joins the list
      before = active;
    };
    show();
    setInterval(show, 4000);
  }
})();
