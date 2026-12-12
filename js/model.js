/*
 * 몇 분 일찍? — 계산 모듈 (화면 코드 없음)
 *
 * 브라우저 콘솔에서 바로 시험할 수 있습니다.
 *   MBI.useModel(모델json)            // app.js가 시작할 때 한 번 호출
 *   const r = MBI.route('143')
 *   MBI.ratio(r, '0.9', 7.5, {precip: 0.8, snow: 14, temp: -1})
 *   MBI.computeAlarm({arrive: '08:50', prep: 40}, r, forecast.hours)
 *   MBI.computeTrip({fromStop: '광화문', toStop: '시청', arrive: '08:50', prep: 40}, forecast.hours)
 *   MBI.computeTrip({travel: 'car', carDrive: 35, carPark: 5, arrive: '08:50', prep: 40}, forecast.hours)
 *
 * 약속
 *   w : 날씨 {precip, snow, temp} 하나, 또는 forecast.json의 hours 객체({"6": {...}, "7": {...}})
 *       hours를 넘기면 출발 시각에 맞는 시간의 날씨를 골라 씁니다(시간 사이는 보간).
 *   q : '0.9'(보통 날) 또는 '0.99'(중요한 날). '0.5'는 보통 걸리는 시간, 'habit'은 평소 알람용 여유.
 *   시각은 모두 0시부터 센 분입니다. 08:50 → 530
 */
(function (root) {
  'use strict';

  let MODEL = null;

  const RULES = {
    iterations: 10,        // 출발 시각을 다시 계산하는 횟수
    sameWithin: 3,         // 평소와 3분 미만 차이면 평소 알람
    extremeShift: 90,      // 90분 넘게 당기면 대체 경로·이동 미루기 제안
    altRatio: 1.15,        // 지연 배율이 이보다 클 때만 대체 경로 제안
    altGain: 3,            // 대체 경로로 3분 이상 더 잘 수 있을 때만
    staleHours: 6,         // 예보 발표 후 6시간이 지나면 '오래된 예보'로 표시 (계산은 새 예보가 올 때까지 마지막 예보로)
  };
  const CLEAR = { precip: 0, snow: 0, temp: 5 };

  let STOPS = null;   // 정류장 이름 → [{ri: 노선 번호, di: 방향 번호, k: 그 방향에서 몇 번째}]

  /** model.json을 씀. 따로 학습하지 않은 노선(전 노선)은 종류별 평균 예측표와 기본값을 채워 넣음 */
  function useModel(model) {
    if (!model || !model.grid || !Array.isArray(model.routes)) throw new Error('model.json 형식이 아닙니다');
    const groups = model.groups || {};
    for (const rt of model.routes) {
      if (!rt.table) {
        const g = groups[rt.type] || groups['기본'];
        if (!g) throw new Error(rt.id + ' 노선에 쓸 예측표가 없습니다');
        rt.table = g.table;
        rt.habit_ratio = g.habit_ratio;
        rt.group = groups[rt.type] ? rt.type : '기본';
      }
      if (!rt.hour_ratio) rt.hour_ratio = model.default_hour_ratio;
      if (rt.walk == null) rt.walk = model.default_walk ?? 10;
      if (!rt.no) rt.no = String(rt.id);
    }
    MODEL = model;
    STOPS = null;
    NAMES = null;
    return model;
  }

  function route(id) {
    if (!MODEL) throw new Error('먼저 MBI.useModel(model)을 호출하세요');
    return MODEL.routes.find(r => r.id === String(id)) || MODEL.routes[0];
  }

  // ── 정류장 ──────────────────────────────────────────────
  // model.json 노선의 dirs (방향마다 하나)
  //   {name:'○○ 방면', s:[이름 번호, 위치×100, ...]}  ← train_model.py가 만드는 압축 형식 (이름은 model.stop_names)
  //   {name:'○○ 방면', stops:[[정류장 이름, 위치], ...]} ← 풀어 쓴 형식
  //   위치는 실제 노선(fetch_routes.py)이면 첫 정류장부터 km, 예시 노선이면 분.
  //   t:[누적 초, ...]가 있으면(서울 노선, TOPIS 구간별 실제 평균 운행시간 — train_model.py attach_sections)
  //     구간 버스 시간 = base × (t[도착] − t[출발]) / (t_way × 60)
  //   없으면 거리 비율로
  //     구간 버스 시간 = base × (도착 위치 − 출발 위치) / (km 또는 그 방향 마지막 위치)
  /** 노선의 방향별 정류장 [{name, stops:[{name, pos}]}] (옛 model.json의 stops·from·to도 읽음). 한 번 풀면 기억함 */
  function dirsOf(rt) {
    if (rt._dirs) return rt._dirs;
    const mk = list => list.map(([name, pos]) => ({ name, pos: +pos }));
    const names = (MODEL && MODEL.stop_names) || [];
    let out;
    if (Array.isArray(rt.dirs) && rt.dirs.length) {
      out = rt.dirs.map(d => {
        const t = Array.isArray(d.t) ? d.t : null;
        if (!d.s) return { name: d.name || '', stops: mk(d.stops), t };
        const stops = [];
        for (let i = 0; i < d.s.length; i += 2) stops.push({ name: names[d.s[i]], pos: d.s[i + 1] / 100 });
        return { name: d.name || '', stops, t: t && t.length === stops.length ? t : null };
      });
    } else if (Array.isArray(rt.stops) && rt.stops.length >= 2) out = [{ name: '', stops: mk(rt.stops) }];
    else out = [{ name: '', stops: [{ name: rt.from, pos: 0 }, { name: rt.to, pos: rt.base }] }];
    Object.defineProperty(rt, '_dirs', { value: out, enumerable: false, writable: true });
    return out;
  }
  function stopIndex() {
    if (STOPS) return STOPS;
    STOPS = new Map();
    MODEL.routes.forEach((rt, ri) => dirsOf(rt).forEach((d, di) => d.stops.forEach((s, k) => {
      if (!STOPS.has(s.name)) STOPS.set(s.name, []);
      STOPS.get(s.name).push({ ri, di, k });
    })));
    return STOPS;
  }
  const byKo = new Intl.Collator('ko').compare;   // localeCompare보다 훨씬 빠름 (전 노선이면 정류장 2만 곳 넘음)
  let NAMES = null;   // 가나다순 정류장 이름 (한 번 정렬해 두고 씀)
  /** 모든 노선의 정류장 이름 (가나다순, 중복 없음) */
  function stopNames() {
    return NAMES || (NAMES = [...stopIndex().keys()].sort(byKo));
  }
  /** 그 정류장을 지나는 노선 수 */
  function routeCount(name) {
    const occ = stopIndex().get(name);
    return occ ? new Set(occ.map(o => o.ri)).size : 0;
  }
  /** from에서 타서 갈 수 있는 정류장 이름 (가나다순) */
  function reachableFrom(from) {
    const set = new Set();
    for (const { ri, di, k } of stopIndex().get(from) || []) {
      const st = dirsOf(MODEL.routes[ri])[di].stops;
      for (let j = k + 1; j < st.length; j++) if (st[j].name !== from) set.add(st[j].name);
    }
    return [...set].sort(byKo);
  }
  /** 정류장 이름 찾기 (띄어쓰기·대소문자 무시). 같은 이름 > 앞이 같은 이름 > 들어 있는 이름, 그다음 지나는 노선이 많은 순.
   *  within을 주면 그 이름들 안에서만 찾음 (도착 정류장 고를 때) */
  function searchStops(query, limit, within) {
    const norm = v => String(v || '').replace(/\s+/g, '').toLowerCase();
    const q = norm(query);
    const pool = within || [...stopIndex().keys()];
    const hits = [];
    for (const name of pool) {
      const n = norm(name);
      const at = q ? n.indexOf(q) : 0;
      if (at < 0) continue;
      hits.push({ name, rank: !q ? 2 : n === q ? 0 : at === 0 ? 1 : 2, count: routeCount(name) });
    }
    hits.sort((a, b) => (a.rank - b.rank) || (b.count - a.count) || byKo(a.name, b.name));
    return hits.slice(0, limit || 20);
  }
  /** from → to를 순서대로 지나는 노선마다 그 구간만 떼어 낸 노선 객체 (한 노선에 두 방향이 다 맞으면 짧은 쪽).
   *  예측표·시간대 비율·habit_ratio는 노선 것을 그대로 쓰고,
   *  버스 시간(base)과 지하철 시간은 구간 비율만큼 줄입니다.
   *  구간 비율은 실제 구간 운행시간(t)이 있으면 그 시간 비율, 없으면 거리 비율 (timed로 구분). */
  function routesBetween(from, to) {
    const best = new Map();   // ri → {d, i, j, frac}
    for (const { ri, di, k: i } of stopIndex().get(from) || []) {
      const rt = MODEL.routes[ri], d = dirsOf(rt)[di];
      let j = -1;
      for (let x = i + 1; x < d.stops.length; x++) if (d.stops[x].name === to) { j = x; break; }
      if (j < 0) continue;
      const timed = !!(d.t && +rt.t_way > 0);
      const frac = timed
        ? Math.max(0, d.t[j] - d.t[i]) / (rt.t_way * 60)
        : Math.max(0, d.stops[j].pos - d.stops[i].pos) / (+rt.km || d.stops[d.stops.length - 1].pos || 1);
      const cur = best.get(ri);
      if (!cur || frac < cur.frac) best.set(ri, { d, i, j, frac, timed });
    }
    const out = [];
    for (const [ri, { d, i, j, frac, timed }] of best) {
      const rt = MODEL.routes[ri];
      const seg = Object.assign({}, rt, {
        base: Math.max(1, Math.round(rt.base * frac * 10) / 10),
        from, to, routeFrom: rt.from, routeTo: rt.to, dir: d.name, stopCount: j - i, fraction: frac, timed,
      });
      if (rt.alt) seg.alt = Object.assign({}, rt.alt, { ride: Math.max(1, Math.round(rt.alt.ride * frac)) });
      out.push(seg);
    }
    return out;
  }
  // ── 자가용 ──────────────────────────────────────────────
  // model.json의 car(자동차 이동 기록으로 따로 학습한 예측표)에 사용자가 넣은 시간을 얹은 '노선' 하나.
  //   carDrive : 평소(맑은 날) 그 시각에 운전하면 걸리는 시간(분)
  //   carPark  : 주차하고 걸어 들어가는 시간(분) → walk 자리
  //   base는 carDrive가 평소 출발 시각의 시간대 비율이 들어간 값이라 보고 그만큼 나눠서 잡음
  const hasCar = () => !!(MODEL && MODEL.car && MODEL.car.table);
  function carRoute(settings) {
    if (!hasCar()) return null;
    const c = MODEL.car;
    const drive = Math.max(1, +settings.carDrive || 30);
    const park = Math.max(0, Math.round(+settings.carPark || 0));
    const arrive = toMin(settings.arrive);
    const hr = hourRatio(c, (arrive - park - drive) / 60);
    return Object.assign({}, c, {
      id: 'car', no: '자가용', base: Math.round(drive / hr * 10) / 10, walk: park, drive,
      from: settings.carFrom || c.from || '집', to: settings.carTo || c.to || '회사', alt: null, stopCount: 0,
    });
  }
  /** 눈 치우기·성에 제거 시간 (분). model.car.clear 규칙 */
  function clearMinutes(rt, wx) {
    const c = rt.clear;
    if (!c || !wx) return 0;
    if (wx.snow >= c.heavy_snow) return c.heavy_min;
    if (wx.snow >= c.snow) return c.snow_min;
    if (wx.temp <= c.frost_temp) return c.frost_min;
    return 0;
  }

  /** 출발·도착 정류장으로 버스를 골라 알람 계산.
   *  후보마다 computeAlarm을 돌려 가장 늦게 일어나도 되는 버스를 고릅니다
   *  (같으면 평소 알람이 늦은 버스, 그다음 정류장 수가 적은 버스).
   *  habit은 맑은 날 기준으로 고른 버스(= 평소에 타는 버스).
   *  결과: {rt, r, habit, cands:[{rt, r}], switched} 또는 갈 수 있는 버스가 없으면 null */
  function computeTrip(settings, w) {
    if (settings.travel === 'car' && hasCar()) {
      const rt = carRoute(settings), r = computeAlarm(settings, rt, w), c = { rt, r };
      return { rt, r, habit: c, cands: [c], switched: false };
    }
    const segs = routesBetween(settings.fromStop, settings.toStop);
    if (!segs.length) return null;
    const cands = segs.map(rt => ({ rt, r: computeAlarm(settings, rt, w) }));
    const better = key => (a, b) => (b.r[key] - a.r[key]) || (b.r.usualAlarm - a.r.usualAlarm) || (a.rt.stopCount - b.rt.stopCount);
    const best = cands.slice().sort(better('alarm'))[0];
    const habit = cands.slice().sort(better('usualAlarm'))[0];
    return { rt: best.rt, r: best.r, habit, cands, switched: best.rt.id !== habit.rt.id };
  }

  // ── 시각 도우미 ─────────────────────────────────────────
  function toMin(hhmm) {
    if (typeof hhmm === 'number') return hhmm;
    const m = /^(\d{1,2}):(\d{2})$/.exec(String(hhmm || '').trim());
    if (!m) return NaN;
    return Number(m[1]) * 60 + Number(m[2]);
  }
  function fmt(min) {
    const m = ((Math.round(min) % 1440) + 1440) % 1440;
    return String(Math.floor(m / 60)).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0');
  }

  // ── 날씨 고르기 ─────────────────────────────────────────
  function isHours(w) {
    return w && typeof w === 'object' && !('snow' in w) && !('precip' in w) && Object.keys(w).some(k => /^\d+$/.test(k));
  }
  // hour는 소수 가능(7.5 = 7시 30분). 키 h의 값은 h시 정각 값으로 보고 사이를 보간.
  function weatherAt(w, hour) {
    if (!w) return null;
    if (!isHours(w)) return { precip: +w.precip || 0, snow: +w.snow || 0, temp: +(w.temp ?? 5) };
    const keys = Object.keys(w).filter(k => /^\d+$/.test(k)).map(Number).sort((a, b) => a - b);
    if (hour <= keys[0]) return weatherAt(w[keys[0]], 0);
    if (hour >= keys[keys.length - 1]) return weatherAt(w[keys[keys.length - 1]], 0);
    let lo = keys[0];
    for (const k of keys) if (k <= hour) lo = k;
    const hi = keys.find(k => k > hour);
    const a = w[lo], b = w[hi], t = (hour - lo) / (hi - lo);
    const mix = f => (+a[f] || 0) + ((+b[f] || 0) - (+a[f] || 0)) * t;
    return { precip: mix('precip'), snow: mix('snow'), temp: mix('temp') };
  }

  // ── 시간대 비율 ─────────────────────────────────────────
  // 키 h의 값은 h시 30분 값으로 보고 사이를 보간 (train_model.py의 hour_ratio와 같음)
  function hourRatio(rt, hour) {
    const table = rt.hour_ratio;
    const keys = Object.keys(table).map(Number).sort((a, b) => a - b);
    const x = hour - 0.5;
    if (x <= keys[0]) return table[keys[0]];
    if (x >= keys[keys.length - 1]) return table[keys[keys.length - 1]];
    const lo = Math.floor(x), t = x - lo;
    const a = table[lo] ?? table[keys[0]];
    const b = table[lo + 1] ?? a;
    return a + (b - a) * t;
  }

  function rushWeight(hour) {
    const [lo, hi] = MODEL.rush || [7, 9];
    if (hour < lo - 0.5 || hour > hi + 0.5) return 0;
    if (hour < lo) return (hour - (lo - 0.5)) / 0.5;
    if (hour > hi) return ((hi + 0.5) - hour) / 0.5;
    return 1;
  }

  // ── 예측표 보간 ─────────────────────────────────────────
  function axis(grid, v) {
    if (v <= grid[0]) return [0, 0, 0];
    const n = grid.length - 1;
    if (v >= grid[n]) return [n, n, 0];
    for (let i = 0; i < n; i++) {
      if (grid[i] <= v && v <= grid[i + 1]) return [i, i + 1, (v - grid[i]) / (grid[i + 1] - grid[i])];
    }
    return [0, 0, 0];
  }
  function lookup(table, w) {
    const g = MODEL.grid, nS = g.snow.length, nT = g.temp.length;
    const [p0, p1, tp] = axis(g.precip, w.precip);
    const [s0, s1, ts] = axis(g.snow, w.snow);
    const [t0, t1, tt] = axis(g.temp, w.temp);
    let out = 0;
    for (const [ip, wp] of [[p0, 1 - tp], [p1, tp]]) {
      for (const [is, ws] of [[s0, 1 - ts], [s1, ts]]) {
        for (const [it, wt] of [[t0, 1 - tt], [t1, tt]]) {
          const k = wp * ws * wt;
          if (k) out += k * table[(ip * nS + is) * nT + it];
        }
      }
    }
    return out;
  }

  /** 예측표에서 지연 배율 찾기 (눈금 사이 보간). 예: 1.9 */
  function ratio(rt, q, hour, w) {
    if (q === 'habit') return rt.habit_ratio;
    const wx = weatherAt(w, hour) || CLEAR;
    const k = String(q);
    const other = lookup(rt.table.other[k], wx);
    const rw = rushWeight(hour);
    if (!rw) return other;
    return other + (lookup(rt.table.rush[k], wx) - other) * rw;
  }

  /** 그 시각에 출발하면 버스가 걸리는 시간 (분, 반올림 전) */
  function rideMinutes(rt, q, departMin, w) {
    const h = departMin / 60;
    return rt.base * hourRatio(rt, h) * ratio(rt, q, h, w);
  }

  /** 도착 목표에 맞는 출발 시각 (0시부터 센 분, 반올림 전)
   *  출발 시각이 바뀌면 시간대도 바뀌므로 10번 다시 계산합니다.
   *  출근 시간대 경계에서는 '일찍 나가면 덜 막힘 → 늦게 나감 → 더 막힘'으로 오락가락할 수 있어
   *  매번 새 값 쪽으로 절반만 움직입니다(감쇠). */
  function solveDeparture(rt, arriveMin, q, w) {
    let d = arriveMin - rt.walk - rt.base * ratio(rt, q, (arriveMin - rt.base) / 60, w);
    for (let i = 0; i < RULES.iterations; i++) {
      const next = arriveMin - rt.walk - rideMinutes(rt, q, d, w);
      d += 0.5 * (next - d);
    }
    return d;
  }

  // 표준정규 누적분포
  function phi(z) {
    const t = 1 / (1 + 0.2316419 * Math.abs(z));
    const d = 0.3989422804 * Math.exp(-z * z / 2);
    const p = d * t * (0.3193815 + t * (-0.3565638 + t * (1.781478 + t * (-1.821256 + t * 1.330274))));
    return z > 0 ? 1 - p : p;
  }

  /** 그 시각에 나가면 지각할 확률 (0~1).
   *  예측표의 50%, 90%, 99% 선을 지나도록 log(배율)의 분포를 구간별로 이어 붙여 계산 */
  function lateProbability(rt, arriveMin, departMin, w) {
    const h = departMin / 60;
    const room = arriveMin - departMin - rt.walk;          // 버스에 쓸 수 있는 시간
    if (room <= 0) return 1;
    const need = room / (rt.base * hourRatio(rt, h));      // 이 배율보다 늦으면 지각
    const q50 = Math.log(ratio(rt, '0.5', h, w));
    const q90 = Math.log(Math.max(ratio(rt, '0.9', h, w), Math.exp(q50) * 1.001));
    const q99 = Math.log(Math.max(ratio(rt, '0.99', h, w), Math.exp(q90) * 1.001));
    const x = Math.log(need);
    const Z90 = 1.2816, Z99 = 2.3263;
    let z;
    if (x <= q90) z = (x - q50) / ((q90 - q50) / Z90);
    else z = Z90 + (x - q90) / ((q99 - q90) / (Z99 - Z90));
    return Math.min(1, Math.max(0, 1 - phi(z)));
  }

  /** 출발 시각별 지각 확률 (그래프용) */
  function lateCurve(rt, arriveMin, w, fromMin, toMin, step) {
    const pts = [];
    for (let d = fromMin; d <= toMin; d += (step || 1)) pts.push({ depart: d, p: lateProbability(rt, arriveMin, d, w) });
    return pts;
  }

  /** 버스 시간을 먼저 분 단위로 반올림하고 알람을 계산.
   *  반복 계산으로 찾은 출발 시각의 시간대 비율·지연 배율을 함께 돌려줘서
   *  '평소 × 시간대 × 배율'을 반올림하면 계산식의 버스 시간과 정확히 같게 합니다. */
  /** 반복 계산이 수렴하지 않을 때(아주 심한 날, 출근 시간대 경계)만 쓰는 대비책:
   *  1분씩 당기며 '나가서 늦지 않는 가장 늦은 출발 시각'을 찾음 */
  function latestSafeDeparture(rt, arriveMin, q, w) {
    const last = Math.floor(arriveMin - rt.walk);
    for (let D = last; D > last - 720; D--) {
      if (D + rt.walk + rideMinutes(rt, q, D, w) <= arriveMin) return D;
    }
    return last - 720;
  }

  function plan(rt, arriveMin, prep, q, w) {
    let d = solveDeparture(rt, arriveMin, q, w);
    let rounding = 'round';
    if (Math.abs(d + rt.walk + rideMinutes(rt, q, d, w) - arriveMin) > 0.5) {
      d = latestSafeDeparture(rt, arriveMin, q, w);
      rounding = 'up';
    }
    const h = d / 60;
    const hr = hourRatio(rt, h);
    const ra = ratio(rt, q, h, w);
    const exact = rt.base * hr * ra;
    const ride = rounding === 'round' ? Math.round(exact) : arriveMin - rt.walk - d;
    const depart = arriveMin - rt.walk - ride;
    return { ride, depart, alarm: depart - prep, hourRatio: hr, ratio: ra, exact, hour: h, rounding };
  }

  /** 홈 화면에 필요한 값을 한 번에.
   *  settings: {arrive:'08:50', prep:40, mode:'normal'|'important', allowLater:false}
   *  w: forecast.hours 또는 날씨 하나. null이면 '예보 없음'으로 평소 알람 유지 */
  function computeAlarm(settings, rt, w) {
    const arrive = toMin(settings.arrive);
    const prep = Math.round(+settings.prep || 0);
    const q = settings.mode === 'important' ? '0.99' : '0.9';
    const noForecast = !w || (isHours(w) && !Object.keys(w).length);

    const usual = plan(rt, arrive, prep, 'habit', null);
    let ai = noForecast ? usual : plan(rt, arrive, prep, q, w);
    // 자가용: 출발 시각 날씨에 눈이 쌓였거나 추우면 차 눈 치우기·성에 제거 시간만큼 더 일찍
    const clearAI = noForecast ? 0 : clearMinutes(rt, weatherAt(w, ai.hour));
    if (clearAI) ai = Object.assign({}, ai, { alarm: ai.alarm - clearAI });
    const aiShift = usual.alarm - ai.alarm;                  // +면 평소보다 일찍

    let status, use;
    if (noForecast) { status = 'no-forecast'; use = usual; }
    else if (Math.abs(aiShift) < RULES.sameWithin) { status = 'usual'; use = usual; }
    else if (aiShift < 0) { status = settings.allowLater ? 'later' : 'later-kept'; use = settings.allowLater ? ai : usual; }
    else { status = 'earlier'; use = ai; }

    const wEval = noForecast ? CLEAR : w;
    const departHour = ai.hour;
    const weather = noForecast ? null : weatherAt(w, departHour);
    const aiRatio = ai.ratio;

    // 대체 경로 (지하철은 날씨 영향이 없다고 가정)
    let alt = null;
    if (rt.alt && !noForecast) {
      const altDepart = arrive - rt.alt.walk - rt.alt.ride;
      const altAlarm = altDepart - prep;
      const gain = altAlarm - use.alarm;
      if (aiRatio > RULES.altRatio && gain >= RULES.altGain) {
        alt = { name: rt.alt.name, ride: rt.alt.ride, walk: rt.alt.walk, depart: altDepart, alarm: altAlarm, gain };
      }
    }

    return {
      status,
      alarm: use.alarm,                 // 화면에 보여 줄 알람
      usualAlarm: usual.alarm,
      aiAlarm: ai.alarm,
      shift: usual.alarm - use.alarm,   // 평소보다 몇 분 일찍 (+일찍 / -늦게)
      aiShift,
      depart: use.depart,
      usualDepart: usual.depart,
      aiDepart: ai.depart,
      ride: use.ride,                   // 알람 계산에 쓴 버스 시간 (반올림한 분)
      rideAI: ai.ride,
      rideClear: usual.ride,            // 평소(맑은 날 10번 중 9번) 버스 시간
      rideTypical: Math.round(rt.base * hourRatio(rt, usual.depart / 60)),
      ratio: use.ratio,                 // 알람 계산에 쓴 배율 (평소 알람이면 habit_ratio)
      aiRatio,
      hourRatio: use.hourRatio,
      rideExact: use.exact,             // 반올림 전 버스 시간
      rideRounding: use.rounding,       // 'round' 반올림 | 'up' 아주 심한 날이라 여유 두고 올림
      arrive, walk: rt.walk, prep, q, base: rt.base,
      weather, departHour,
      pLateUsual: lateProbability(rt, arrive, usual.depart, wEval),
      pLateAI: lateProbability(rt, arrive, ai.depart, wEval),
      pLateShown: lateProbability(rt, arrive, use.depart, wEval),
      extreme: aiShift > RULES.extremeShift,
      notify: status === 'earlier' || status === 'later',
      alt,
      clear: use === ai ? clearAI : 0,  // 알람에 넣은 눈 치우기·성에 제거 시간 (자가용)
      clearAI,
    };
  }

  /** 예보가 6시간 넘게 지났거나 날짜가 지났으면 false */
  function isFresh(forecast, now) {
    if (!forecast || !forecast.issued || !forecast.hours) return false;
    const issued = new Date(forecast.issued.replace(' ', 'T') + ':00+09:00');
    if (isNaN(issued)) return false;
    const ageH = ((now || new Date()) - issued) / 3600000;
    return ageH <= RULES.staleHours;
  }

  const api = {
    RULES, CLEAR, useModel, hasCar, carRoute, clearMinutes, route, dirsOf, stopNames, routeCount, searchStops, reachableFrom, routesBetween, computeTrip, toMin, fmt, weatherAt, hourRatio,
    ratio, rideMinutes, solveDeparture, lateProbability, lateCurve, computeAlarm, isFresh,
    get model() { return MODEL; },
  };
  root.MBI = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
