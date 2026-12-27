// Логіка драфту. Усі оцінки — у логітах; pts() переводить їх у відсоткові пункти шансу на перемогу.
const Engine = (() => {
  const D = window.DRAFT_DATA;
  const byId = new Map(D.brawlers.map(b => [b.id, b]));
  const mapBy = new Map(D.maps.map(m => [m.slug, m]));

  const link = (rows, sign) => {
    const t = {};
    for (const [a, b, d, n] of rows) {
      (t[a] ??= {})[b] = [d, n];
      (t[b] ??= {})[a] = [sign * d, n];
    }
    return t;
  };
  const VS = link(D.pairs, -1);   // VS[a][b] > 0: a сильніший проти b, ніж зазвичай
  const WITH = link(D.syn, 1);
  const vs = (a, b) => VS[a]?.[b]?.[0] ?? 0;
  const syn = (a, b) => WITH[a]?.[b]?.[0] ?? 0;

  const pts = x => (1 / (1 + Math.exp(-x)) - 0.5) * 100;
  const sum = xs => xs.reduce((a, b) => a + b, 0);

  // Для Про окремої вибірки немає: джерела об'єднують Майстра і Про.
  const table = s => mapBy.get(s.map).r[s.rank === 'legendary' ? 'legendary' : 'masters'].b;
  const stat = (s, id) => {
    const r = table(s)[id];
    return r ? { s: r[0], wr: r[1], n: r[2], use: r[3], ban: r[4], known: true }
             : { s: -0.06, wr: 0, n: 0, use: 0, ban: 0, known: false };
  };

  const ORDER = { us: 'AEEAAE', them: 'EAAEEA' };
  const filled = xs => xs.filter(Boolean);
  const gone = s => new Set([...filled(s.bans), ...filled(s.A), ...filled(s.E)]);

  // Чия черга. s.focus — слот, який гравець вибрав вручну.
  function turn(s) {
    if (s.focus) return s.focus;
    if (!s.bansDone && filled(s.bans).length < 6) return { side: 'bans', i: s.bans.findIndex(x => !x) };
    const need = { A: 0, E: 0 };
    for (const side of ORDER[s.first]) {
      const i = need[side]++;
      if (!s[side][i]) return { side, i };
    }
    return null;
  }
  // Скільки наших піків ідуть поспіль просто зараз.
  function run(s) {
    const need = { A: 0, E: 0 };
    let n = 0;
    for (const side of ORDER[s.first]) {
      const open = !s[side][need[side]++];
      if (!open) continue;
      if (side === 'A') n++; else if (n) break; else return 0;
    }
    return n;
  }
  const slotNumber = (s, side, i) => {
    let k = 0;
    for (let p = 0; p < 6; p++) if (ORDER[s.first][p] === side && k++ === i) return p + 1;
  };

  const HARD = new Set(['Tank', 'Marksman', 'Artillery', 'Assassin', 'Support']);
  // Одноманітна команда має одну й ту саму слабкість. Це правило з практики, а не зі статистики.
  function shape(ids) {
    const n = {};
    let x = 0;
    for (const id of ids) {
      const c = byId.get(id).cls;
      n[c] = (n[c] ?? 0) + 1;
      if (n[c] === 2 && HARD.has(c)) x -= 0.03;
      if (n[c] === 3) x -= HARD.has(c) ? 0.12 : 0.05;
    }
    return x;
  }

  // Чим ворог може відповісти: популярні, сильні на карті й незручні для нас бійці важать більше.
  function replies(s, out) {
    const list = [];
    for (const b of D.brawlers) {
      if (out.has(b.id)) continue;
      const t = stat(s, b.id);
      if (t.known && t.use > 0) list.push([b.id, Math.pow(t.use, 0.7) * Math.exp(6 * t.s)]);
    }
    return list;
  }
  function risk(id, pool, left) {
    if (!left) return { x: 0, by: [] };
    let w = 0, x = 0;
    const by = [];
    for (const [e, p] of pool) {
      if (e === id) continue;
      const d = vs(id, e), q = p * Math.exp(-6 * d);
      w += q; x += q * d;
      if (d <= -0.08) by.push([e, d, q]);
    }
    by.sort((a, b) => a[1] * a[2] - b[1] * b[2]);
    return { x: w ? left * x / w : 0, by: by.slice(0, 3).map(([e, d]) => [e, d]) };
  }

  function score(s, id, pool) {
    const A = filled(s.A), E = filled(s.E), t = stat(s, id);
    const r = risk(id, pool, 3 - E.length);
    const part = {
      map: t.s,
      vs: sum(E.map(e => vs(id, e))),
      with: sum(A.map(a => syn(id, a))),
      risk: r.x,
      shape: shape([...A, id]) - shape(A),
      mark: s.marks?.[id] === 1 ? 0.08 : 0,
    };
    return { id, t, part, total: sum(Object.values(part)), counters: r.by,
      good: E.map(e => [e, vs(id, e)]).filter(p => p[1] >= 0.05).sort((a, b) => b[1] - a[1]),
      bad: E.map(e => [e, vs(id, e)]).filter(p => p[1] <= -0.05).sort((a, b) => a[1] - b[1]),
      pals: A.map(a => [a, syn(id, a)]).filter(p => p[1] >= 0.04) };
  }

  function picks(s) {
    const out = gone(s), pool = replies(s, out);
    return D.brawlers.filter(b => !out.has(b.id) && s.marks?.[b.id] !== -1 && stat(s, b.id).known)
      .map(b => score(s, b.id, pool)).sort((a, b) => b.total - a.total);
  }

  // Найкращі пари, коли команда бере двох поспіль.
  function duos(s, list = picks(s)) {
    const top = list.slice(0, 26), A = filled(s.A), base = shape(A), res = [];
    for (let i = 0; i < top.length; i++) for (let j = i + 1; j < top.length; j++) {
      const a = top[i], b = top[j];
      const total = a.total + b.total + syn(a.id, b.id)
        - a.part.shape - b.part.shape + shape([...A, a.id, b.id]) - base;
      res.push({ ids: [a.id, b.id], total, syn: syn(a.id, b.id) });
    }
    return res.sort((a, b) => b.total - a.total);
  }

  function bans(s) {
    const out = gone(s), A = filled(s.A), list = picks(s);
    const mine = s.first === 'us' && !A.length ? list[0]?.id : null;
    const others = Math.max(0, 5 - filled(s.bans).length) / 6;
    return D.brawlers.filter(b => !out.has(b.id)).map(b => {
      const t = stat(s, b.id), ban = t.ban / 100;
      const seen = Math.min(1, 3 * t.use / 100 / Math.max(0.15, 1 - ban));   // шанс зустріти його у ворога, якщо не забанити
      const harm = Math.max(0, t.s + sum(A.map(a => vs(b.id, a))));
      // Кого й так забанять інші, на того свій бан витрачати не варто.
      const auto = ban * others * (s.team ? 0.6 : 1);
      return { id: b.id, t, seen, auto, value: harm * Math.pow(seen, 0.75) * (1 - auto) * (b.id === mine ? 0.25 : 1) };
    }).filter(x => x.value > 0).sort((a, b) => b.value - a.value);
  }

  function edge(s) {
    const A = filled(s.A), E = filled(s.E);
    let x = sum(A.map(a => stat(s, a).s)) - sum(E.map(e => stat(s, e).s));
    for (const a of A) for (const e of E) x += vs(a, e);
    for (const [t, k] of [[A, 1], [E, -1]])
      for (let i = 0; i < t.length; i++) for (let j = i + 1; j < t.length; j++) x += k * syn(t[i], t[j]);
    return 1 / (1 + Math.exp(-x));
  }

  function trios(s) {
    const banned = new Set([...filled(s.bans), ...filled(s.E)]), A = filled(s.A);
    return (D.trios[mapBy.get(s.map).name] ?? [])
      .filter(([ids]) => ids.every(i => !banned.has(i) && s.marks?.[i] !== -1) && A.every(a => ids.includes(a)));
  }

  // Пошук розуміє англійські й кириличні назви та забуту розкладку («икщсл» = brock).
  const UA = 'йцукенгшщзхїфівапролджєячсмитьбю', EN = "qwertyuiop[]asdfghjkl;'zxcvbnm,.";
  const swap = (q, a, b) => [...q].map(c => a.includes(c) ? b[a.indexOf(c)] : c).join('');
  const ruToUa = { 'ы': 'і', 'э': 'є', 'ъ': 'ї' };
  const fold = q => q.toLowerCase().replace(/[ыіїй]/g, 'и').replace(/[эєё]/g, 'е').replace(/ґ/g, 'г').replace(/[^a-z0-9а-я]|[ьъ]/g, '');
  const keys = new Map(D.brawlers.map(b => [b.id, [b.name, ...b.alt].map(fold)]));
  function find(q) {
    q = q.toLowerCase().trim();
    if (!q) return D.brawlers.map(b => b.id);
    const lat = swap([...q].map(c => ruToUa[c] ?? c).join(''), UA, EN);
    const qs = [...new Set([fold(q), fold(lat), fold(swap(q, EN, UA))])].filter(Boolean);
    const hits = [];
    for (const [id, ks] of keys) {
      let best = 9;
      for (const [n, x] of qs.entries()) for (const k of ks) {
        const at = k.indexOf(x);
        if (at >= 0) best = Math.min(best, (k === x ? 0 : at === 0 ? 1 : 3) + n * 0.5);
      }
      if (best < 9) hits.push([id, best]);
    }
    return hits.sort((a, b) => a[1] - b[1]).map(h => h[0]);
  }

  return { D, byId, mapBy, stat, vs, syn, pts, turn, run, gone, picks, duos, bans, edge, trios, find, slotNumber, filled };
})();
