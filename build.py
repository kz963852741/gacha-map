# -*- coding: utf-8 -*-
"""北摂＆梅田ガチャマップ: データ収集スクリプト

取得元
  - ガシャポンどこ？（gashapon.jp）: 設置店と、各店のバンダイ商品の在庫（○/△）
  - ガシャポン公式 発売スケジュール（gashapon.jp/schedule）
  - タカラトミーアーツ ガチャ発売カレンダー
  - #C-pla 公式の店舗一覧（toshin.jpn.com）: ガシャポンどこ？に未登録の店
出力
  - site/data.json（ページが読むデータ）
  - snapshots/YYYYMMDD_HHMM.json（前回との差分で「新入荷」を出すための控え）

使い方:  python build.py
"""
import json, re, sys, time, html, math, datetime, glob, os, hashlib, unicodedata
import urllib.request, urllib.parse

sys.stdout.reconfigure(encoding='utf-8')
BASE = os.path.dirname(os.path.abspath(__file__))
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36'
JST = datetime.timezone(datetime.timedelta(hours=9))
NOW = datetime.datetime.now(JST)

# エリア: getShops.php の free（住所キーワード）で引く
AREAS = [
    ('toyonaka', '豊中', '豊中市'),
    ('suita', '吹田', '吹田市'),
    ('minoh', '箕面', '箕面市'),
    ('umeda', '梅田', '大阪市北区'),
]
UMEDA = (34.7025, 135.4985)   # 梅田駅周辺の中心
UMEDA_RADIUS_M = 1500          # 北区のうち梅田から1.5km以内だけ採用


def get(url, data=None, referer=None):
    headers = {'User-Agent': UA}
    if referer:
        headers['Referer'] = referer
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode()
        headers['Content-Type'] = 'application/x-www-form-urlencoded; charset=UTF-8'
        headers['X-Requested-With'] = 'XMLHttpRequest'
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode('utf-8', 'replace')


def dist_m(a, b):
    R = 6371000
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp, dl = p2 - p1, math.radians(b[1] - a[1])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(h))


def text(s):
    return html.unescape(re.sub(r'<[^>]+>', '', s)).strip()


def chain_of(name):
    for key, label in [('ガチャガチャの森', 'ガチャガチャの森'), ('C-pla', '#C-pla'), ('Ｃ－ｐｌａ', '#C-pla'),
                       ('ガシャポンのデパート', 'ガシャポンのデパート'), ('ガシャポンバンダイオフィシャルショップ', 'バンダイ公式ショップ'),
                       ('ガシャココ', 'ガシャココ'), ('ニトリ', 'ニトリ')]:
        if key in name:
            return label
    return 'その他'


# ---------- 店舗 ----------
def fetch_shops():
    shops = {}
    for area_id, area_label, free in AREAS:
        raw = get('https://gashapon.jp/shop/leaflet/getShops.php',
                  data={'pref': '大阪府', 'free': free, 'product_code': '', 'gplus_type': 'gplus',
                        'center_lat': '', 'center_lng': '', 'map_distance_flg': ''},
                  referer='https://gashapon.jp/shop/gplus_list.php')
        for s in json.loads(raw).get('gplus_data', []):
            lat, lng = float(s['latitude']), float(s['longitude'])
            if area_id == 'umeda' and dist_m(UMEDA, (lat, lng)) > UMEDA_RADIUS_M:
                continue
            code = s['shop_code']
            name = s['shop_title']
            note = ''
            m = re.search(r'[(（](.+?)[)）]$', name)
            if m:
                note, name = m.group(1), name[:m.start()].strip()
            shops[code] = {
                'id': code, 'name': name, 'note': note, 'chain': chain_of(name), 'area': area_id,
                'address': s['shop_address'], 'tel': s.get('shop_phone') or '',
                'lat': round(lat, 6), 'lng': round(lng, 6),
                'url': f'https://gashapon.jp/shop/shop.php?shop_code={code}',
            }
        time.sleep(0.5)
    return shops


def attach_official_info(shops):
    """バンダイ公式ショップ一覧から営業時間・店舗ページを補う"""
    try:
        raw = get('https://bandainamco-am.co.jp/bandai_gasha_shop_list.html?areaType=&areaNo=0&newsUrl=&prefNo=0&shop_group_code=all',
                  referer='https://bandainamco-am.co.jp/others/gashapon-bandai-officialshop/store/')
        official = json.loads(raw)['shop']
    except Exception as e:
        print('公式ショップ一覧の取得に失敗:', e)
        return
    for s in shops.values():
        if s['chain'] != 'バンダイ公式ショップ':
            continue
        best = None
        for o in official:
            try:
                d = dist_m((s['lat'], s['lng']), (float(o['latitude']), float(o['longitude'])))
            except (TypeError, ValueError):
                continue
            # 同じビルに複数店があるので、店名の最後の語（例: 茶屋町店）も一致するものに限る
            tail = re.sub(r'\s', '', s['name'])[-4:]
            if d < 200 and tail in re.sub(r'\s', '', o['shop_name']) and (best is None or d < best[0]):
                best = (d, o)
        if best:
            o = best[1]
            s['hours'] = (o.get('operating_hours') or '').strip()
            s['officialUrl'] = o.get('url') or ''


def parse_shop_page(t):
    items = []
    for li in re.findall(r'<li class="c-card__row[^"]*"[^>]*data-date="(\d+)"[^>]*>(.*?)</li>', t, re.S):
        date, body = li
        jan = re.search(r'jan_code=(\d+)', body)
        name = re.search(r'<p class="c-card__name">(.*?)</p>', body, re.S)
        stock = re.search(r'<span class="txt_stock">(.*?)</span>', body, re.S)
        cat = re.search(r'<i class="c-card__category[^"]*">(.*?)</i>', body, re.S)
        price = re.search(r'c-card__price--main">([\d,]+)<', body)
        if not (jan and name):
            continue
        st = text(stock.group(1)) if stock else ''
        items.append({
            'jan': jan.group(1), 'name': text(name.group(1)),
            'stock': 'few' if '△' in st else 'ok',
            'cat': text(cat.group(1)) if cat else '',
            'price': int(price.group(1).replace(',', '')) if price else None,
            'month': date[:6],
        })
    upd = re.search(r'最終更新日時：(\d+)年(\d+)月(\d+)日(\d+)時(\d+)分', t)
    updated = '{}-{:0>2}-{:0>2} {:0>2}:{:0>2}'.format(*upd.groups()) if upd else ''
    pages = re.search(r'1 / (\d+)</option>', t)
    return items, updated, int(pages.group(1)) if pages else 1


def fetch_shop_items(code):
    url = f'https://gashapon.jp/shop/shop.php?shop_code={code}'
    t = get(url)
    items, updated, pages = parse_shop_page(t)
    for p in range(2, pages + 1):
        time.sleep(0.4)
        more, _, _ = parse_shop_page(get(f'{url}&paging={p}'))
        items += more
    return items, updated


# ---------- 発売予定 ----------
def fetch_bandai_schedule(ym):
    t = get(f'https://gashapon.jp/schedule/?ym={ym}')
    out = []
    for block in re.split(r'<div class="week">', t)[1:]:
        head = re.search(r'<div class="pg-tit__week">(.*?)<small', block, re.S)
        when = re.sub(r'\s+', '', text(head.group(1))) if head else ''
        for a in re.findall(r'<a class="c-card__link" href="\.\./products/detail\.php\?jan_code=(\d+)"[^>]*>(.*?)</a>', block, re.S):
            jan, body = a
            name = re.search(r'<p class="c-card__name">(.*?)</p>', body, re.S)
            price = re.search(r'c-card__price--main">([\d,]+)<', body)
            cat = re.search(r'<i class="c-card__category[^"]*"[^>]*>(.*?)</i>', body, re.S)
            out.append({
                'maker': 'バンダイ', 'ym': ym, 'when': when or f'{int(ym[4:])}月',
                'name': text(name.group(1)) if name else '', 'price': int(price.group(1).replace(',', '')) if price else None,
                'cat': text(cat.group(1)) if cat else '', 'restock': '再入荷' in body,
                'url': f'https://gashapon.jp/products/detail.php?jan_code={jan}',
            })
    return out


def fetch_tta_calendar(ym):
    t = get(f'https://www.takaratomy-arts.co.jp/items/gacha/calendar/?ym={ym}')
    out = []
    for g in re.findall(r'<div class="group[^"]*"><h3[^>]*>(.*?)</h3><div class="itemWrap">(.*?)</div></div>', t, re.S):
        when = text(g[0])
        for n, name in re.findall(r'<a href="\.\./\.\./item\.html\?n=(\w+)">.*?<p class="black">(.*?)</p></a>', g[1], re.S):
            out.append({'maker': 'タカラトミーアーツ', 'ym': ym, 'when': when, 'name': re.sub(r'\s+', ' ', text(name)),
                        'price': None, 'cat': '', 'restock': False,
                        'url': f'https://www.takaratomy-arts.co.jp/items/item.html?n={n}'})
    return out


def months_ahead(n):
    y, m = NOW.year, NOW.month
    res = []
    for _ in range(n):
        res.append(f'{y}{m:02d}')
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return res


def add_manual_shops(shops):
    """manual_shops.json の店を追加する（在庫なし）。ガシャポンどこ？側に同じ店が載ったら自動で外す"""
    path = os.path.join(BASE, 'manual_shops.json')
    if not os.path.exists(path):
        return
    norm = lambda x: re.sub(r'[\s#＃・]', '', x).lower()
    listed = [(norm(s['name']), s['lat'], s['lng']) for s in shops.values()]
    for i, m in enumerate(json.load(open(path, encoding='utf-8'))['shops']):
        n = norm(m['name'])
        if any((n in ln or ln in n) and dist_m((m['lat'], m['lng']), (la, lo)) < 300 for ln, la, lo in listed):
            print('  追加リストの店がガシャポンどこ？に載ったので省略:', m['name'])
            continue
        sid = 'M' + hashlib.md5(m['name'].encode('utf-8')).hexdigest()[:8]   # 名前から作るので並べ替えても変わらない
        shops[sid] = {
            'id': sid, 'name': m['name'], 'note': m.get('note', ''), 'chain': chain_of(m['name']), 'area': m['area'],
            'address': m['address'], 'tel': m.get('tel', ''), 'lat': m['lat'], 'lng': m['lng'],
            'approx': bool(m.get('approx')), 'hours': m.get('hours', ''), 'url': '', 'srcUrl': m.get('src', ''),
            'updated': '', 'items': [], 'source': 'manual', 'kind': m['kind'],
        }


# ---------- #C-pla 公式の店舗一覧 ----------
CPLA_AREA = 'https://toshin.jpn.com/area/' + urllib.parse.quote('大阪') + '/'


def page_text(t):
    t = re.sub(r'(?s)<(script|style|noscript)\b.*?</\1>', ' ', t)
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', t)))


def fetch_cpla_list():
    """公式一覧（大阪）の {店舗ページURL: 店名}。全ページ読めなければ例外にする"""
    found = {}
    for p in range(1, 21):
        t = get(CPLA_AREA + (f'page/{p}/' if p > 1 else ''))
        cards = re.findall(r'(?s)<a class="shop-item__inner" href="([^"]+)">.*?<div class="shop-item__title">(.*?)</div>', t)
        if not cards:
            raise ValueError(f'{p}ページ目に店舗が見つからない')
        found.update({urllib.parse.unquote(u): text(n) for u, n in cards})
        if f'/page/{p + 1}/' not in t:
            return found
        time.sleep(0.3)
    raise ValueError('ページ数が多すぎる')


def fetch_cpla_detail(url, old):
    """店舗ページから住所と営業時間を読む。住所が前回と同じなら、位置は控えのものを使う"""
    t = page_text(get(urllib.parse.quote(url, safe=':/%')))
    m = re.search(r'〒\s*[\d-]+\s*(.+?)\s*(?:営業時間|TEL|設置ボックス)', t)
    if not m:
        raise ValueError('住所を読み取れない')
    h = re.search(r'営業時間\s*(.{1,80}?)\s*(?:TEL|設置ボックス|高額紙幣)', t)
    addr = m.group(1) if m.group(1).startswith('大阪府') else '大阪府' + m.group(1)   # 府名を省いた店がある
    info = {'address': addr, 'hours': h.group(1) if h else ''}
    if old and old['address'] == info['address']:
        return dict(old, **info)
    hit = json.loads(get('https://msearch.gsi.go.jp/address-search/AddressSearch?q=' + urllib.parse.quote(info['address'].split(' ')[0])))
    if not hit or not hit[0]['properties']['title'].startswith('大阪府'):
        raise ValueError('住所から位置を出せない: ' + info['address'])
    lng, lat = hit[0]['geometry']['coordinates']
    return dict(info, lat=round(lat, 6), lng=round(lng, 6), approx='番' not in hit[0]['properties']['title'])


def area_of(address, pos):
    for area_id, _, city in AREAS:
        if city in address and (area_id != 'umeda' or dist_m(UMEDA, pos) <= UMEDA_RADIUS_M):
            return area_id
    return ''


def add_cpla_shops(shops):
    """公式一覧にあってガシャポンどこ？にない #C-pla を、在庫なしの店として追加する。
    読み取った内容は state/cpla.json に控え、公式サイトが読めない日は控えで表示を続ける"""
    path = os.path.join(BASE, 'state', 'cpla.json')
    cache = json.load(open(path, encoding='utf-8')) if os.path.exists(path) else {}
    try:
        listed = fetch_cpla_list()
        if len(listed) < len(cache) / 2:
            raise ValueError(f'店舗が急に減った（{len(cache)}→{len(listed)}）')
        cache = {u: c for u, c in cache.items() if u in listed}   # 一覧から消えた店は閉店とみなして外す
        for u, name in listed.items():
            old = cache.get(u)
            if old and not area_of(old['address'], (old['lat'], old['lng'])):
                continue   # 対象エリア外と分かっている店は読み直さない
            try:
                cache[u] = dict(fetch_cpla_detail(u, old), name=name)
                if not old:
                    print('  #C-pla公式一覧の新しい店:', name, cache[u]['address'])
            except Exception as e:
                print('  #C-pla店舗ページの読み取りに失敗:', name, e)
            time.sleep(0.3)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(cache, f, ensure_ascii=False, indent=1)
    except Exception as e:
        print('#C-pla公式一覧の取得に失敗。前回の控えを使う:', e)

    # 店名のゆれ（#C-pla の有無、末尾の「店」など）をそろえて、ガシャポンどこ？と同じ店を除く
    def norm(x):
        return re.sub(r'c-pla|[\s#・]|店$', '', unicodedata.normalize('NFKC', x).lower())
    known = {norm(s['name']) for s in shops.values() if s['chain'] == '#C-pla'}
    for u, c in cache.items():
        area = area_of(c['address'], (c['lat'], c['lng']))
        if not area or norm(c['name']) in known:
            continue
        name = c['name'] if 'pla' in c['name'].lower() else '#C-pla ' + c['name']
        sid = 'M' + hashlib.md5(name.encode('utf-8')).hexdigest()[:8]
        shops[sid] = {
            'id': sid, 'name': name, 'note': c.get('note', ''), 'chain': '#C-pla', 'area': area,
            'address': c['address'], 'tel': '', 'lat': c['lat'], 'lng': c['lng'], 'approx': c['approx'],
            'hours': c['hours'], 'url': '', 'srcUrl': urllib.parse.quote(u, safe=':/%'),
            'updated': '', 'items': [], 'source': 'manual', 'kind': '専門店',
        }
        print('  #C-pla公式一覧から追加:', name)


def attach_island_links(shops):
    """gacha_island.json の対応表から、ガチャガチャアイランドの店舗ページへのリンクを付ける（データは取り込まない）"""
    links = json.load(open(os.path.join(BASE, 'gacha_island.json'), encoding='utf-8'))['shops']
    def norm(x):
        return re.sub(r'[\s#・]', '', unicodedata.normalize('NFKC', x).lower())
    table = {norm(k): u for k, u in links.items()}
    for s in shops.values():
        s['islandUrl'] = table.pop(norm(s['name']), '')
    if table:
        print('  ガチャガチャアイランドの対応表で、該当する店がないもの:', list(table.values()))


def main():
    print('店舗を取得中…')
    shops = fetch_shops()
    attach_official_info(shops)
    products = {}
    for code, s in shops.items():
        items, updated = fetch_shop_items(code)
        s['updated'] = updated
        s['items'] = []
        for it in items:
            products.setdefault(it['jan'], {'name': it['name'], 'cat': it['cat'], 'price': it['price'], 'month': it['month']})
            s['items'].append([it['jan'], it['stock']])
        s['source'] = 'gplus'
        s['kind'] = '量販店' if s['chain'] == 'ニトリ' else '専門店'
        print(f"  {s['name']}: {len(items)}件")
        time.sleep(0.4)
    add_cpla_shops(shops)
    add_manual_shops(shops)
    attach_island_links(shops)

    # 新入荷：過去のどのスナップショットにもなかった「店×商品」だけを新入荷とする。
    # 前回分だけと比べると、在庫一覧から一時的に消えて戻った商品まで新入荷になってしまうため（2026-11-26に修正）。
    # これまでに見えた「店×商品」は state/seen.json に蓄積する（GitHub Actions でも引き継げるように）。
    # seen.json がなければ、snapshots/ から作り直す。
    state_path = os.path.join(BASE, 'state', 'seen.json')
    if os.path.exists(state_path):
        st = json.load(open(state_path, encoding='utf-8'))
        seen, shop_seen, baseline = st['keys'], set(st['shops']), st['baseline']
    else:
        snaps = sorted(glob.glob(os.path.join(BASE, 'snapshots', '*.json')))
        first_day = os.path.basename(snaps[0])[:8] if snaps else ''
        seen, shop_seen = {}, set()   # key -> 初めて見えた日（基準分は ''）
        baseline = f'{first_day[:4]}-{first_day[4:6]}-{first_day[6:8]}' if snaps else ''
        for path in snaps:
            snap_old = json.load(open(path, encoding='utf-8'))
            d = os.path.basename(path)[:8]
            day_mark = '' if d == first_day else f'{d[:4]}-{d[4:6]}-{d[6:8]}'   # 初日に見えたものは基準
            for s in snap_old.get('shops', []):
                mark = day_mark if s['id'] in shop_seen else ''
                for jan, _ in s.get('items', []):
                    seen.setdefault(f"{s['id']}:{jan}", mark)
                if s.get('items'):
                    shop_seen.add(s['id'])
    today = NOW.strftime('%Y-%m-%d')
    first_run = not baseline
    baseline = baseline or today
    for code, s in shops.items():
        # 新しく載った店は、その店の初回の在庫を基準扱いにする（全商品が新入荷になるのを防ぐ）
        mark = today if (not first_run and code in shop_seen) else ''
        for jan, _ in s['items']:
            seen.setdefault(f'{code}:{jan}', mark)
        if s['items']:
            shop_seen.add(code)
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    with open(state_path, 'w', encoding='utf-8') as f:
        json.dump({'baseline': baseline, 'shops': sorted(shop_seen), 'keys': seen}, f, ensure_ascii=False, separators=(',', ':'))
    current_keys = {f'{c}:{j}' for c, s in shops.items() for j, _ in s['items']}
    first_seen = {k: v for k, v in seen.items() if k in current_keys}

    print('発売予定を取得中…')
    upcoming = []
    for ym in months_ahead(3):
        try:
            upcoming += fetch_bandai_schedule(ym)
        except Exception as e:
            print('  バンダイ', ym, '失敗:', e)
        try:
            upcoming += fetch_tta_calendar(ym)
        except Exception as e:
            print('  タカラトミーアーツ', ym, '失敗:', e)
        time.sleep(0.4)

    data = {
        'generated': NOW.strftime('%Y-%m-%d %H:%M'),
        'baseline': baseline,
        'areas': [{'id': a, 'label': l} for a, l, _ in AREAS],
        'shops': list(shops.values()),
        'products': products,
        'firstSeen': {k: v for k, v in first_seen.items() if v},
        'upcoming': upcoming,
    }
    os.makedirs(os.path.join(BASE, 'site'), exist_ok=True)
    os.makedirs(os.path.join(BASE, 'snapshots'), exist_ok=True)
    with open(os.path.join(BASE, 'site', 'data.json'), 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
    snap = dict(data, firstSeen=first_seen)
    with open(os.path.join(BASE, 'snapshots', NOW.strftime('%Y%m%d_%H%M') + '.json'), 'w', encoding='utf-8') as f:
        json.dump(snap, f, ensure_ascii=False, separators=(',', ':'))
    print(f"完了: 店舗{len(shops)} / 商品{len(products)} / 発売予定{len(upcoming)} / 新入荷{len(data['firstSeen'])}")


if __name__ == '__main__':
    main()
