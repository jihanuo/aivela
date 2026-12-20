// Aivela landing page: scroll reveals and the "keep your place" demo.
(function () {
  document.documentElement.classList.add('js');

  // Reveal-on-scroll, only when the browser supports it and motion is allowed.
  if ('IntersectionObserver' in window && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) {
          entry.target.classList.add('in');
          io.unobserve(entry.target);
        }
      });
    }, { rootMargin: '0px 0px -8% 0px', threshold: 0.08 });
    document.querySelectorAll('.reveal').forEach(function (el) { io.observe(el); });
  }

  // The reorder demo (illustration with sample data only).
  var listEl = document.getElementById('demo-list');
  var noteEl = document.getElementById('demo-note');
  if (!listEl || !noteEl) return;

  var asc = [
    { id: '01', name: '青竹' },
    { id: '02', name: '海棠' },
    { id: '03', name: '白露' },
    { id: '04', name: '云杉' },
    { id: '05', name: '晴川' }
  ];
  var desc = [
    { id: '05', name: '晴川' },
    { id: '04', name: '云杉' },
    { id: '03', name: '白露' },
    { id: '01', name: '青竹' },
    { id: '02', name: '海棠' }
  ];
  var target = { id: '02', name: '海棠' };
  var reversed = false;
  var stopped = false;

  function rowHtml(item, hit) {
    return '<div class="dl-row' + (hit ? ' hit' : '') + '">' +
      '<span class="dl-id">' + (item.id || '—') + '</span>' +
      '<span class="dl-name">' + item.name + '</span></div>';
  }

  function render(items, hitName) {
    listEl.innerHTML = items.map(function (it) {
      return rowHtml(it, hitName && it.id === target.id && it.name === target.name);
    }).join('');
  }

  function resetToAsc() {
    reversed = false;
    stopped = false;
    render(asc, true);
    noteEl.textContent = '目标：02 海棠。当前按编号升序排列。';
  }

  render(asc, true);
  noteEl.textContent = '目标：02 海棠。当前按编号升序排列。';

  var shuffleBtn = document.getElementById('demo-shuffle');
  if (shuffleBtn) {
    shuffleBtn.addEventListener('click', function () {
      stopped = false;
      // The old marker disappears first, then re-appears at the new position.
      listEl.querySelectorAll('.hit').forEach(function (el) { el.classList.remove('hit'); });
      noteEl.textContent = '正在重新确认项目名称和编号……';
      reversed = !reversed;
      window.setTimeout(function () {
        render(reversed ? desc : asc, true);
        noteEl.textContent = reversed
          ? '顺序变了：02 海棠现在在第五行。它核对名称和编号后落在同一记录上。'
          : '恢复升序：02 海棠回到第二行，仍是同一记录。';
      }, 320);
    });
  }

  var sameBtn = document.getElementById('demo-same-name');
  if (sameBtn) {
    sameBtn.addEventListener('click', function () {
      stopped = true;
      listEl.innerHTML =
        '<div class="dl-row"><span class="dl-id">—</span><span class="dl-name">海棠计划</span></div>' +
        '<div class="dl-row"><span class="dl-id">—</span><span class="dl-name">海棠计划</span></div>';
      noteEl.textContent = '两个同名项都缺少稳定编号：本次操作已停止，等待你选择。';
    });
  }
})();
