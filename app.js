// Aivela landing page. All examples are local, simulated interactions.
(function () {
  'use strict';
  const doc = document.documentElement;
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const $ = selector => document.querySelector(selector);
  const site = $('.site');
  const menu = $('#nav-toggle');
  const theme = $('#theme-toggle');
  const pause = $('.motion');
  let paused = false;

  function toggleMenu(open) {
    site.classList.toggle('open', open);
    menu.setAttribute('aria-expanded', String(open));
  }
  menu.onclick = event => {
    const open = !site.classList.contains('open');
    toggleMenu(open);
    if (open && event.detail === 0) $('#site-nav a').focus();
  };
  document.addEventListener('click', event => {
    if (event.target !== menu && !menu.contains(event.target)) toggleMenu(false);
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && site.classList.contains('open')) {
      toggleMenu(false);
      menu.focus();
    }
  });
  site.addEventListener('focusout', event => {
    if (!site.contains(event.relatedTarget)) toggleMenu(false);
  });

  // Keep the old deep links usable, including those that point inside disclosures.
  function visitHash() {
    const id = location.hash.slice(1);
    const target = document.getElementById(id);
    if (!target) return;
    const detail = id === 'cases' ? target.querySelector('details') : target.closest('details');
    if (detail) {
      detail.open = true;
      if (target !== detail && id !== 'cases') target.scrollIntoView();
    }
  }
  window.addEventListener('hashchange', visitHash);
  $('#site-nav a[href="#cases"]').onclick = () => $('#cases details').open = true;
  visitHash();

  const steps = [...document.querySelectorAll('.step')];
  const note = $('#note');
  const word = $('mark');
  const status = $('.readback span');
  let manual = false;
  function showNote(index) {
    if (Number(note.dataset.step) === index) return;
    note.dataset.step = index;
    steps.forEach((el, i) => el.setAttribute('aria-pressed', String(i === index)));
    word.textContent = index ? word.dataset.new : word.dataset.old;
    status.textContent = steps[index].dataset.status;
    if (!motion.matches && status.animate) {
      status.animate([{opacity:0, transform:'translateY(5px)'},{opacity:1, transform:'none'}], {duration:320});
    }
  }
  steps.forEach((el, i) => el.onclick = () => {
    manual = true;
    status.setAttribute('aria-live', 'polite');
    showNote(i);
  });

  if ('IntersectionObserver' in window) {
    const reveal = new IntersectionObserver(items => {
      for (const item of items) if (item.isIntersecting) {
        item.target.classList.add('seen');
        reveal.unobserve(item.target);
      }
    }, {rootMargin:'0px 0px -5% 0px'});
    document.querySelectorAll('.reveal').forEach(el => {
      el.classList.add('ready');
      reveal.observe(el);
    });
  }

  const canvas = $('.wave');
  const ctx = canvas.getContext('2d');
  const film = $('.film-view');
  const hero = $('.hero');
  const clip = (x, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, x));
  let heroVisible = true;
  let scrollPending = false;
  function scrollEffects() {
    scrollPending = false;
    site.classList.toggle('scrolled', scrollY > 18);
    const h = innerHeight;
    const rect = note.getBoundingClientRect();
    const video = film.getBoundingClientRect();
    const newVisible = hero.getBoundingClientRect().bottom > 0;
    if (newVisible !== heroVisible) {
      heroVisible = newVisible;
      schedule();
    }
    if (motion.matches) {
      canvas.style.transform = film.style.transform = '';
      return;
    }
    if (heroVisible) canvas.style.transform = 'translateY(' + Math.max(0, scrollY) * .2 + 'px)';
    // The user can select any stage to take over from the scroll position.
    if (!manual && rect.bottom > 0 && rect.top < h) {
      const middle = rect.top + rect.height / 2;
      showNote(middle > h * .49 ? 0 : middle > h * .29 ? 1 : 2);
    }
    const scale = .91 + .09 * clip((h - video.top) / (h * .72));
    film.style.transform = 'scale(' + scale + ')';
  }
  function queueScroll() {
    if (!scrollPending) {
      requestAnimationFrame(scrollEffects);
      scrollPending = true;
    }
  }
  addEventListener('scroll', queueScroll, {passive:true});
  addEventListener('resize', queueScroll);

  // Draw the hero in normalized coordinates. Adjacent threads share a curve,
  // with changing distance between threads defining the bright folds.
  let w, h, ratio, stars, paint, last = 0, clock = 0, frame = 0;
  function resize() {
    if (!ctx) return;
    w = canvas.clientWidth;
    h = canvas.clientHeight;
    ratio = Math.min(devicePixelRatio || 1, 2, Math.sqrt(3600000 / (w * h)));
    canvas.width = w * ratio;
    canvas.height = h * ratio;
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    let seed = 128;
    const random = () => (seed = seed * 16807 % 2147483647) / 2147483647;
    stars = Array.from({length: Math.round(w*h / 2500)}, () => [random(), random(), random(), random()]);
    paint = ctx.createLinearGradient(0,0,w,0);
    const dark = doc.dataset.theme === 'dark';
    const colors = dark ? ['#123cb6','#134ae6','#1852ff','#337bff','#6dbbff','#3d6eff','#867fff'] :
                          ['#a8c3ff','#81adff','#4884ff','#2c62ed','#638aea','#3945eb','#8d6ff3'];
    [0,.23,.45,.59,.72,.87,1].forEach((p,i) => paint.addColorStop(p, colors[i]));
    draw();
    schedule();
  }
  function draw() {
    const t = clock * .00046;
    const narrow = innerWidth <= 860;
    const dark = doc.dataset.theme === 'dark';
    ctx.clearRect(0,0,w,h);
    ctx.save();
    if (narrow) {
      ctx.translate(-.68*w, -.09*h);
      ctx.scale(1.7,1.06);
    }
    ctx.globalCompositeOperation = dark ? 'screen' : 'source-over';
    ctx.strokeStyle = paint;
    ctx.fillStyle = dark ? '#89baff' : '#4266da';
    for (const [x,y,r,a] of stars) {
      const q = x < .46 && y < .68 ? .1 : 1;
      ctx.globalAlpha = (.42+.28*Math.cos(2*t+37*a))*q;
      ctx.fillRect(w*x, h*y+Math.sin(t+40*a)*7, .32+1.18*r, .32+1.18*r);
    }
    const a = Math.sin(t)*.046, b = Math.cos(.8*t)*.039;
    const density = narrow ? 82 : 128;
    for (let i = 0; i <= density; i++) {
      const p = i / density, q = Math.sin(p*Math.PI);
      const v = p*p, k = Math.cos(4*p+t)*.04;
      ctx.globalAlpha = (.19+.29*q+.25*v) * (dark ? 1 : .72);
      ctx.lineWidth = narrow ? .65 : .78;
      ctx.beginPath();
      ctx.moveTo(-.05*w, (.75 + .16*p + k)*h);
      const x = .51+.05*p, y = .69+.09*p+k;
      const slope = .185+.16*p-a;
      ctx.bezierCurveTo(.16*w,(.96-.16*p+a)*h,(x-.133)*w,(y+slope)*h,x*w,y*h);
      ctx.bezierCurveTo((x+.17)*w,(y-slope*1.28)*h, (.72+.14*p)*w,(-.13+1.04*v+b)*h, 1.06*w,(.56-.49*p+k)*h);
      ctx.stroke();
      ctx.globalAlpha = (.12+.3*p+.14*q) * (dark ? 1 : .76);
      ctx.beginPath();
      ctx.moveTo(-.04*w,(.74+.26*p)*h);
      const y2 = .71-.084*v+a, rise = .08+.16*p;
      ctx.bezierCurveTo(.18*w,(.87-.01*p+b)*h,.44*w,(y2+rise)*h,.58*w,y2*h);
      ctx.bezierCurveTo(.72*w,(y2-rise)*h,.78*w,(.79+.47*v+b)*h,1.09*w,(.27-.23*q+.19*p+a)*h);
      ctx.stroke();
    }
    ctx.restore();
  }
  function schedule() {
    if (ctx && !frame && heroVisible && !paused && !motion.matches && !document.hidden) {
      frame = requestAnimationFrame(animate);
    }
  }
  function animate(now) {
    frame = 0;
    if (!heroVisible || paused || motion.matches || document.hidden) return;
    if (now - last >= 32) {
      clock += Math.min(now-last,60);
      last = now;
      draw();
    }
    schedule();
  }
  if ('ResizeObserver' in window) new ResizeObserver(resize).observe(canvas);
  else addEventListener('resize', resize);
  scrollEffects();
  resize();
  document.addEventListener('visibilitychange', schedule);
  motion.addEventListener('change', () => { queueScroll(); schedule(); });
  pause.onclick = () => {
    paused = !paused;
    pause.classList.toggle('paused', paused);
    pause.setAttribute('aria-label', paused ? pause.dataset.play : pause.dataset.pause);
    schedule();
  };
  theme.setAttribute('aria-pressed', String(doc.dataset.theme === 'dark'));
  theme.onclick = () => {
    const next = doc.dataset.theme === 'dark' ? 'light' : 'dark';
    doc.dataset.theme = next;
    theme.setAttribute('aria-pressed', String(next === 'dark'));
    try { localStorage.setItem('aivela-theme', next); } catch {}
    resize();
  };

  // The walkthroughs are optional. Only run their timers while in view.
  function exampleTabs(kind, interval, control) {
    const tabs = [...document.querySelectorAll('[data-' + kind + '-tab]')];
    const panels = tabs.map(tab => document.getElementById(tab.getAttribute('aria-controls')));
    const host = tabs[0].closest('details');
    const cases = kind === 'case';
    const info = document.querySelectorAll('[data-info-step]');
    let active = 0;
    let visible = false;
    let playing = false;
    let timer;
    function select(i) {
      active = i;
      tabs.forEach((tab, j) => {
        tab.tabIndex = i === j ? 0 : -1;
        tab.setAttribute('aria-selected', String(i === j));
        panels[j].hidden = i !== j;
        panels[j].classList.toggle('active', i === j);
        if (!cases) info[j].classList.toggle('active', i === j);
      });
    }
    function sync() {
      clearInterval(timer);
      if (cases) {
        control.textContent = playing ? control.dataset.pause : control.dataset.play;
        control.setAttribute('aria-pressed', String(playing));
      }
      if (!playing || !visible || !host.open || document.hidden) return;
      timer = setInterval(() => {
        if (cases) {
          const panel = panels[active];
          const current = panel.querySelector('.active.frame');
          activateFrame(current.nextElementSibling || panel.querySelector('.frame'));
        } else {
          select((active + 1) % tabs.length);
          if (active === tabs.length - 1) stop();
        }
      }, interval);
    }
    function stop() {
      playing = false;
      sync();
    }
    function activateFrame(frame) {
      frame.parentElement.querySelectorAll('.frame').forEach(item => {
        item.classList.toggle('active', item === frame);
        item.setAttribute('aria-pressed', String(item === frame));
      });
    }
    tabs.forEach((tab, i) => {
      tab.onclick = () => { stop(); select(i); };
      tab.onkeydown = event => {
        const next = {ArrowLeft:i-1, ArrowRight:i+1, Home:0, End:tabs.length-1}[event.key];
        if (typeof next !== 'number') return;
        event.preventDefault();
        stop();
        select((next + tabs.length) % tabs.length);
        tabs[active].focus();
      };
    });
    host.querySelectorAll('.frame').forEach(frame => {
      frame.onclick = () => { stop(); activateFrame(frame); };
    });
    control.onclick = () => {
      if (!cases) select(0);
      playing = !cases || !playing;
      sync();
    };
    host.addEventListener('toggle', () => host.open ? sync() : stop());
    if ('IntersectionObserver' in window) {
      new IntersectionObserver(([entry]) => {
        visible = entry.isIntersecting;
        sync();
      }).observe(host);
    } else visible = true;
    document.addEventListener('visibilitychange', sync);
    select(0);
    sync();
  }
  exampleTabs('case', 3200, $('#cases-play'));
  exampleTabs('step', 2800, $('#struct-replay'));

  // Reorder the existing nodes, preserving the identity of the selected row.
  const list = $('#demo-list');
  const rows = [...list.children];
  const target = list.querySelector('.hit');
  const message = $('#demo-note');
  const labels = $('#reorder-demo').dataset;
  let reversed = false;
  let checking;
  $('#demo-shuffle').onclick = () => {
    clearTimeout(checking);
    reversed = !reversed;
    target.classList.remove('hit');
    list.replaceChildren(...(reversed ? [...rows].reverse() : rows));
    message.textContent = labels.notePending;
    checking = setTimeout(() => {
      target.classList.add('hit');
      message.textContent = reversed ? labels.noteShuffled : labels.noteRestored;
    }, motion.matches ? 0 : 340);
  };
  $('#demo-same-name').onclick = () => {
    clearTimeout(checking);
    reversed = false;
    const duplicate = target.cloneNode(true);
    duplicate.classList.add('hit');
    duplicate.dataset.id = '—';
    duplicate.querySelector('.dl-id').textContent = '—';
    list.replaceChildren(duplicate, duplicate.cloneNode(true));
    message.textContent = labels.noteDup;
  };
})();
