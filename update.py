#!/usr/bin/env python3
"""Оновлює site/data.js, site/icons.js і зображення карт для драфт-помічника.

GitHub запускає цей файл щодня (.github/workflows/site.yml). Вручну:  python3 update.py

Якщо BrawlZone недоступний, частоту банів узято з попередніх даних. Якщо недоступний
SeeMeta або дані виглядають биті, старі файли лишаються без змін, а код виходу — 1.

Джерела (публічні сторінки, без ключів):
  SeeMeta    — вінрейт кожного бійця на кожній карті (Легендарний+ і Майстер+),
               матчапи, союзники, трійки. Вікно 30 днів.
  BrawlZone  — вінрейт і частота банів за рангом та режимом. Вікно 7 днів.
  Brawlify   — зображення карт і значки режимів.
"""
import base64, json, math, os, re, subprocess, sys, time
from datetime import date
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SITE = Path(__file__).resolve().parent / "site"
UA = "brawl-draft-helper/1.0"
SM = "https://seemeta.com/data/brawl-stars-"
BZ = "https://brawlzone.net"
BF = "https://api.brawlapi.com/v1/maps"
RANKS = {"legendary": "legendary_plus", "masters": "masters_plus"}


def get(url, binary=False, tries=3):
    for attempt in range(tries):
        r = subprocess.run(["curl", "-sfL", "-m", "40", "-A", UA, url], capture_output=True)
        if r.returncode == 0:
            return r.stdout if binary else r.stdout.decode("utf-8", "replace")
        if attempt + 1 < tries:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"не вдалося завантажити {url}")


def portrait(url):
    """Портрет не критичний: без нього в таблиці буде перша літера імені."""
    try:
        raw = get(url, True, 1)
    except RuntimeError:
        return None
    return raw if raw[:4] in (b"RIFF", b"\x89PNG") else None


def pictures(maps):
    """Докачує зображення карт і значки режимів, яких ще немає. Без них сайт теж працює."""
    plain = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())
    safe = [m for m in maps if re.fullmatch(r"[a-z0-9-]+", m["slug"]) and re.fullmatch(r"[A-Za-z0-9]+", m["mode"])]
    file = lambda m: SITE / "maps" / f'{m["slug"]}.png'
    icon = lambda m: SITE / "modes" / f'{m["mode"]}.png'
    if any(not f(m).exists() for m in safe for f in (file, icon)):
        try:
            catalog = json.loads(get(BF, tries=2))["list"]
            jobs = {}
            for m in safe:
                found = [x for x in catalog if plain(x["name"]) == plain(m["name"]) and plain(x["gameMode"]["name"]) == plain(m["mode"])]
                # Та сама карта буває ще в подієвому оформленні: звичайна версія має найменший номер.
                found.sort(key=lambda x: (x["disabled"], x["id"]))
                if found:
                    jobs[file(m)] = found[0]["imageUrl"]
                    jobs[icon(m)] = found[0]["gameMode"]["imageUrl"]
            jobs = {p: u for p, u in jobs.items() if not p.exists() and u.startswith("https://cdn.brawlify.com/")}
            print(f"Завантажую зображення карт і режимів: {len(jobs)}")
            with ThreadPoolExecutor(6) as ex:
                for path, raw in zip(jobs, ex.map(portrait, jobs.values())):
                    if raw and len(raw) < 1_000_000:
                        path.parent.mkdir(exist_ok=True)
                        path.write_bytes(raw)
        except (RuntimeError, ValueError, KeyError, TypeError, AttributeError) as e:
            print(f"Зображення карт: {type(e).__name__}: {e}")
    for m in safe:
        m["img"], m["icon"] = file(m).exists(), icon(m).exists()


def flight(page):
    """Дані, які Next.js вбудовує у сторінку."""
    out = []
    for m in re.finditer(r"self\.__next_f\.push\((\[.*?\])\)</script>", page, re.S):
        try:
            a = json.loads(m.group(1))
        except ValueError:
            continue
        if len(a) > 1 and isinstance(a[1], str):
            out.append(a[1])
    return "".join(out)


def after(text, key):
    i = text.find(key)
    if i < 0:
        raise RuntimeError(f"на сторінці немає {key}")
    return json.JSONDecoder().raw_decode(text[i + len(key):])[0]


def logit(p):
    p = min(max(p, 0.02), 0.98)
    return math.log(p / (1 - p))


def blend(prior, k, value, n):
    return (prior * k + value * n) / (k + n)


def shrink_sigma(pairs):
    """Справжній розкид ефекту без шуму вибірки (емпіричний Байєс): pairs = [(dev, games)]."""
    v = sum(d * d - 0.25 / g for d, g in pairs) / len(pairs)
    return max(v, 1e-5)


def write(path, text):
    """Спершу поруч, потім заміна: обірваний запис не зіпсує робочий файл."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8").split("=", 1)[1].rstrip().rstrip(";"))
    except (OSError, ValueError, IndexError):
        return {}


def last_patch(notes, today):
    """Дата останньої зміни балансу і бійці, яких вона зачепила."""
    found = []
    for a in notes.get("articles", []):
        for u in a["updates"]:
            day = u.get("appliedAt") or (a.get("publishedAt") or "")[:10]
            ids = {c["brawlerId"] for c in u["changes"] if c.get("brawlerId")}
            if day and day <= today.isoformat() and ids:
                found.append((day, ids))
    if not found:
        return None, 999, set()
    day = max(d for d, _ in found)
    return day, (today - date.fromisoformat(day)).days, set().union(*(i for d, i in found if d == day))


def brawlzone(modes):
    """Повертає (вінрейт за рангом і режимом, бани за картою, чи все завантажилось)."""
    def page(job):
        slug = re.sub(r"([A-Z])", r"-\1", job[1]).lower()
        try:
            text = flight(get(f"{BZ}/tier-list/ranked/rank/{job[0]}/{slug}", tries=2))
            return {e["id"]: e for e in after(text, '"entries":')}
        except (RuntimeError, ValueError, KeyError, TypeError) as e:
            print(f"BrawlZone, {job[0]} {slug}: {e}")
            return {}
    jobs = [(r, m) for r in RANKS for m in modes]
    with ThreadPoolExecutor(3) as ex:
        bz = dict(zip(jobs, ex.map(page, jobs)))
    try:
        stats = flight(get(f"{BZ}/ranked/stats", tries=2))
        bans = {m["map"].lower(): dict(m["bans"]) for m in after(stats, '"maps":')}
    except (RuntimeError, ValueError, KeyError, TypeError) as e:
        print(f"BrawlZone, бани: {e}")
        bans = {}
    return bz, bans, bool(bans) and all(bz.values())


def main():
    old = read(SITE / "data.js")
    print("Завантажую SeeMeta…")
    names = ["brawlers", "matchups-general", "tier-list-trios", "tier-list",
             "tier-list-legendary_plus", "tier-list-masters_plus"]
    with ThreadPoolExecutor(3) as ex:
        sm = dict(zip(names, ex.map(lambda n: json.loads(get(f"{SM}{n}.json")), names)))

    legend = sm["tier-list-legendary_plus"]
    pool = [m for m in legend["maps"] if m.get("source", "ranked") == "ranked"]
    modes = list(dict.fromkeys(m["mode"] for m in pool))

    print("Завантажую BrawlZone…")
    bz, map_bans, complete = brawlzone(modes)
    old_bans = {(m["name"], r): {int(i): v[4] / 100 for i, v in t["b"].items()}
                for m in old.get("maps", []) for r, t in m["r"].items()}
    try:
        notes = json.loads(get(f"{SM}balance-changes.en.json", tries=2))
        patch_day, patch_age, patched = last_patch(notes, date.fromisoformat(legend["dataTo"][:10]))
    except (RuntimeError, ValueError, KeyError, TypeError) as e:
        print(f"Список змін балансу: {e}")
        patch_day, patch_age, patched = None, 999, set()

    info = {b["id"]: b for b in sm["brawlers"]["brawlers"]}

    # Карти: Легендарний+ — основа, Майстер+ уточнює її власними даними.
    maps, lower = [], {}
    for r, snap in RANKS.items():
        for m in sm[f"tier-list-{snap}"]["maps"]:
            lower[r, m["map"]] = m
    for m in pool:
        name, mode = m["map"], m["mode"]
        out = {"name": name, "slug": m["slug"], "mode": mode, "label": m.get("modeName") or mode, "alt": sorted(set((m.get("names") or {}).values()) - {name}), "r": {}}
        leg = {}
        for r in RANKS:
            src = lower.get((r, name))
            rows = {b["id"]: b for b in src["brawlers"]} if src else {}
            table = {}
            for i in info:
                row, zone = rows.get(i), bz[r, mode].get(i)
                if r == "legendary":
                    prior = logit(blend(0.5, 300, zone["winRate"], zone["games"])) if zone else 0.0
                else:
                    # Від Майстра даних уп'ятеро менше: стартуємо з Легендарного на цій самій карті.
                    prior = leg.get(i, 0.0)
                    if zone:
                        shift = logit(zone["winRate"]) - leg_mode.get(i, 0.0)
                        prior += shift * zone["games"] / (zone["games"] + 500)
                n = row["picks"] if row else 0
                # Зміненому бійцеві 30-денне вікно ще довго рахує бої до патча: довіряємо йому поступово,
                # а решту ваги віддаємо 7-денним даним.
                fresh = min(1, max(0.1, patch_age / 30)) if i in patched else 1
                s = blend(prior, 350 / fresh, logit(row["winRate"]) if row else prior, n * fresh)
                use = row["useRate"] if row else 0.0
                if not row and not zone:
                    continue
                # Рідкісних бійців беруть переважно мейнери, тож їхній вінрейт завищений.
                if s > 0:
                    s *= 0.45 + 0.55 * min(1, use / 0.006)
                rank_ban = (zone or {}).get("banRate") or 0
                on_map = map_bans.get(name.lower(), {}).get(i)
                if on_map is None and not rank_ban and not complete:
                    rank_ban = old_bans.get((name, r), {}).get(i, 0)
                ban = rank_ban if on_map is None else (on_map + rank_ban) / 2 if rank_ban else on_map
                table[i] = [round(s, 4), round((row or {}).get("winRate", 0) * 100, 1), n, round(use * 100, 2), round(ban * 100)]
                if r == "legendary":
                    leg[i] = s
            if r == "legendary":
                # BrawlZone міг не відповісти саме для цього режиму: тоді словник порожній.
                leg_mode = {i: logit(z["winRate"]) for i, z in bz["legendary", mode].items()}
            out["r"][r] = {"matches": src["matches"] if src else 0, "b": table}
        maps.append(out)

    # Матчапи: відхилення від очікуваного вінрейту, стиснуте за розміром вибірки.
    mu = sm["matchups-general"]["matchups"]
    var = shrink_sigma([(p["deviation"], p["games"]) for p in mu])
    pairs = []
    for p in mu:
        d = 4 * p["deviation"] * var / (var + 0.25 / p["games"])
        if abs(d) >= 0.008:
            pairs.append([p["a"], p["b"], round(d, 3), p["games"]])

    # Союзники: сайт публікує лише найкращих, тож стискаємо сильніше (похибка відбору).
    ally = {}
    for snap in ("tier-list", "tier-list-legendary_plus", "tier-list-masters_plus"):
        for b in sm[snap]["brawlers"]:
            for a in b.get("bestAllies") or []:
                if a["expectedWinRate"] is None:
                    continue
                key = tuple(sorted((b["id"], a["id"])))
                d = a["winRate"] - a["expectedWinRate"]
                if a["games"] > ally.get(key, (0, 0))[1]:
                    ally[key] = (d, a["games"])
    syn = [[a, b, round(4 * 0.6 * d * var / (var + 0.25 / g), 3), g] for (a, b), (d, g) in ally.items() if d > 0]

    trios = {m["map"]: [[t["brawlers"], round(t["winRate"] * 100, 1), t["games"]] for t in m["trios"]]
             for m in sm["tier-list-trios"]["maps"]}

    used = {i for m in maps for r in m["r"].values() for i in r["b"]}
    brawlers = [{"id": i, "name": b["displayName"], "slug": b["slug"], "cls": b["class"],
                 "alt": sorted({b["names"].get("ru", ""), b["names"].get("en", "")} - {""}), "data": i in used}
                for i, b in sorted(info.items(), key=lambda x: x[1]["displayName"].lower())]

    # Портрети зберігаються в icons.js, тож удруге завантажуються лише нові.
    store = SITE / "icons.js"
    have = read(store)
    art = {i: b["imageUrl"] for i, b in info.items() if b.get("imageUrl")}
    for table in bz.values():
        for i, e in table.items():
            art[i] = e["image"] if e["image"].startswith("http") else BZ + e["image"]
    todo = [b["id"] for b in brawlers if b["id"] in art and str(b["id"]) not in have]
    if todo:
        print(f"Завантажую портрети: {len(todo)}")
        with ThreadPoolExecutor(6) as ex:
            for i, raw in zip(todo, ex.map(lambda i: portrait(art[i]), todo)):
                if raw:
                    have[str(i)] = base64.b64encode(raw).decode()
        rows = ",\n".join(f'"{i}":"{x}"' for i, x in sorted(have.items()))
        write(store, "window.DRAFT_ICONS={\n" + rows + "\n};\n")

    meta = {"updated": legend["dataTo"], "from": legend["dataFrom"],
            "battles": {r: sm[f"tier-list-{s}"]["rankedBattles"] for r, s in RANKS.items()},
            "patch": patch_day, "patchAge": patch_age, "complete": complete}
    pictures(maps)
    row = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"))
    arr = lambda xs: "[\n" + ",\n".join(row(x) for x in xs) + "\n]"
    text = ("window.DRAFT_DATA={\n" + f'"meta":{row(meta)},\n"brawlers":{arr(brawlers)},\n"maps":{arr(maps)},\n'
            f'"pairs":{arr(pairs)},\n"syn":{arr(syn)},\n"trios":{row(trios)}\n}};\n')
    if len(maps) < 6 or len(brawlers) < 80 or len(pairs) < 500:
        raise RuntimeError(f"даних підозріло мало (карт {len(maps)}, бійців {len(brawlers)}, матчапів {len(pairs)})")
    write(SITE / "data.js", text)
    print(f"Готово: {len(maps)} карт, {len(brawlers)} бійців, {len(pairs)} матчапів, {len(syn)} пар союзників, "
          f"дані до {meta['updated'][:10]}, {len(text) // 1024} КБ")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        sys.exit(f"Оновлення не вдалося, лишаю попередні дані: {type(e).__name__}: {e}")
