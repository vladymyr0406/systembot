'use strict';
/* ---------- Сценарии из блоков (пазл как в Scratch) ---------- */
const BLK = {
  ask:      { name: 'Спросить', icon: '❓', color: '#7c5cf0', hint: 'Окно с вопросами. Только первым блоком.' },
  if:       { name: 'Если', icon: '🔀', color: '#d9822b', hint: 'Разветвление по ответу или роли' },
  password: { name: 'Пароль', icon: '🔑', color: '#c9a21d', hint: 'Верный пароль — одни блоки, неверный — другие' },
  approval: { name: 'На одобрение', icon: '📨', color: '#e0553d', hint: 'Старшие жмут «Одобрить / Отклонить»' },
  give_role:{ name: 'Выдать роль', icon: '🎭', color: '#2f9e5b', hint: '' },
  take_role:{ name: 'Снять роль', icon: '🚫', color: '#2f9e5b', hint: '' },
  reply:    { name: 'Ответить человеку', icon: '💬', color: '#2f7de1', hint: 'Видно только ему' },
  message:  { name: 'Написать в канал', icon: '📢', color: '#2f7de1', hint: '' },
  audit:    { name: 'Кадровый аудит', icon: '🔎', color: '#12948a', hint: 'Запись-карточка в канал аудита' },
  dm:       { name: 'Личное сообщение', icon: '✉️', color: '#2f7de1', hint: '' },
  nick:     { name: 'Сменить ник', icon: '🏷️', color: '#6b7280', hint: '' },
  stop:     { name: 'Остановить', icon: '⛔', color: '#6b7280', hint: '' },
};
const PALETTE = [['Ввод', ['ask']], ['Логика', ['if', 'password', 'approval']], ['Роли', ['give_role', 'take_role']],
  ['Сообщения', ['reply', 'message', 'audit', 'dm']], ['Прочее', ['nick', 'stop']]];
const LANES = { then: '✅ То', else: '↪ Иначе', on_approve: '✅ После одобрения', on_deny: '❌ После отказа' };
const CONT = { if: ['then', 'else'], password: ['then', 'else'], approval: ['on_approve', 'on_deny'] };
const LANE_NAME = { password: { then: '✅ Пароль верный', else: '❌ Пароль неверный' } };
const uid = () => Math.random().toString(16).slice(2, 10);
const TR = { а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ё: 'e', ж: 'zh', з: 'z', и: 'i', й: 'y', к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r', с: 's', т: 't', у: 'u', ф: 'f', х: 'h', ц: 'c', ч: 'ch', ш: 'sh', щ: 'sch', ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya' };
const slug = s => String(s).toLowerCase().replace(/[а-яё]/g, c => TR[c] ?? '').replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '').slice(0, 20);

function mkBlock(t) {
  const b = { t, id: uid() };
  if (t === 'ask') Object.assign(b, { title: 'Заполните данные', fields: [{ key: 'fio', label: 'ФИО', style: 'short', options: '', required: true }] });
  if (t === 'reply' || t === 'dm') b.text = '';
  if (t === 'nick') b.text = '{name}';
  if (t === 'give_role' || t === 'take_role') b.role = '';
  if (t === 'message') Object.assign(b, { channel: '', text: '' });
  if (t === 'audit') Object.assign(b, { channel: '', title: 'Кадровый аудит', text: '**Сотрудник:** {reviewer}\n**Принял сотрудника:** {user}{on_role}\n**Согласно:** {link}\n**Дата:** {date}' });
  if (t === 'if') Object.assign(b, { cond: { kind: 'field_eq', field: '', value: '' }, then: [], else: [] });
  if (t === 'password') Object.assign(b, { field: '', pw_new: '', pw_count: 0, once: false, then: [], else: [] });
  if (t === 'approval') Object.assign(b, { channel: '', title: 'Запрос', roles: [], on_approve: [], on_deny: [] });
  return b;
}

const TEMPLATES = [
  { name: 'Пароль → роль', icon: '🔑', hint: 'Человек вводит пароль, при верном получает роль.', flow: () => ({ title: 'Пароль → роль', trigger: 'button', blocks: [
    { ...mkBlock('ask'), title: 'Введите пароль', fields: [{ key: 'pw', label: 'Пароль', style: 'short', options: '', required: true }] },
    { ...mkBlock('password'), field: 'pw', then: [mkBlock('give_role'), { ...mkBlock('reply'), text: 'Пароль верный, роль выдана {role}.' }], else: [{ ...mkBlock('reply'), text: 'Неверный пароль.' }] }] }) },
  { name: 'Запрос роли с одобрением и аудитом', icon: '📨', hint: 'Заявка → старшие одобряют → роли → запись в кадровый аудит.', flow: () => ({ title: 'Запрос роли', trigger: 'button', blocks: [
    { ...mkBlock('ask'), title: 'Запрос роли', fields: [{ key: 'fio', label: 'ФИО', style: 'short', options: '', required: true }, { key: 'static', label: 'Статик', style: 'short', options: '', required: true }] },
    { ...mkBlock('approval'), title: 'Запрос роли', on_approve: [mkBlock('give_role'), { ...mkBlock('reply'), text: 'Запрос одобрен, роль выдана.' }, mkBlock('audit')], on_deny: [{ ...mkBlock('reply'), text: 'Запрос отклонён.' }] }] }) },
  { name: 'Выбор: писать в кадровый или нет', icon: '🔀', hint: 'В окне есть вопрос «Да/Нет»; запись в аудит делается только при «Да».', flow: () => ({ title: 'Роль с выбором аудита', trigger: 'button', blocks: [
    { ...mkBlock('ask'), title: 'Запрос роли', fields: [{ key: 'fio', label: 'ФИО', style: 'short', options: '', required: true }, { key: 'hr', label: 'Записать в кадровый аудит?', style: 'select', options: 'Да, Нет', required: true }] },
    { ...mkBlock('approval'), on_approve: [mkBlock('give_role'), { ...mkBlock('if'), cond: { kind: 'field_eq', field: 'hr', value: 'Да' }, then: [mkBlock('audit')], else: [] }], on_deny: [{ ...mkBlock('reply'), text: 'Запрос отклонён.' }] }] }) },
  { name: 'Сразу выдать роль', icon: '🎭', hint: 'Нажал кнопку — роль выдана (например «Гражданин»).', flow: () => ({ title: 'Выдать роль', trigger: 'button', blocks: [mkBlock('give_role'), { ...mkBlock('reply'), text: 'Готово, вам выдана роль {role}.' }] }) },
  { name: 'Встреча новичка', icon: '👋', hint: 'Когда человек зашёл на сервер — роль и личное сообщение.', flow: () => ({ title: 'Новичок', trigger: 'join', blocks: [mkBlock('give_role'), { ...mkBlock('dm'), text: 'Добро пожаловать, {name}!' }] }) },
];

/* ---------- список сценариев ---------- */
async function viewFlows(main) {
  const list = await api(G('/flows'));
  const keys = Object.keys(list);
  const create = async (flow, base) => {
    const key = `${slug(base) || 'flow'}_${uid().slice(0, 3)}`;
    try { await api(G(`/flows/${key}`), { method: 'PUT', body: flow }); location.hash = `#/flow/${key}`; } catch (e) { toast(e.message, true); }
  };
  main.append(
    h('h1', { class: 'title' }, '🧩 Сценарии из блоков'),
    h('p', { class: 'sub' }, 'Собирайте логику как в Scratch: перетащите блоки — «спросить», «пароль», «если», «на одобрение», «выдать роль», «написать в кадровый». Готовый сценарий запускается кнопкой в Discord.'),
    h('h3', { class: 'sec' }, 'Мои сценарии'),
    keys.length ? h('div', { class: 'tiles' }, keys.map(k => h('a', { class: 'tile', href: `#/flow/${k}` },
      h('b', {}, (list[k].enabled ? '' : '⏸ ') + list[k].title),
      h('small', {}, `${list[k].trigger === 'join' ? '👋 при входе' : '🖱 по кнопке'} · блоков: ${countBlocks(list[k].blocks)}`),
      list[k].warnings.length > 0 && h('small', { class: 'warnc' }, `⚠️ не заполнено: ${list[k].warnings.length}`))))
      : h('p', { class: 'hint' }, 'Пока нет ни одного. Начните с готового шаблона ниже или с пустого сценария.'),
    h('h3', { class: 'sec' }, 'Готовые шаблоны'),
    h('div', { class: 'tiles' }, TEMPLATES.map(t => h('button', { class: 'tile', onclick: () => create(t.flow(), t.name) },
      h('b', {}, `${t.icon} ${t.name}`), h('small', {}, t.hint)))),
    h('div', { style: 'margin-top:16px' }, h('button', { class: 'btn', onclick: () => create({ title: 'Новый сценарий', trigger: 'button', blocks: [] }, 'flow') }, '+ Пустой сценарий')));
}
const countBlocks = bl => (bl || []).reduce((n, b) => n + 1 + ['then', 'else', 'on_approve', 'on_deny'].reduce((m, k) => m + countBlocks(b[k]), 0), 0);

/* ---------- редактор ---------- */
async function viewFlowEditor(main, key) {
  const all = await api(G('/flows'));
  let flow = all[key];
  if (!flow) { main.append(h('p', { class: 'sub' }, 'Сценарий не найден. '), h('a', { href: '#/flows' }, 'К списку')); return; }
  let dirty = false, prev = null, drag = null, hist = [];
  const mark = () => { dirty = true; S.dirty = true; saveBtn.classList.add('pri'); saveBtn.textContent = 'Сохранить *'; };

  /* --- поля --- */
  const bind = (el, obj, k, ev = 'input') => { el.addEventListener(ev, () => { obj[k] = el.type === 'checkbox' ? el.checked : el.value; mark(); }); return el; };
  const txt = (obj, k, ph, rows) => bind(rows ? h('textarea', { rows, placeholder: ph || '' }, obj[k] || '') : h('input', { type: 'text', value: obj[k] || '', placeholder: ph || '' }), obj, k);
  const roleSel = (obj, k) => {
    const s = h('select', {}, h('option', { value: '' }, '— выберите роль —'), S.meta.roles.map(r => h('option', { value: r.id }, '@ ' + r.name)));
    if (obj[k] && ![...s.options].some(o => o.value === obj[k])) s.append(h('option', { value: obj[k] }, `(удалённая роль)`));
    s.value = obj[k] || ''; return bind(s, obj, k, 'change');
  };
  const chanSel = (obj, k) => bind(Object.assign(chanOptions(obj[k] || ''), {}), obj, k, 'change');
  const rolesChips = (obj, k) => {
    const wrap = h('div', { class: 'chips' });
    const draw = () => {
      wrap.replaceChildren(...(obj[k] || []).map(id => { const r = S.meta.roles.find(x => x.id === id); return h('span', { class: 'chip2' }, '@ ' + (r ? r.name : id), h('button', { title: 'Убрать', onclick: () => { obj[k] = obj[k].filter(x => x !== id); mark(); draw(); } }, '✕')); }),
        (() => { const s = h('select', {}, h('option', { value: '' }, '+ добавить роль'), S.meta.roles.map(r => h('option', { value: r.id }, r.name))); s.addEventListener('change', () => { if (s.value && !(obj[k] || []).includes(s.value)) { obj[k] = [...(obj[k] || []), s.value]; mark(); } draw(); }); return s; })());
    };
    draw(); return wrap;
  };
  const askFields = () => { const a = flow.blocks.find(b => b.t === 'ask'); return a ? a.fields : []; };
  const fieldSel = (obj, k) => {
    const s = h('select', {}, h('option', { value: '' }, '— поле из окна —'), askFields().map(f => h('option', { value: f.key }, f.label)));
    s.value = obj[k] || ''; return bind(s, obj, k, 'change');
  };
  const tokens = (ta) => {
    const toks = ['{user}', '{reviewer}', '{role}', '{on_role}', '{link}', '{date}', '{name}', ...askFields().map(f => `{${f.key}}`)];
    return h('div', { class: 'toks' }, h('small', {}, 'Вставить: '), toks.map(t => h('button', { type: 'button', onclick: () => { const i = ta.selectionStart ?? ta.value.length; ta.setRangeText(t, i, ta.selectionEnd ?? i, 'end'); ta.dispatchEvent(new Event('input')); ta.focus(); } }, t)));
  };
  const textField = (b, k, label, rows = 3) => { const ta = txt(b, k, '', rows); return h('label', { class: 'bf' }, h('span', {}, label), ta, tokens(ta)); };
  const row = (label, el) => h('label', { class: 'bf' }, h('span', {}, label), el);

  /* --- тело блока --- */
  function body(b) {
    const t = b.t;
    if (t === 'ask') {
      const list = h('div', { class: 'askf' });
      const draw = () => list.replaceChildren(...b.fields.map((f, i) => {
        const opts = h('input', { type: 'text', value: f.options || '', placeholder: 'Варианты через запятую' });
        bind(opts, f, 'options'); opts.hidden = f.style !== 'select';
        const code = h('input', { type: 'text', value: f.key, class: 'code', title: 'Код поля для подстановок {код}' });
        code.addEventListener('input', () => { f.key = slug(code.value) || f.key; f._edited = true; mark(); });
        const label = h('input', { type: 'text', value: f.label, placeholder: 'Вопрос' });
        label.addEventListener('input', () => { f.label = label.value; if (!f._edited) { f.key = slug(label.value) || f.key; code.value = f.key; } mark(); });
        const st = h('select', {}, [['short', 'Строка'], ['long', 'Абзац'], ['select', 'Список']].map(([v, l]) => h('option', { value: v }, l)));
        st.value = f.style; st.addEventListener('change', () => { f.style = st.value; opts.hidden = f.style !== 'select'; mark(); });
        const req = h('input', { type: 'checkbox' }); req.checked = f.required; req.addEventListener('change', () => { f.required = req.checked; mark(); });
        return h('div', { class: 'afield' }, h('div', { class: 'arow' }, label, st, h('label', { class: 'mini' }, req, 'обяз.'), h('button', { class: 'x', title: 'Убрать вопрос', onclick: () => { b.fields.splice(i, 1); mark(); draw(); } }, '✕')),
          h('div', { class: 'arow' }, h('small', {}, 'код {'), code, h('small', {}, '}'), opts));
      }), b.fields.length < 5 && h('button', { class: 'addf', onclick: () => { b.fields.push({ key: 'q' + (b.fields.length + 1), label: 'Вопрос', style: 'short', options: '', required: true }); mark(); draw(); } }, '+ вопрос (до 5)'));
      draw();
      return [row('Заголовок окна', txt(b, 'title')), list];
    }
    if (t === 'reply' || t === 'dm') return [textField(b, 'text', 'Текст')];
    if (t === 'nick') return [textField(b, 'text', 'Новый ник (до 32 символов)', 1)];
    if (t === 'give_role' || t === 'take_role') return [row('Роль', roleSel(b, 'role'))];
    if (t === 'message') return [row('Канал', chanSel(b, 'channel')), textField(b, 'text', 'Текст')];
    if (t === 'audit') return [row('Канал аудита', chanSel(b, 'channel')), row('Заголовок', txt(b, 'title')), textField(b, 'text', 'Текст записи', 4)];
    if (t === 'if') {
      const c = b.cond, valBox = h('div', {});
      const kind = h('select', {}, [['field_eq', 'ответ равен'], ['field_ne', 'ответ не равен'], ['field_has', 'ответ содержит'], ['has_role', 'у человека есть роль'], ['no_role', 'у человека нет роли']].map(([v, l]) => h('option', { value: v }, l)));
      kind.value = c.kind;
      const fsel = fieldSel(c, 'field');
      const draw = () => { const isRole = c.kind === 'has_role' || c.kind === 'no_role'; fsel.hidden = isRole; valBox.replaceChildren(isRole ? roleSel(c, 'value') : txt(c, 'value', 'значение, например: Да')); };
      kind.addEventListener('change', () => { c.kind = kind.value; c.value = ''; mark(); draw(); });
      draw();
      return [h('div', { class: 'cond' }, kind, fsel, valBox)];
    }
    if (t === 'password') {
      const ph = h('input', { type: 'text', placeholder: b.pw_count ? `Задано паролей: ${b.pw_count} — впишите новые, чтобы заменить` : 'Пароли через запятую', value: b.pw_new || '', autocomplete: 'off' });
      bind(ph, b, 'pw_new');
      const once = h('input', { type: 'checkbox' }); once.checked = !!b.once; once.addEventListener('change', () => { b.once = once.checked; mark(); });
      return [row('Поле с паролем (из окна «Спросить»)', fieldSel(b, 'field')), row('Верные пароли', ph),
        h('label', { class: 'mini' }, once, 'каждый человек может использовать только один раз'),
        h('small', { class: 'bh' }, '5 неверных попыток подряд — блокировка на 10 минут. Пароли хранятся в зашифрованном виде.')];
    }
    if (t === 'approval') return [row('Название запроса', txt(b, 'title')), row('Канал, куда придёт запрос', chanSel(b, 'channel')), row('Кто одобряет', rolesChips(b, 'roles')),
      h('small', { class: 'bh' }, 'Ответы в «После одобрения/отказа» приходят заявителю в личные сообщения.')];
    return [];
  }

  /* --- дерево --- */
  function inside(obj, arr) { // arr лежит внутри obj?
    for (const k of ['then', 'else', 'on_approve', 'on_deny']) if (obj[k]) { if (obj[k] === arr) return true; if (obj[k].some(x => inside(x, arr))) return true; }
    return false;
  }
  function lane(arr, cls = '') {
    const el = h('div', { class: 'lane ' + cls });
    const line = h('div', { class: 'dropline' });
    const idxAt = y => { const kids = [...el.children].filter(c => c.classList.contains('blk')); let i = 0; for (const c of kids) { const r = c.getBoundingClientRect(); if (y > r.top + r.height / 2) i++; } return i; };
    el.addEventListener('dragover', e => { if (!drag) return; if (drag.obj && (drag.obj === arr || inside(drag.obj, arr))) return; e.preventDefault(); e.stopPropagation();
      const i = idxAt(e.clientY), kids = [...el.children].filter(c => c.classList.contains('blk')); line.remove(); el.insertBefore(line, kids[i] || null); el.classList.add('over'); });
    el.addEventListener('dragleave', e => { if (!el.contains(e.relatedTarget)) { line.remove(); el.classList.remove('over'); } });
    el.addEventListener('drop', e => { if (!drag) return; e.preventDefault(); e.stopPropagation(); let i = idxAt(e.clientY); line.remove(); el.classList.remove('over');
      if (drag.obj && (drag.obj === arr || inside(drag.obj, arr))) return;
      if (drag.t) arr.splice(i, 0, mkBlock(drag.t));
      else { const from = drag.arr.indexOf(drag.obj); drag.arr.splice(from, 1); if (drag.arr === arr && from < i) i--; arr.splice(i, 0, drag.obj); }
      drag = null; mark(); redraw(); });
    arr.forEach(b => el.append(block(b, arr)));
    if (!arr.length) el.append(h('div', { class: 'ghost' }, 'Перетащите блок сюда'));
    return el;
  }
  function block(b, arr) {
    const d = BLK[b.t], i = arr.indexOf(b);
    const move = n => { const j = i + n; if (j < 0 || j >= arr.length) return; arr.splice(i, 1); arr.splice(j, 0, b); mark(); redraw(); };
    const handle = h('span', { class: 'grip', draggable: 'true', title: 'Потяните, чтобы переместить' }, '⠿');
    const el = h('div', { class: 'blk', style: `--c:${d.color}`, 'data-t': b.t },
      h('div', { class: 'bhead' }, handle, h('b', {}, `${d.icon} ${d.name}`), h('span', { class: 'bctl' },
        h('button', { title: 'Выше', onclick: () => move(-1) }, '▲'), h('button', { title: 'Ниже', onclick: () => move(1) }, '▼'),
        h('button', { title: 'Удалить блок', onclick: () => { arr.splice(i, 1); mark(); redraw(); } }, '✕'))),
      h('div', { class: 'bbody' }, body(b)));
    handle.addEventListener('dragstart', e => { drag = { obj: b, arr }; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', b.t); e.dataTransfer.setDragImage(el, 20, 14); setTimeout(() => el.classList.add('dragging'), 0); });
    handle.addEventListener('dragend', () => { drag = null; el.classList.remove('dragging'); document.querySelectorAll('.dropline').forEach(x => x.remove()); });
    for (const k of CONT[b.t] || []) {
      el.append(h('div', { class: 'cblock' }, h('div', { class: 'clabel' }, (LANE_NAME[b.t] || {})[k] || LANES[k]), lane(b[k], 'inner')));
    }
    return el;
  }

  /* --- каркас страницы --- */
  const ws = h('div', { class: 'ws' });
  const warn = h('div', { class: 'warns' });
  function validate() {
    const w = []; const bl = flow.blocks;
    if (bl.some((b, i) => b.t === 'ask' && i > 0)) w.push('«Спросить» должен стоять самым первым блоком.');
    const walk = (list, top) => list.forEach(b => {
      if (b.t === 'ask' && !top) w.push('«Спросить» работает только в самом начале.');
      if ((b.t === 'give_role' || b.t === 'take_role') && !b.role) w.push('В блоке роли не выбрана роль.');
      if ((b.t === 'message' || b.t === 'audit' || b.t === 'approval') && !b.channel) w.push(`В блоке «${BLK[b.t].name}» не выбран канал.`);
      if (b.t === 'password' && !b.pw_count && !b.pw_new) w.push('В блоке «Пароль» не заданы пароли.');
      if (b.t === 'password' && !b.field) w.push('В блоке «Пароль» не выбрано поле с паролем.');
      if (b.t === 'if' && !b.cond.field && !['has_role', 'no_role'].includes(b.cond.kind)) w.push('В блоке «Если» не выбрано поле.');
      if (b.t === 'if' && ['has_role', 'no_role'].includes(b.cond.kind) && !b.cond.value) w.push('В блоке «Если» не выбрана роль.');
      for (const k of ['then', 'else', 'on_approve', 'on_deny']) if (b[k]) walk(b[k], false);
    });
    walk(bl, true);
    warn.replaceChildren(...[...new Set(w)].map(x => h('div', {}, '⚠️ ' + x)));
  }
  function redraw() {
    const y = window.scrollY;
    ws.replaceChildren(
      h('div', { class: 'hat' }, '▶ Когда: ', (() => { const s = h('select', {}, [['button', 'нажата кнопка в Discord'], ['join', 'человек зашёл на сервер']].map(([v, l]) => h('option', { value: v }, l))); s.value = flow.trigger; s.addEventListener('change', () => { flow.trigger = s.value; mark(); }); return s; })()),
      lane(flow.blocks));
    validate(); window.scrollTo(0, y);
  }

  const title = h('input', { type: 'text', value: flow.title, 'aria-label': 'Название сценария' });
  title.addEventListener('input', () => { flow.title = title.value; mark(); });
  const en = h('input', { type: 'checkbox' }); en.checked = flow.enabled; en.addEventListener('change', () => { flow.enabled = en.checked; mark(); });
  const saveBtn = h('button', { class: 'btn', onclick: async () => {
    saveBtn.disabled = true;
    try { const r = await api(G(`/flows/${key}`), { method: 'PUT', body: flow }); flow = r; dirty = false; S.dirty = false; S.meta = await api(G('/meta')); saveBtn.classList.remove('pri'); saveBtn.textContent = 'Сохранено ✓'; redraw(); toast('Сценарий сохранён'); }
    catch (e) { toast(e.message, true); }
    saveBtn.disabled = false;
  } }, 'Сохранено ✓');

  const palette = h('aside', { class: 'pal' }, h('h4', {}, 'Блоки'), h('small', { class: 'hint' }, 'Перетащите в сценарий или нажмите.'),
    PALETTE.map(([g, ts]) => h('div', { class: 'pgroup' }, h('small', {}, g), ts.map(t => {
      const d = BLK[t];
      const p = h('button', { class: 'pblk', style: `--c:${d.color}`, draggable: 'true', title: d.hint, onclick: () => { flow.blocks.push(mkBlock(t)); mark(); redraw(); } }, `${d.icon} ${d.name}`);
      p.addEventListener('dragstart', e => { drag = { t }; e.dataTransfer.effectAllowed = 'copy'; e.dataTransfer.setData('text/plain', t); });
      p.addEventListener('dragend', () => { drag = null; document.querySelectorAll('.dropline').forEach(x => x.remove()); });
      return p;
    }))));

  /* --- ИИ --- */
  const aiTa = h('textarea', { rows: 3, placeholder: 'Например: «Человек вводит пароль, если верный — выдать роль Участник и написать в кадровый»' });
  const aiBtn = h('button', { class: 'btn', onclick: async e => {
    const prompt = aiTa.value.trim(); if (!prompt) return;
    e.target.disabled = true; e.target.textContent = 'Собираю…';
    try {
      const r = await api(G('/assistant/flow'), { method: 'POST', body: { prompt, flow, key, history: hist } });
      hist.push({ role: 'user', text: prompt }, { role: 'ai', text: r.reply || '' });
      aiMsg.textContent = r.reply || '';
      if (r.flow) { prev = JSON.parse(JSON.stringify(flow)); flow = { ...r.flow, title: flow.title && flow.title !== 'Новый сценарий' ? flow.title : r.flow.title }; title.value = flow.title; en.checked = flow.enabled; mark(); redraw(); undo.hidden = false; aiTa.value = ''; }
    } catch (er) { toast(er.message, true); aiMsg.textContent = er.message; }
    e.target.disabled = false; e.target.textContent = 'Собрать блоки';
  } }, 'Собрать блоки');
  const aiMsg = h('p', { class: 'hint' });
  const undo = h('button', { class: 'btn', hidden: true, onclick: () => { if (prev) { flow = prev; prev = null; undo.hidden = true; title.value = flow.title; mark(); redraw(); } } }, '↩ Вернуть как было');
  const aiBox = h('details', { class: 'aibox' }, h('summary', {}, '🤖 Собрать блоки словами (Gemini)'),
    h('p', { class: 'hint' }, 'ИИ разложит блоки, а вы увидите и поправите их глазами. Ничего не применится, пока вы не нажмёте «Сохранить». Нет ключа — добавьте его в разделе «Помощник».'),
    aiTa, h('div', { class: 'row' }, aiBtn, undo), aiMsg);

  /* --- подключить к кнопке --- */
  const pubChan = chanOptions(''), pubLabel = h('input', { type: 'text', value: flow.title, placeholder: 'Надпись на кнопке' });
  const pubDesc = h('input', { type: 'text', placeholder: 'Текст над кнопкой (необязательно)' });
  const pubBtn = h('button', { class: 'btn', onclick: async e => {
    if (dirty) return toast('Сначала сохраните сценарий', true);
    if (!pubChan.value) return toast('Выберите канал', true);
    e.target.disabled = true;
    try {
      const pk = `fl_${key}`.slice(0, 40);
      await api(G(`/items/panel/${pk}`), { method: 'PUT', body: { channel: pubChan.value, title: flow.title, description: pubDesc.value, buttons: [{ label: pubLabel.value || flow.title, action: `flow:${key}`, style: 'primary', emoji: '', reply: '' }] } });
      await api(G(`/panels/${pk}/publish`), { method: 'POST' }); toast('Сообщение с кнопкой отправлено в канал');
    } catch (er) { toast(er.message, true); }
    e.target.disabled = false;
  } }, 'Отправить сообщение с кнопкой');
  const pubBox = flow.trigger === 'button' ? h('details', { class: 'aibox' }, h('summary', {}, '🚀 Запустить кнопкой в Discord'),
    h('p', { class: 'hint' }, 'Бот отправит в выбранный канал сообщение с кнопкой. Нажатие запускает сценарий. Можно и вручную: раздел «Панели» → кнопка → «Запустить сценарий».'),
    row('Канал', pubChan), row('Надпись на кнопке', pubLabel), row('Текст над кнопкой', pubDesc), h('div', { style: 'margin-top:10px' }, pubBtn)) : null;

  const del = h('button', { class: 'btn', onclick: async () => { if (!confirm('Удалить сценарий?')) return; await api(G(`/flows/${key}`), { method: 'DELETE' }); S.dirty = false; S.meta = await api(G('/meta')); location.hash = '#/flows'; } }, 'Удалить');
  main.append(
    h('a', { href: '#/flows', class: 'back' }, '← Все сценарии'),
    h('div', { class: 'ftool' }, title, h('label', { class: 'mini' }, en, 'включён'), saveBtn, del),
    aiBox, pubBox,
    h('div', { class: 'builder' }, palette, h('div', {}, ws, warn)));
  redraw();
}
