# 夜明け・日暮れに上がる Falcon 9 / Electron の、射場の真上の風の予報（高さ50〜260km）を貯める。
# 取得元＝NOAA WFS（WAM-IPE）。6時間ごとに出て約48時間先まであり、配布元には前日と当日の分しか残らない。
# 使える回を全部残す（どの回の予報が当たるかを後で比べるため）。一度保存した回は書き換えない＝打上げ前の予測の証拠になる。
# 打上げ時刻が変わったら、新しい時刻の分を足す（前の時刻の分も残す）。
import datetime as dt, json, math, os, re, struct, sys, urllib.request
import numpy as np

B = 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/wfs/prod/'
OUT = 'data/upper_wind'
UTC = dt.timezone.utc


def get(u, a=None, m=None):
    h = {'User-Agent': 'Mozilla/5.0'}
    if m:
        h['Range'] = f'bytes={a}-{a + m - 1}'
    with urllib.request.urlopen(urllib.request.Request(u, headers=h), timeout=90) as r:
        if m and r.status != 206:
            raise OSError(f'部分取得ができない {r.status}')
        return r.read()


def sun_el(t, la, lo):
    n = (t - dt.datetime(2000, 1, 1, 12, tzinfo=UTC)).total_seconds() / 86400
    g = math.radians(357.528 + .9856003 * n)
    L = math.radians(280.46 + .9856474 * n + 1.915 * math.sin(g) + .02 * math.sin(2 * g))
    e = math.radians(23.439)
    ra, de = math.atan2(math.cos(e) * math.sin(L), math.cos(L)), math.asin(math.sin(e) * math.sin(L))
    H = math.radians((280.46062 + 360.98564737 * n + lo) % 360) - ra
    p = math.radians(la)
    return math.degrees(math.asin(math.sin(p) * math.sin(de) + math.cos(p) * math.cos(de) * math.cos(H)))


def header(b):
    """netCDF classic（CDF-1/2）の見出し。戻り値＝変数名→（次元, 始まりの位置）"""
    p = 4
    def i4():
        nonlocal p
        p += 4
        return struct.unpack('>i', b[p - 4:p])[0]
    def name():
        nonlocal p
        n = i4(); s = b[p:p + n].decode(); p += (n + 3) // 4 * 4
        return s
    size = {1: 1, 2: 1, 3: 2, 4: 4, 5: 4, 6: 8}
    def atts():
        nonlocal p
        i4()
        for _ in range(i4()):
            name(); t = i4(); m = i4(); p += (m * size[t] + 3) // 4 * 4
    if b[:3] != b'CDF' or b[3] not in (1, 2):
        raise OSError('netCDF の形式が変わった')
    i4(); i4()
    D = [(name(), i4()) for _ in range(i4())]
    atts(); i4(); V = {}
    for _ in range(i4()):
        k = name(); ds = [i4() for _ in range(i4())]; atts(); t = i4(); i4()
        if b[3] == 1:
            bg = i4()
        else:
            bg = struct.unpack('>q', b[p:p + 8])[0]; p += 8
        V[k] = ([D[q][1] for q in ds], bg, t)
    return V


def column(u, la, lo):
    V = header(get(u, 0, 40000))
    arr = lambda k, n: np.frombuffer(get(u, V[k][1], n * 4), '>f4').astype(float)
    if any(V[k][2] != 5 for k in ('lat', 'lon', 'height', 'u_neutral', 'v_neutral')):
        raise OSError('変数の型が変わった')
    a, o = arr('lat', V['lat'][0][0]), arr('lon', V['lon'][0][0])
    nz = [n for n in V['u_neutral'][0] if n not in (0, len(a), len(o))][0]
    i = min(max(int(np.searchsorted(a, la)) - 1, 0), len(a) - 2); y = (la - a[i]) / (a[i + 1] - a[i])
    x = ((lo - o[0]) % 360) / (o[1] - o[0]); j = int(x) % len(o); x -= int(x); j2 = (j + 1) % len(o)
    c = []
    for k in ('height', 'u_neutral', 'v_neutral'):
        q = arr(k, nz * len(a) * len(o)).reshape(nz, len(a), len(o))
        c.append((q[:, i, j] * (1 - x) + q[:, i, j2] * x) * (1 - y) + (q[:, i + 1, j] * (1 - x) + q[:, i + 1, j2] * x) * y)
    h = c[0] / 1000 if c[0].max() > 5000 else c[0]
    w = [[round(float(v), 2) for v in z] for z in zip(h, c[1], c[2]) if 50 < z[0] < 260]
    if len(w) < 30 or not np.isfinite(np.array(w)).all() or np.abs(np.array(w)[:, 1:]).max() > 900:
        raise OSError('風の値がおかしい')
    return w


def main(src='data/launches.json'):
    now = dt.datetime.now(UTC); lists = {}; bad = 0
    os.makedirs(OUT, exist_ok=True)
    for L in json.load(open(src, encoding='utf-8'))['launches']:
        try:
            net = dt.datetime.fromisoformat(L['net'].replace('Z', '+00:00')); la, lo = float(L['lat']), float(L['lon'])
        except (KeyError, TypeError, ValueError):
            continue
        if not re.match(r'Falcon 9|Electron', L.get('rocket') or '') or not now - dt.timedelta(hours=30) < net < now + dt.timedelta(hours=49):
            continue
        el = sun_el(net, la, lo)
        if not -25 < el < 3:   # クラゲが光りうる時間帯だけ
            continue
        t = net.replace(minute=net.minute // 10 * 10, second=0, microsecond=0); key = t.strftime('%Y-%m-%dT%H:%MZ')
        p = f"{OUT}/{L['id']}.json"
        O = json.load(open(p, encoding='utf-8')) if os.path.exists(p) else dict(id=L['id'], source=B, columns=['高さ km', '東向き m/s', '北向き m/s'], valid={})
        S = O['valid'].setdefault(key, {}); n0 = len(S)
        r0 = t.replace(hour=t.hour // 6 * 6, minute=0)
        for k in range(-1, 9):
            r = r0 - dt.timedelta(hours=6 * k); lead = (t - r).total_seconds() / 3600; rk = r.strftime('%Y-%m-%dT%HZ')
            if rk in S or not -2.8 < lead <= 48 or r > now or r < now - dt.timedelta(hours=60):
                continue
            d = f'{B}wfs.{r:%Y%m%d/%H}/'; f = f'wfs.t{r:%H}z.wam10.{t:%Y%m%d_%H%M%S}.nc'
            if d not in lists:
                try:
                    lists[d] = get(d).decode('utf-8', 'replace')
                except Exception as e:   # まだ出ていない・もう消えた回
                    lists[d] = ''; print('  一覧なし', rk, repr(e)[:60])
            m = re.search(re.escape(f) + r'".*?(\d\d-\w{3}-\d{4} \d\d:\d\d)', lists[d])
            if not m:
                continue
            try:
                S[rk] = dict(lead_h=round(lead, 1), published=m[1], saved=dt.datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ'), wind=column(d + f, la, lo))
            except Exception as e:
                bad += 1; print('  取れない', rk, repr(e)[:100])
        O.update(name=L['name'], net=L['net'], lat=la, lon=lo)
        print(L['name'], key, f'太陽 {el:.0f}°', f'{len(S)} 回（今回 +{len(S) - n0}）')
        if len(S) > n0:
            with open(p + '.tmp', 'w', encoding='utf-8') as h:
                json.dump(O, h, ensure_ascii=False, separators=(',', ':'))
            os.replace(p + '.tmp', p)
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main(*sys.argv[1:]))
