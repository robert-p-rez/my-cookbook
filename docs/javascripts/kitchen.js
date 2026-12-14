// Enhance just the current recipe. The Markdown stays readable without scripts.
(() => {
  const article = document.querySelector('article.md-content__inner');
  if (!article || !/\/recipes\/[^/]+\/[^/]+\/$/.test(location.pathname)) return;
  const ingredients = article.querySelector('h2[id^="ingredients"]');
  if (!ingredients) return;

  const actions = document.createElement('nav');
  actions.className = 'cb-recipe-shortcuts';
  actions.setAttribute('aria-label', 'Recipe shortcuts');
  const method = article.querySelector('h2#instructions, h2#directions, h2#method');
  for (const [section, name] of [[ingredients, 'Ingredients'], [method, 'Method']]) {
    if (!section) continue;
    const link = document.createElement('a');
    link.href = '#' + section.id;
    link.textContent = name;
    actions.append(link);
  }
  const print = document.createElement('button');
  print.type = 'button';
  print.textContent = 'Print recipe';
  print.addEventListener('click', () => window.print());
  actions.append(print);
  article.querySelector('h1')?.after(actions);

  const items = [];
  for (let block = ingredients.nextElementSibling; block && !block.matches('h1,h2'); block = block.nextElementSibling) {
    if (block.matches('ul,ol')) {
      items.push(...Array.from(block.querySelectorAll('li')).filter(li => !li.querySelector('ul,ol,a,input,button')));
    }
  }
  if (!items.length) return;

  const key = 'cookbook:ingredients:' + location.pathname;
  let saved = new Set();
  try {
    const data = JSON.parse(sessionStorage.getItem(key));
    if (Array.isArray(data)) saved = new Set(data);
  } catch { /* Storage can be disabled on a shared tablet. */ }

  const tools = document.createElement('div');
  tools.className = 'cb-check-tools';
  const progress = document.createElement('span');
  progress.setAttribute('role', 'status');
  const reset = document.createElement('button');
  reset.type = 'button';
  reset.textContent = 'Reset checklist';
  tools.append(progress, reset);
  ingredients.after(tools);

  const occurrences = new Map();
  const checks = items.map(li => {
    const text = li.textContent.trim();
    const occurrence = occurrences.get(text) || 0;
    occurrences.set(text, occurrence + 1);
    const id = JSON.stringify([text, occurrence]);
    const label = document.createElement('label');
    label.className = 'cb-ingredient';
    const words = document.createElement('span');
    words.append(...li.childNodes);
    const check = document.createElement('input');
    check.type = 'checkbox';
    check.checked = saved.has(id);
    check.addEventListener('change', () => update(true));
    label.append(check, words);
    li.append(label);
    li.classList.add('cb-check-item');
    return {check, id};
  });

  function update(persist) {
    const selected = checks.filter(({check}) => check.checked).map(({id}) => id);
    progress.textContent = `${selected.length} of ${checks.length} checked`;
    reset.disabled = !selected.length;
    if (persist) {
      try {
        if (selected.length) sessionStorage.setItem(key, JSON.stringify(selected));
        else sessionStorage.removeItem(key);
      } catch { /* Checking off ingredients still works without persistence. */ }
    }
  }
  reset.addEventListener('click', () => {
    checks.forEach(({check}) => { check.checked = false; });
    checks[0].check.focus();
    update(true);
  });
  update(false);
})();
