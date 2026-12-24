# 打上げ時刻の気象を Open-Meteo から取って保存する（v3.68.169・2026-12-24 作り直し）。
#   python fetch_launch_weather.py ground [便の上限] … 地上（雲量・降水・風）＝archive-api（再解析 ERA5）→ data/launch_weather.json
#   python fetch_launch_weather.py wind   [便の上限] … 高層風（9×9地点×6段）＝historical-forecast-api（ECMWF・無ければ GFS・2024-04-01 以降）→ data/launch_wind.json
#   python fetch_launch_weather.py all              … 地上を全部 → 高層風を全部
# GitHub（Get_LAUNCHES の update_launch_wind.yml）では環境変数 WX_DATA＝置き場・WX_REQ＝1回の実行で使う問い合わせの数を渡す。同じファイルを両方に置く（直したら両方）。
# キーは「射場の緯度,経度（小数3桁）,打上げ時刻にいちばん近い1時間（UTC）」＝アプリの SKY の控えのキーと同じ。
# 対象＝過去アーカイブ（Get_LAUNCHES の data/past/<年>.json）の便＋HAZARD AREA HISTORY の iQPS 便。取ってあるキーは飛ばす（いつ止めても続きから）。
# 同じ射場で14日以内の便は1回の問い合わせにまとめる（Open-Meteo は14日ぶんまで1回と数える）。
# 無料の上限は1分600・1時間5,000・1日10,000回ぶん。アプリ（SKY）も同じ回線で使うので、少し残して自分で待つ。429 が来たら待って続ける。
import json, math, os, sys, threading, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get('WX_DATA') or os.path.join(HERE, '..', 'data')
REQ = int(os.environ.get('WX_REQ') or 0)   # 0＝全部取り終わるまで
RAW = 'https://raw.githubusercontent.com/iqpslover-byte/Get_LAUNCHES/main/data/past/'
LC1 = (-39.262833, 177.864469)   # 打上げ情報の LC-1 の座標（HAZARD AREA HISTORY の便はこの射場）


LIM = ((60, 480), (3600, 4300), (86400, 8800))   # (秒, その間に使ってよい回数ぶん)
class DayLimit(Exception):
    pass


_lock = threading.Lock()
_used = []   # (時刻, 回数ぶん)


def log(*a):
    print(datetime.now().strftime('%m-%d %H:%M'), *a, flush=True)


def spend(w):
    while True:
        wait = 0
        with _lock:
            now = time.time()
            _used[:] = [q for q in _used if now - q[0] < 86400]
            for sec, cap in LIM:
                q = [x for x in _used if now - x[0] < sec]
                if q and sum(x[1] for x in q) + w > cap:
                    wait = max(wait, q[0][0] + sec - now + 1)
            if not wait:
                _used.append((now, w))
                return
        if wait > 120:
            log('上限の手前・待つ', round(wait / 60), '分')
        time.sleep(wait)


def get(u, w=0):
    """w＝回数ぶん（0＝Open-Meteo 以外）。429 は待って続ける。400 は None、ほかの失敗は3回まで"""
    n = 0
    while True:
        if w:
            spend(w)
        try:
            req = urllib.request.Request(u, headers={'User-Agent': 'launch-weather-archive'})
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            t = e.read().decode('utf-8', 'replace')[:200]
            if e.code == 429:
                if REQ and 'inute' not in t and 'ourly' not in t:   # 1日の上限＝GitHub では待たずに翌日の実行へ
                    raise DayLimit(t)
                sec = 70 if 'inute' in t else 3700 if 'ourly' in t else 6 * 3600
                log('429', t, '→', sec // 60, '分待つ')
                time.sleep(sec)
                continue
            if e.code == 400:
                log('400', t)
                return None
            err = e
        except Exception as e:
            err = e
        n += 1
        if n >= 3:
            log('失敗', repr(err)[:120])
            if not w:
                raise err
            return None
        time.sleep(20 * n)


def hour_of(utc):   # 1970年より前も扱う（Windows の time.gmtime は負の時刻で止まる）
    t = datetime.strptime(utc[:16], '%Y-%m-%dT%H:%M') + timedelta(minutes=30)
    return t.strftime('%Y-%m-%dT%H:00')


def targets():
    out = []   # (優先, 緯度, 経度, UTC)
    p = os.path.join(DATA, 'qps_hazard_history.json')
    if os.path.exists(p):
        for L in json.load(open(p, encoding='utf-8'))['launches']:
            out.append((0, LC1[0], LC1[1], L['utc']))
    st = get(RAW + '_state.json')
    for y in sorted(st['years'], reverse=True):
        for x in get(RAW + y + '.json')['launches'][::-1]:
            try:
                out.append((0 if 'iQPS' in x['name'] else 1, float(x['lat']), float(x['lon']), x['net']))
            except Exception:
                pass
    out.sort(key=lambda t: t[0])
    return out


def key_of(la, lo, utc):
    return '%.3f,%.3f,%s' % (la, lo, hour_of(utc))


def load(name, init):
    p = os.path.join(DATA, name)
    return json.load(open(p, encoding='utf-8')) if os.path.exists(p) else init


def save(name, d):   # 書きかけで止まっても壊れないよう、別名に書いてから入れ替える
    p = os.path.join(DATA, name)
    with open(p + '.tmp', 'w', encoding='utf-8', newline='\n') as f:
        f.write('{"v":1,"src":%s,"launches":{\n' % json.dumps(d['src'], ensure_ascii=False))
        f.write(',\n'.join('%s:%s' % (json.dumps(k), json.dumps(v, separators=(',', ':'))) for k, v in d['launches'].items()))
        f.write('\n}}\n')
    for i in range(10):
        try:
            os.replace(p + '.tmp', p)
            return
        except PermissionError:
            time.sleep(1)
    raise RuntimeError('書き込めない ' + p)


def groups(L, cap, since=''):
    """まだ無い便を、同じ射場・14日以内ごとにまとめる。並びは targets の順（iQPS → 新しい順）"""
    todo, seen = [], set()
    for _, la, lo, utc in targets():
        k = key_of(la, lo, utc)
        hh = k.split(',')[2]
        if k not in L and k not in seen and hh >= since:
            seen.add(k)
            todo.append((k, la, lo, hh))
    todo = todo[:cap]
    out, pads = [], {}
    for q in todo:
        pads.setdefault(q[0].rsplit(',', 1)[0], []).append(q)
    rank = {q[0]: i for i, q in enumerate(todo)}
    for v in pads.values():
        g = []
        for q in sorted(v, key=lambda q: q[3], reverse=True):
            if g and (datetime.fromisoformat(g[0][3][:10]) - datetime.fromisoformat(q[3][:10])).days > 13:
                out.append(g)
                g = []
            g.append(q)
        out.append(g)
    out.sort(key=lambda g: min(rank[q[0]] for q in g))
    log('残り', len(todo), '便・問い合わせ', len(out), '回')
    return out


GV = ['cloud_cover', 'cloud_cover_low', 'cloud_cover_mid', 'cloud_cover_high', 'precipitation', 'wind_speed_10m', 'wind_direction_10m']
GK = ['cc', 'lo', 'mid', 'hi', 'pr', 'ws', 'wd']


def ground1(g):
    """1まとまりぶん。戻り＝(取れた {キー: 値}, 取れなかった便)"""
    got, left = {}, list(g)
    for host, path in (('archive-api.open-meteo.com', '/v1/archive'), ('historical-forecast-api.open-meteo.com', '/v1/forecast')):
        if host.startswith('hist') and left[0][3] < '2021':   # こちらは2021年ごろから
            break
        u = 'https://%s%s?latitude=%.4f&longitude=%.4f&start_date=%s&end_date=%s&hourly=%s&wind_speed_unit=ms&timezone=GMT' % (host, path, g[0][1], g[0][2], left[-1][3][:10], left[0][3][:10], ','.join(GV))
        H = (get(u, 1) or {}).get('hourly') or {}
        T = {t: i for i, t in enumerate(H.get('time') or [])}
        rest = []
        for q in left:
            r = {kk: H[v][T[q[3]]] for kk, v in zip(GK, GV) if q[3] in T and H.get(v) and H[v][T[q[3]]] is not None}
            if len(r) >= 3:
                got[q[0]] = r
            else:
                rest.append(q)
        left = rest
        if not left:
            break
    return got, left


def ground(cap=10**9):
    d = load('launch_weather.json', {'src': 'Open-Meteo archive-api（再解析 ERA5・直近は historical-forecast-api）・打上げ時刻にいちばん近い1時間・風速 m/s', 'launches': {}})
    L = d['launches']
    new = 0
    miss = []
    G = groups(L, cap)
    with ThreadPoolExecutor(4) as ex:   # 1回に6秒前後かかるので4つ同時（上限は spend が守る）
        for n, (got, left) in enumerate(ex.map(ground1, G)):
            L.update(got)
            new += len(got)
            miss += [q[0] for q in left]
            if n % 50 == 49:
                save('launch_weather.json', d)
                log('地上', new, '問い合わせ', n + 1, '/', len(G), G[n][0][3])
    save('launch_weather.json', d)
    log('地上 完了 新規', new, '取れず', len(miss), miss[:20], '合計', len(L))


LV = [850, 500, 300, 250, 200, 100]
WW = 98   # 1回＝81地点×（12項目÷10）


def wind(cap=10**9):
    d = load('launch_wind.json', {'src': 'Open-Meteo historical-forecast-api（ECMWF IFS 0.25°・無ければ GFS）・射場を中心に9×9地点×6段（850/500/300/250/200/100hPa）・風速 m/s と風向（吹いてくる方位°）', 'launches': {}})
    L = d['launches']
    new = 0
    miss = []
    N, D = 9, 1.0
    vs = ','.join('wind_speed_%dhPa,wind_direction_%dhPa' % (v, v) for v in LV)
    G = groups(L, cap, '2024-04-01')
    total = sum(map(len, G))
    stop = ''
    for g in G:
        if REQ and len(_used) + 2 > REQ:
            stop = '今日の分まで'
            break
        la, lo = g[0][1], g[0][2]
        Dlo = D / max(0.2, math.cos(la * math.pi / 180))
        la0 = la - (N - 1) / 2 * D
        lo0 = lo - (N - 1) / 2 * Dlo
        LA = []
        LO = []
        for i in range(N):
            for jj in range(N):
                LA.append('%.2f' % max(-89.9, min(89.9, la0 + i * D)))
                LO.append('%.2f' % ((((lo0 + jj * Dlo) + 540) % 360) - 180))
        left = list(g)
        for model in ('ecmwf_ifs025', 'gfs_seamless'):
            u = ('https://historical-forecast-api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&hourly=%s&models=%s&wind_speed_unit=ms&timezone=GMT&start_date=%s&end_date=%s'
                 % (','.join(LA), ','.join(LO), vs, model, left[-1][3][:10], left[0][3][:10]))
            try:
                j = get(u, WW)
            except DayLimit as e:
                stop = '1日の上限 ' + str(e)
                break
            if not isinstance(j, list) or len(j) != N * N:
                continue
            T = {t: i for i, t in enumerate(j[0]['hourly']['time'])}
            rest = []
            for q in left:
                r = {'m': 'GFS' if model == 'gfs_seamless' else 'ECMWF'}
                i = T.get(q[3])
                try:
                    for v in LV:
                        r['s%d' % v] = [round(p['hourly']['wind_speed_%dhPa' % v][i], 1) for p in j]
                        r['d%d' % v] = [int(round(p['hourly']['wind_direction_%dhPa' % v][i])) for p in j]
                    L[q[0]] = r
                    new += 1
                except (TypeError, KeyError):   # 値が空
                    rest.append(q)
            left = rest
            if not left:
                break
        if stop:
            break
        miss += [q[0] for q in left]
        save('launch_wind.json', d)
        log('高層風', new, g[0][3], len(g), '便')
    save('launch_wind.json', d)
    log('高層風', stop or '最後まで', '新規', new, '取れず', len(miss), miss[:20], '残り', total - new, '合計', len(L))
    if REQ:   # 進み具合。故障と「上限で今日はここまで」を見分ける
        with open(os.path.join(DATA, '_wind_state.json'), 'w', encoding='utf-8', newline='\n') as f:
            json.dump({'updated': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'result': stop or '最後まで', 'new': new, 'requests': len(_used), 'missing': miss, 'left': total - new, 'count': len(L)}, f, ensure_ascii=False, indent=1)


if __name__ == '__main__':
    a = sys.argv[1:] + ['']
    cap = int(a[1]) if a[1] else 10**9
    if a[0] in ('ground', 'all'):
        ground(cap)
    if a[0] in ('wind', 'all'):
        wind(cap)
    if a[0] not in ('ground', 'wind', 'all'):
        print('使い方: ground | wind | all [便の上限]')
