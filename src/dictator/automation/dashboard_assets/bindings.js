(() => {
  const mount = document.getElementById('mount');
  let source = '', filter = '', template = document.createElement('template');
  const expanded = new Set();
  let worker = null, watchdog = 0;
  function stopWorker() {
    clearTimeout(watchdog);
    if (worker) worker.terminate();
    worker = null;
  }
  function search() {
    const needle = filter.trim().toLocaleLowerCase();
    mount.querySelectorAll('[data-search-item]').forEach(card => {
      card.hidden = !!needle && !card.textContent.toLocaleLowerCase().includes(needle);
    });
  }
  mount.addEventListener('input', e => {
    if (e.target.matches('[data-search]')) { filter = e.target.value; search(); }
  });
  const detailKey = el => (el.closest('[data-owner]')?.dataset.owner || '') + '/' + (el.dataset.key || '');
  window.renderDashboard = (html, data, palette) => {
    stopWorker();
    const parsed = document.createElement('template');
    parsed.innerHTML = html;
    const transform = parsed.content.querySelector('script[type="application/dictator-transform"]');
    if (!transform) { draw(html, data, palette); return; }
    const code = transform.textContent;
    transform.remove();
    const markup = parsed.innerHTML;
    const runner = `"use strict";\n${code}\nself.onmessage = e => {
      try { self.postMessage({data:transform(e.data)}); }
      catch (err) { self.postMessage({error:String(err.message || err)}); }
    };`;
    const url = URL.createObjectURL(new Blob([runner], {type:'text/javascript'}));
    function fail(reason) {
      stopWorker();
      mount.textContent = data.labels.transformError + ' · ' + reason;
    }
    try {
      worker = new Worker(url);
      worker.onmessage = e => {
        stopWorker();
        if (e.data.error || !e.data.data || typeof e.data.data !== 'object') {
          fail(e.data.error || 'transform(data)'); return;
        }
        draw(markup, {...e.data.data, labels:data.labels}, palette);
      };
      worker.onerror = e => fail(e.message || 'JavaScript');
      watchdog = setTimeout(() => fail(data.labels.timeout), 1600);
      worker.postMessage(data);
    } catch (e) { fail(e.message); }
    finally { URL.revokeObjectURL(url); }
  };
  function draw(html, data, palette) {
    const top = window.scrollY;
    const searching = document.activeElement?.matches('[data-search]');
    if (source !== html) {
      template = document.createElement('template');
      template.innerHTML = html;
      source = html;
    }
    mount.querySelectorAll('details[data-key]').forEach(e => {
      if (e.open) expanded.add(detailKey(e)); else expanded.delete(detailKey(e));
    });
    for (const [key, value] of Object.entries(palette)) document.documentElement.style.setProperty('--' + key, value);
    const fragment = template.content.cloneNode(true);
    let budget = 18000;
    function field(path, ctx) {
      let current = path.startsWith('labels.') ? data : ctx;
      for (const part of path.split('.')) {
        if (!current || !Object.hasOwn(current, part)) return undefined;
        current = current[part];
      }
      return current;
    }
    const present = value => Array.isArray(value) ? value.length > 0 : Boolean(value);
    function bind(parent, ctx) {
      for (const el of Array.from(parent.children)) {
        if (--budget < 0) throw new Error(data.labels.tooLarge);
        const a = el.dataset;
        if (('if' in a && !present(field(a.if, ctx))) || ('unless' in a && present(field(a.unless, ctx)))) {
          el.remove(); continue;
        }
        if (el.tagName === 'TEMPLATE') {
          const values = 'each' in a ? field(a.each, ctx) : [ctx];
          if (Array.isArray(values)) {
            for (const value of values) {
              const chunk = el.content.cloneNode(true);
              if (value.key) for (const node of chunk.children) node.dataset.owner = value.key;
              bind(chunk, value);
              el.before(chunk);
            }
          }
          el.remove();
          continue;
        }
        if ('state' in a) el.dataset.value = String(field(a.state, ctx) ?? '');
        if ('placeholder' in a) el.setAttribute('placeholder', String(field(a.placeholder, ctx) ?? ''));
        if ('number' in a && ['PROGRESS','METER'].includes(el.tagName)) el.value = Number(field(a.number, ctx)) || 0;
        if ('src' in a && el.tagName === 'IMG') {
          const uri = field(a.src, ctx);
          if (typeof uri === 'string' && /^data:image\/(?:png|jpeg);base64,/.test(uri)) el.src = uri;
          else el.removeAttribute('src');
        }
        if ('text' in a) el.textContent = String(field(a.text, ctx) ?? '');
        else bind(el, ctx);
      }
    }
    try { bind(fragment, data); }
    catch (error) { mount.textContent = String(error.message); return; }
    mount.replaceChildren(fragment);
    mount.querySelectorAll('details[data-key]').forEach(el => { if (expanded.has(detailKey(el))) el.open = true; });
    const box = mount.querySelector('[data-search]');
    if (box) { box.value = filter; if (searching) box.focus({preventScroll:true}); }
    search(); window.scrollTo(0, top);
  };
})();
