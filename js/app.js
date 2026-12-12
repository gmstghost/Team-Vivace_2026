/*
 * 몇 분 일찍? — 화면 그리기, 버튼, 저장 (안드로이드 전용)
 * 계산은 모두 js/model.js(MBI)에 있고, 여기서는 그 결과를 보여 주기만 합니다.
 *
 * 화면: #home  #why  #settings  #demo   (설정 전에는 온보딩)
 * 저장: localStorage 'mbi-settings' 하나에 JSON
 * 알람 연결(안드로이드):
 *   1) window.MbiAndroid.setAlarm(시, 분, 레이블)  ← 나중에 WebView 앱으로 감쌀 때 쓰는 자리
 *   2) 자동화 앱 웹훅 (MacroDroid 등) — 설정에서 주소를 넣은 경우
 *   3) 직접 맞추기 — 시각을 크게 보여 주고 시계 앱에서 맞추도록 안내
 *   웹 페이지는 시계 앱의 알람 설정 화면을 직접 열 수 없습니다
 *   (Chrome은 BROWSABLE로 등록된 화면만 열어 주는데, 시계 앱 알람 설정 화면은 여기에 해당하지 않음).
 */
(function () {
  'use strict';

  const STORE_KEY = 'mbi-settings';
  const DEFAULTS = {
    fromStop: null,          // 출발 정류장 이름
    toStop: null,            // 도착 정류장 이름 (버스는 이 두 정류장으로 자동 선택)
    routeId: null,           // (옛 설정) 노선 id — 정류장으로 옮길 때만 씀
    travel: 'bus',           // 이동 수단: bus | car
    carDrive: 35,            // (자가용) 맑은 날 평소 운전 시간(분)
    carPark: 5,              // (자가용) 주차하고 걸어 들어가는 시간(분)
    arrive: '08:50',         // 도착 목표
    prep: 40,                // 준비 시간(분)
    mode: 'normal',          // 안전 기준: normal(보통 날) | important(중요한 날)
    allowLater: false,       // 여유 있으면 늦추기
    onboarded: false,        // 온보딩 완료 여부
    alarmMethod: 'manual',   // manual | webhook
    webhookUrl: '',
    demo: null,              // 발표 모드에서 홈에 보여 줄 날씨 {type:'scenario', id} | {type:'custom', w}
    lastSet: null,           // 마지막으로 맞춘 알람 {for:'YYYY-MM-DD', time:'06:52'}
  };
  const SCENARIOS = [
    { id: 'snow', name: '폭설 예보' },
    { id: 'clear', name: '맑음' },
    { id: 'rain', name: '장대비' },
  ];
  const WD = '일월화수목금토';
  const MINUS = '−';
  const NIGHT = '#16306e';

  const S = {
    settings: loadSettings(),
    model: null, backtest: null, forecast: null, scenarios: {},
    installEvt: null,
    animated: new Set(),
    step: 1,
    demoPick: 'snow',
    demoCustom: { snow: 10, precip: 1, temp: -2 },
    fromHome: false,
    sheetOpen: false,
  };
  const view = document.getElementById('view');
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

  // ── 저장 ────────────────────────────────────────────
  function loadSettings() {
    try {
      const raw = localStorage.getItem(STORE_KEY);
      return Object.assign({}, DEFAULTS, raw ? JSON.parse(raw) : {});
    } catch (e) {
      return Object.assign({}, DEFAULTS);
    }
  }
  function save(patch) {
    Object.assign(S.settings, patch || {});
    try {
      localStorage.setItem(STORE_KEY, JSON.stringify(S.settings));
    } catch (e) {
      toast('이 브라우저에서는 설정을 저장할 수 없어요. 앱을 닫으면 처음부터 다시 해야 해요');
    }
  }

  // ── 데이터 ──────────────────────────────────────────
  async function getJSON(path) {
    const res = await fetch(path, { cache: 'no-cache' });
    if (!res.ok) throw new Error(path + ' ' + res.status);
    return res.json();
  }
  async function loadData() {
    const E = window.MBI_EMBED;   // build_embed.py로 만든 한 장짜리 파일
    if (E) {
      S.model = E.model; S.backtest = E.backtest || null; S.forecast = E.forecast || null; S.scenarios = E.scenarios || {};
    } else {
      S.model = await getJSON('data/model.json');
      const rest = await Promise.allSettled([
        getJSON('data/backtest.json'),
        getJSON('data/forecast.json'),
        ...SCENARIOS.map(s => getJSON('data/scenarios/' + s.id + '.json')),
      ]);
      S.backtest = rest[0].value || null;
      S.forecast = rest[1].value || null;
      SCENARIOS.forEach((s, i) => { if (rest[2 + i].value) S.scenarios[s.id] = rest[2 + i].value; });
    }
    MBI.useModel(S.model);
    ensureStops();
    if (S.settings.demo && S.settings.demo.type === 'scenario') S.demoPick = S.settings.demo.id;
    if (S.settings.demo && S.settings.demo.type === 'custom') { S.demoPick = 'custom'; S.demoCustom = Object.assign({}, S.settings.demo.w); }
  }
  /** 저장된 출발·도착 정류장으로 갈 수 있는 버스가 없으면(처음 실행, 옛 설정, 노선 변경)
   *  예전에 고른 노선(없으면 첫 노선)의 첫 정류장 → 마지막 정류장으로 맞춤 */
  function ensureStops() {
    const s = S.settings;
    if (s.fromStop && s.toStop && MBI.routesBetween(s.fromStop, s.toStop).length) return;
    const rt = S.model.routes.find(r => r.id === s.routeId) || S.model.routes[0];
    const st = MBI.dirsOf(rt)[0].stops;
    s.fromStop = st[0].name;
    s.toStop = st[st.length - 1].name;
  }
  /** 지금 설정과 날씨로 버스 고르기 + 알람 계산 */
  const trip = w => MBI.computeTrip(S.settings, w);

  async function refreshForecast() {
    if (window.MBI_EMBED || !S.model) return;
    try {
      S.forecast = await getJSON('data/forecast.json');
    } catch (e) { /* 인터넷이 없으면 가지고 있던 예보로 판단 */ }
    if (S.settings.onboarded && ['home', 'why'].includes(currentRoute()) && !S.sheetOpen) render();
  }

  /** 지금 쓸 날씨: 발표 모드 시연 > 새 예보 > 없음 */
  function source() {
    const d = S.settings.demo;
    if (d && d.type === 'scenario' && S.scenarios[d.id]) {
      const sc = S.scenarios[d.id];
      return { w: sc.hours, hours: sc.hours, demo: true, label: scenarioName(d.id), note: '시연용 시나리오: ' + scenarioName(d.id) };
    }
    if (d && d.type === 'custom' && d.w) {
      return { w: d.w, hours: null, demo: true, label: '직접 고른 날씨', note: '시연용으로 직접 고른 날씨' };
    }
    const fc = S.forecast;
    // 예보가 오래돼도(발표 후 6시간 넘게) 새 예보가 올 때까지 마지막 예보로 계산하고, 홈에 오래된 예보라고 알림
    if (fc && fc.hours && Object.keys(fc.hours).length) {
      const old = !MBI.isFresh(fc);
      return { w: fc.hours, hours: fc.hours, demo: false, fc, old, ageH: forecastAge(fc),
        note: '기상청 단기예보 · ' + issuedLabel(fc.issued) + ' 발표 · ' + fc.place + (old ? ' · 마지막으로 받은 예보' : '') };
    }
    return { w: null, hours: null, demo: false, fc, stale: true };
  }
  /** 예보 발표 후 지난 시간(시간 단위, 모르면 null) */
  function forecastAge(fc) {
    const t = new Date(String(fc.issued || '').replace(' ', 'T') + ':00+09:00');
    return isNaN(t) ? null : Math.max(0, (Date.now() - t) / 3600000);
  }
  /** 예보가 오래됐을 때 홈 맨 위 알림 */
  function oldForecastNotice(src) {
    if (!src.old) return '';
    const age = src.ageH != null ? ` (${src.ageH < 48 ? Math.floor(src.ageH) + '시간' : Math.floor(src.ageH / 24) + '일'} 전)` : '';
    const day = src.fc.for_date ? new Date(src.fc.for_date + 'T00:00:00') : null;
    const target = targetDate(src);
    const other = day && day.toDateString() !== target.toDateString();
    return notice('warn', '마지막으로 받은 예보로 계산했어요',
      `${esc(issuedLabel(src.fc.issued))} 발표 예보예요${age}.` +
      (other ? ` ${day.getMonth() + 1}월 ${day.getDate()}일 아침 날씨라 ${dayWord(target)} 아침과 다를 수 있어요.` : '') +
      ' 새 예보를 받으면 알람이 바뀔 수 있어요.');
  }

  function scenarioName(id) {
    const s = SCENARIOS.find(x => x.id === id);
    return s ? s.name : id;
  }

  // ── 글자 도우미 ─────────────────────────────────────
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  const fmt = m => MBI.fmt(m);
  const f1 = v => (Math.round(v * 10) / 10).toFixed(1).replace(/\.0$/, '');
  const f3 = v => v.toFixed(3);
  const temp = v => (v < 0 ? MINUS : '') + f1(Math.abs(v)) + '°';
  function pct(p) {
    if (p < 0.01) return '1% 미만';
    if (p > 0.99) return '99% 이상';
    return Math.round(p * 100) + '%';
  }
  function issuedLabel(s) {
    const m = /(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})/.exec(s || '');
    return m ? `${+m[3]}일 ${+m[4]}시` : String(s || '');
  }
  function targetDate(src) {
    // 새 예보면 그 예보의 날짜. 오래된 예보를 대신 쓰는 중이면 평소처럼 다음 아침(예보 날짜와 다르면 홈 알림에 적음)
    if (src.fc && !src.demo && !src.stale && !src.old && src.fc.for_date) return new Date(src.fc.for_date + 'T00:00:00');
    const d = new Date();
    if (d.getHours() >= 4) d.setDate(d.getDate() + 1);   // 새벽 4시 전이면 '오늘 아침'
    return d;
  }
  function dayWord(d) {
    const now = new Date();
    return d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate() ? '오늘' : '내일';
  }
  const dayLabel = d => `${dayWord(d)} ${d.getMonth() + 1}월 ${d.getDate()}일 (${WD[d.getDay()]})`;
  const dateKey = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const modeText = m => (m === 'important' ? '중요한 날 (100번 중 99번 안 늦게)' : '보통 날 (10번 중 9번 안 늦게)');
  const chip = rt => `<span class="bus-chip" data-type="${esc(rt.type)}">${esc(rt.no || rt.id)}</span>`;

  // ── 데이터 근거: 화면 곳곳에 작게 보여 줌 ────────────
  /** 모델이 학습한 버스 이동 기록 수 (노선별 n_trips 합) */
  const isCar = rt => !!rt && rt.id === 'car';
  const carMode = () => S.settings.travel === 'car' && MBI.hasCar();
  const vw = rt => (isCar(rt) ? '운전' : '버스');
  const walkWord = rt => (isCar(rt) ? '주차·걷기' : '걷기·대기');
  const fasterWord = rt => (isCar(rt) ? '길이 덜 막혀서' : '버스가 빨라서');
  const busTrips = () => S.model.routes.reduce((n, r) => n + (r.n_trips || 0), 0);
  /** 지금 수단(버스·자가용)의 예측표가 학습한 이동 기록 수 */
  const trainedTrips = () => (carMode() ? S.model.car.n_trips || 0 : busTrips());
  /** 90000 → '9만', 12000 → '1.2만', 187 → '187' */
  const bigNum = n => (n >= 10000 ? f1(n / 10000) + '만' : n.toLocaleString());
  const carInfo = () => (S.model.car && S.model.car.info) || null;   // build_car_trips.py가 남긴 출처·도로·기간
  const carReal = () => !!S.model.car && S.model.car.synthetic === false;
  const tripsWord = () => (carMode() ? (carInfo() && carInfo().unit_label) || '자동차 이동 기록' : '버스 이동 기록');
  /** 지금 수단의 예측표가 합성 데이터로 학습했나 */
  const synthNow = () => (carMode() ? !carReal() : !!S.model.synthetic);
  const tripsPhrase = () => { const n = trainedTrips(); return n ? `${tripsWord()} ${bigNum(n)} 건` : tripsWord(); };
  const realStops = () => S.model.routes.some(r => r.region);

  function weatherPhrase(w) {
    if (!w) return '';
    if (w.snow >= 0.5) return `눈 ${Math.round(w.snow)}cm 쌓일 예보`;
    if (w.precip >= 0.5) return `시간당 비 ${f1(w.precip)}mm 예보`;
    if (w.temp <= -10) return `기온 ${temp(w.temp)} 한파`;
    return '눈·비 없음';
  }
  function ratioReason(w) {
    if (!w) return '날씨';
    if (w.snow >= 0.5) return '눈 예보';
    if (w.precip >= 0.5) return '비 예보';
    if (w.temp <= -10) return '한파';
    return '날씨';
  }
  /** 홈·발표 모드의 '평소보다 N분' — 버스를 바꿔 탄 날은 평소 타는 버스의 알람과 비교 */
  function tripShiftText(t) {
    if (!t.switched) return shiftText(t.r);
    const d = t.habit.r.usualAlarm - t.r.alarm;
    if (d >= 1) return `평소 ${fmt(t.habit.r.usualAlarm)}보다 ${d}분 일찍`;
    if (d <= -1) return `평소 ${fmt(t.habit.r.usualAlarm)}보다 ${-d}분 늦게`;
    return '평소대로';
  }
  const tripUsualAlarm = t => (t.switched ? t.habit.r.usualAlarm : t.r.usualAlarm);
  function shiftText(r) {
    if (r.status === 'earlier') return `평소 ${fmt(r.usualAlarm)}보다 ${r.shift}분 일찍`;
    if (r.status === 'later') return `평소 ${fmt(r.usualAlarm)}보다 ${-r.shift}분 늦게`;
    if (r.status === 'no-forecast') return '평소 알람';
    return '평소대로';
  }
  /** 홈 화면의 이유 한 줄 (숫자로). 날씨는 아래 표와 같은 '그 시간' 예보 값 */
  function reasonText(r, day, hours, rt) {
    if (r.status === 'no-forecast') return '예보를 못 받아서 평소 알람을 유지해요';
    const h = Math.round(r.departHour);
    const w = hours && hours[h] ? MBI.weatherAt(hours[h], h) : r.weather;
    const clear = r.clear ? ` · 눈 치우기 ${r.clear}분` : '';
    return `${dayWord(day)} ${h}시 ${weatherPhrase(w)} · ${vw(rt)} 최대 ${r.rideAI}분(평소 ${r.rideClear}분)${clear}`;
  }

  const ICON_WARN = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 8v5m0 3.5v.5M10.3 3.9 2.6 17.5A2 2 0 0 0 4.3 20.5h15.4a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"/></svg>';
  const ICON_INFO = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 11v6m0-9.5V8M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z"/></svg>';
  const notice = (kind, title, body) =>
    `<div class="notice ${kind === 'info' ? 'info' : ''}">${kind === 'info' ? ICON_INFO : ICON_WARN}<div><b>${title}</b>${body}</div></div>`;

  // ── 홈 ──────────────────────────────────────────────
  function renderHome() {
    const s = S.settings, src = source();
    const t = trip(src.w), rt = t.rt, r = t.r;
    const day = targetDate(src), dk = dateKey(day);
    const time = fmt(r.alarm);
    const changed = r.status === 'earlier' || r.status === 'later' || (t.switched && r.alarm !== t.habit.r.usualAlarm);
    const set = s.lastSet && s.lastSet.for === dk ? s.lastSet : null;
    let stateLine = '';
    if (set && set.time === time) stateLine = `<p class="alarm-state">${time} 알람을 맞췄어요</p>`;
    else if (set) stateLine = `<p class="alarm-state changed">전에 맞춘 ${esc(set.time)}에서 바뀌었어요. 다시 맞춰 주세요</p>`;

    view.innerHTML = `
      <section class="hero" data-changed="${changed}">
        <div class="hero-top">
          <p class="hero-date">${dayLabel(day)} 알람</p>
          ${src.demo ? `<button class="demo-chip" data-act="end-demo" aria-label="시연 끝내기">시연 중: ${esc(src.label)} ✕</button>` : ''}
        </div>
        <p class="alarm-time" id="alarm-time">${time}</p>
        <p class="shift">${tripShiftText(t)}</p>
        <p class="reason">${esc(reasonText(r, day, src.hours, rt))}</p>
        <button class="btn-alarm" data-act="set-alarm">알람 맞추기</button>
        ${stateLine}
      </section>
      ${oldForecastNotice(src)}${switchNotice(t)}${homeNotices(r, src, t)}
      ${weatherSection(r, src, day)}
      <section class="section">
        <h2 class="section-title">출근 정보</h2>
        <div class="commute">
          ${chip(rt)}<span class="route-name">${esc(rt.from)} → ${esc(rt.to)}</span>
          <p class="commute-meta">${fmt(r.arrive)}까지 도착, 준비 ${r.prep}분, ${modeText(s.mode)}</p>
          <p class="commute-meta">${candLine(t)}</p>
        </div>
        <a class="link-row" href="#why">이 시각인 이유 보기</a>
        <a class="link-row" href="#settings">출근 정보 바꾸기</a>
      </section>
      ${dataStrip(src)}
    `;

    view.querySelector('[data-act="set-alarm"]').addEventListener('click', e => setAlarm(time, dk, e.currentTarget));
    const end = view.querySelector('[data-act="end-demo"]');
    if (end) end.addEventListener('click', () => { save({ demo: null }); render(); toast('시연을 끝냈어요'); });
    if (changed && tripUsualAlarm(t) > r.alarm) animateAlarm(view.querySelector('#alarm-time'), tripUsualAlarm(t), r.alarm);
  }

  /** 홈 맨 아래: 이 알람을 만든 데이터 세 가지 */
  function dataStrip(src) {
    const n = trainedTrips();
    const items = [
      [n ? bigNum(n) + ' 건' : '이동 기록', tripsWord() + '으로 학습'],
      src.demo ? ['시연', '날씨 시나리오'] : ['기상청', '단기예보·적설 관측'],
      carMode() ? [S.settings.carDrive + '분', '내가 넣은 평소 운전 시간']
        : [bigNum(MBI.stopNames().length) + '곳', realStops() ? '서울·경기 버스 API 정류장' : '정류장'],
    ];
    return `<section class="section">
      <h2 class="section-title">이 알람을 만든 데이터</h2>
      <ul class="data-strip">${items.map(([v, k]) => `<li><b>${esc(v)}</b><span>${esc(k)}</span></li>`).join('')}</ul>
      ${synthNow() ? '<p class="src"><span class="tag warn">합성 데이터</span> 지금 모델은 합성 데이터로 학습했어요.</p>'
        : carMode() ? `<p class="src"><span class="tag">실제 데이터</span> ${esc(S.model.car.source)}${carInfo() && carInfo().period ? ` (${esc(carInfo().period)})` : ''}로 학습했어요.</p>` : ''}
    </section>`;
  }

  /** 갈 수 있는 버스 한 줄: '탈 수 있는 버스 143번·470번 중 자동 선택' */
  function candLine(t) {
    if (isCar(t.rt)) return `맑은 날 운전 ${t.rt.drive}분, ${walkWord(t.rt)} ${t.rt.walk}분 기준으로 날씨만큼 더해요`;
    if (t.cands.length < 2) return `${esc(t.rt.from)} → ${esc(t.rt.to)}로 가는 버스는 ${esc(t.rt.name)} 하나예요`;
    const names = t.cands.map(c => esc(c.rt.name));
    const shown = names.length > 4 ? names.slice(0, 4).join('·') + ` 등 ${names.length}개` : names.join('·');
    return `탈 수 있는 버스 ${shown} 중 날씨에 맞춰 자동으로 골라요`;
  }
  function switchNotice(t) {
    if (!t.switched) return '';
    const gain = t.r.alarm - t.habit.r.alarm;
    return notice('info', `이번에는 ${esc(t.rt.name)}을 타세요`,
      `평소 타는 ${esc(t.habit.rt.name)}보다 덜 늦어서 ${gain}분 더 잘 수 있어요. <a href="#why">자세히 보기</a>`);
  }

  function homeNotices(r, src, t) {
    if (r.status === 'no-forecast') {
      const body = src.fc
        ? `받은 예보(${esc(issuedLabel(src.fc.issued))} 발표)에 시간별 날씨가 없어요. 새 예보를 받을 때까지 평소 알람을 보여 줘요.`
        : '인터넷 연결을 확인해 주세요. 새 예보를 받을 때까지 평소 알람을 보여 줘요.';
      return notice('warn', '예보를 못 받았어요', body);
    }
    if (r.extreme) {
      const altLine = r.alt ? ` 지하철로 가면 ${fmt(r.alt.alarm)}에 일어나도 돼요.` : '';
      return notice('warn', `평소보다 ${r.aiShift}분이나 당겨야 해요`,
        `이렇게 심한 날은 예측도 불확실해요.${altLine} 출발을 미루거나 재택으로 바꿀 수 있는지도 미리 알아보세요.`);
    }
    if (r.alt) {
      return notice('info', `지하철로 가면 ${r.alt.gain}분 더 잘 수 있어요`,
        `${fmt(r.alt.alarm)}에 일어나서 지하철(${r.alt.ride}분)을 타면 돼요. <a href="#why">자세히 보기</a>`);
    }
    if (r.status === 'later-kept') {
      return notice('info', `${fasterWord(t.rt)} ${-r.aiShift}분 더 잘 수 있어요`,
        '기본 설정이라 평소 알람을 지켜요. 설정에서 \'여유 있으면 늦추기\'를 켜면 늦춰 드려요.');
    }
    return '';
  }

  function weatherSection(r, src, day) {
    if (!src.w) return '';
    if (!src.hours) {
      const w = src.w;
      return `<section class="section"><h2 class="section-title">${dayWord(day)} 아침 날씨</h2>
        <p>쌓인 눈 ${f1(w.snow)}cm, 시간당 강수 ${f1(w.precip)}mm, 기온 ${temp(w.temp)}</p>
        <p class="src">${esc(src.note)}</p></section>`;
    }
    const keys = Object.keys(src.hours).map(Number).sort((a, b) => a - b);
    const H = Math.round(r.departHour);
    let start = Math.max(keys[0], Math.min(H - 1, keys[keys.length - 1] - 3));
    const cols = keys.filter(k => k >= start).slice(0, 4);
    const cell = (k, v) => `<td class="${k === H ? 'is-depart' : ''}">${v}</td>`;
    const rowOf = (label, f) => `<tr><th scope="row">${label}</th>${cols.map(k => cell(k, f(src.hours[k]))).join('')}</tr>`;
    return `<section class="section">
      <h2 class="section-title">${dayWord(day)} 아침 날씨</h2>
      <table class="wx">
        <thead><tr><td></td>${cols.map(k => `<th scope="col" class="${k === H ? 'is-depart' : ''}">${k}시${k === H ? '<span class="dep">출발</span>' : ''}</th>`).join('')}</tr></thead>
        <tbody>
          ${rowOf('쌓인 눈', w => (w.snow >= 0.5 ? f1(w.snow) + 'cm' : '없음'))}
          ${rowOf('강수', w => (w.precip >= 0.1 ? f1(w.precip) + 'mm' : '없음'))}
          ${rowOf('기온', w => temp(w.temp))}
        </tbody>
      </table>
      <p class="src">${esc(src.note)}</p>
    </section>`;
  }

  function animateAlarm(el, from, to) {
    const key = from + '>' + to;
    if (!el || reduceMotion.matches || S.animated.has(key) || from === to) return;
    S.animated.add(key);
    const t0 = performance.now(), dur = 1000;
    el.textContent = fmt(from);
    const step = now => {
      const t = Math.min(1, (now - t0) / dur);
      const e = 1 - Math.pow(1 - t, 3);
      el.textContent = fmt(from + (to - from) * e);
      if (t < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  // ── 알람 맞추기 ─────────────────────────────────────
  async function setAlarm(time, dk, trigger) {
    const s = S.settings;
    const [hh, mm] = time.split(':').map(Number);

    // 1) 나중에 안드로이드 WebView 앱으로 감쌌을 때
    if (window.MbiAndroid && typeof window.MbiAndroid.setAlarm === 'function') {
      try {
        window.MbiAndroid.setAlarm(hh, mm, '몇 분 일찍');
        markSet(time, dk);
        toast(`시계 앱에 ${time} 알람을 만들었어요`);
        return;
      } catch (e) { /* 아래 방법으로 */ }
    }
    // 2) 자동화 앱 웹훅
    if (s.alarmMethod === 'webhook' && s.webhookUrl) {
      try {
        await sendWebhook(s.webhookUrl, hh, mm, time, false);
        markSet(time, dk);
        toast(`자동화 앱으로 ${time} 알람을 보냈어요`);
        return;
      } catch (e) {
        toast('자동화 앱으로 보내지 못했어요. 이번에는 직접 맞춰 주세요');
      }
    }
    // 3) 직접 맞추기
    openManualSheet(time, dk, trigger);
  }

  function webhookUrl(base, hh, mm, time, test) {
    const u = new URL(base);
    u.searchParams.set('mbi_hour', String(hh));
    u.searchParams.set('mbi_minute', String(mm));
    u.searchParams.set('mbi_time', time);
    if (test) u.searchParams.set('mbi_test', '1');
    return u.toString();
  }
  function sendWebhook(base, hh, mm, time, test) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 8000);
    // 응답 내용은 볼 수 없지만(no-cors) 요청은 전달됩니다
    return fetch(webhookUrl(base, hh, mm, time, test), { mode: 'no-cors', cache: 'no-store', signal: ctl.signal })
      .finally(() => clearTimeout(timer));
  }
  function validUrl(v) {
    try { const u = new URL(v); return u.protocol === 'https:' || u.protocol === 'http:'; } catch (e) { return false; }
  }
  function markSet(time, dk) {
    save({ lastSet: { for: dk, time, at: new Date().toISOString() } });
    if (navigator.vibrate) navigator.vibrate(30);
    if (currentRoute() === 'home') render();
  }

  function openManualSheet(time, dk, trigger) {
    openSheet(`
      <h2 id="sheet-title">시계 앱에서 이 시각으로 맞추세요</h2>
      <p class="sheet-time">${time}</p>
      <ol class="steps">
        <li>시계 앱을 열어요</li>
        <li>알람 탭에서 + 를 눌러요</li>
        <li>${time}로 맞추고, 레이블을 '몇 분 일찍'으로 저장해요</li>
      </ol>
      <div class="sheet-actions">
        <button class="btn btn-line" data-act="copy">시각 복사</button>
        <button class="btn" data-act="done">맞췄어요</button>
      </div>
      <p class="small muted" style="margin-top:14px">자동으로 맞추려면 설정의 '알람 연결'에서 자동화 앱을 연결하세요.</p>
    `, panel => {
      panel.querySelector('[data-act="copy"]').addEventListener('click', async () => {
        try { await navigator.clipboard.writeText(time); toast('시각을 복사했어요'); }
        catch (e) { toast('이 주소에서는 복사할 수 없어요'); }
      });
      panel.querySelector('[data-act="done"]').addEventListener('click', () => {
        closeSheet();
        markSet(time, dk);
        toast(`${time} 알람을 맞췄어요`);
      });
    }, trigger);
  }

  // 시트는 안드로이드 뒤로 가기 버튼으로도 닫히게 history에 한 칸 넣음
  let sheetTrigger = null;
  function openSheet(html, bind, trigger) {
    const sheet = document.getElementById('sheet');
    const panel = sheet.querySelector('.sheet-panel');
    panel.innerHTML = html;
    sheet.hidden = false;
    S.sheetOpen = true;
    sheetTrigger = trigger || null;
    history.pushState({ sheet: true }, '');
    if (bind) bind(panel);
    const first = panel.querySelector('button');
    if (first) first.focus();
  }
  function hideSheet() {
    const sheet = document.getElementById('sheet');
    sheet.hidden = true;
    S.sheetOpen = false;
    if (sheetTrigger && document.body.contains(sheetTrigger)) sheetTrigger.focus();
    sheetTrigger = null;
  }
  function closeSheet() {
    if (!S.sheetOpen) return;
    if (history.state && history.state.sheet) history.back();   // popstate에서 hideSheet
    else hideSheet();
  }
  window.addEventListener('popstate', () => { if (S.sheetOpen) hideSheet(); });
  document.getElementById('sheet').addEventListener('click', e => { if (e.target.hasAttribute('data-close')) closeSheet(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && S.sheetOpen) closeSheet(); });

  // ── 왜 이 시각? ─────────────────────────────────────
  function renderWhy() {
    const s = S.settings, src = source();
    const t = trip(src.w), rt = t.rt, r = t.r;
    const day = targetDate(src);
    const useAI = r.status === 'earlier' || r.status === 'later';
    const busWhy = useAI ? ratioReason(r.weather) : '평소 여유';
    const exact = r.base * r.hourRatio * r.ratio;
    const roundNote = r.rideRounding === 'up' ? `아주 심한 날이라 여유 두고 ${r.ride}분` : `반올림 ${r.ride}분`;
    // 소수 첫째 자리까지 버려서 보여 줘야 반올림 결과와 어긋나지 않음 (55.48 → 55.4 → 55)
    const busNote = `${f1(r.base)}분 × ${f3(r.hourRatio)} 시간대 × ${f3(r.ratio)} ${busWhy} = ${(Math.floor(exact * 10) / 10).toFixed(1)}분 → ${roundNote}`;
    const qText = r.q === '0.99' ? '100번 중 99번' : '10번 중 9번';

    let statusLine = '';
    if (r.status === 'no-forecast') statusLine = '예보가 없어서 맑은 날 기준(평소 알람)으로 계산했어요.';
    else if (r.status === 'usual') statusLine = `날씨 때문에 바뀌는 시간이 3분 미만이라 평소 알람을 그대로 써요.`;
    else if (r.status === 'later-kept') statusLine = `${fasterWord(rt)} ${-r.aiShift}분 늦춰도 되지만, 기본 설정이라 평소 알람을 지켜요.`;
    else statusLine = `이 날씨에 ${qText}은 이보다 빨리 도착하는 ${vw(rt)} 시간으로 계산했어요.`;
    if (r.clear) statusLine += ` 눈이 쌓였거나 추운 날이라 차 눈 치우기·성에 제거 ${r.clear}분을 더 뺐어요.`;

    view.innerHTML = `
      <header class="page-head">
        <h1>왜 ${fmt(r.alarm)}일까?</h1>
        <p>${esc(rt.name)} ${esc(rt.from)} → ${esc(rt.to)}, ${modeText(s.mode)}</p>
      </header>
${t.cands.length > 1 ? `
      <section class="section">
        <h2 class="section-title">버스 고르기</h2>
        ${candsHTML(t)}
      </section>
` : ''}
      <section class="section">
        <h2 class="section-title">계산식</h2>
        <dl class="formula">
          <div class="row"><dt>${fmt(r.arrive)}</dt><dd>도착 목표</dd></div>
          <div class="row"><dt>${MINUS} ${r.walk}분</dt><dd>${walkWord(rt)}</dd></div>
          <div class="row"><dt>${MINUS} ${r.ride}분</dt><dd>${vw(rt)} 예상<small>${busNote}</small></dd></div>
          ${r.clear ? `<div class="row"><dt>${MINUS} ${r.clear}분</dt><dd>차 눈 치우기·성에 제거<small>${weatherPhrase(r.weather)}</small></dd></div>` : ''}
          <div class="row"><dt>${MINUS} ${r.prep}분</dt><dd>준비</dd></div>
          <div class="row total"><dt>${fmt(r.alarm)}</dt><dd>알람</dd></div>
        </dl>
        <p class="small muted" style="margin-top:10px">${statusLine}</p>
        <p class="src">시간대·날씨 배율은 ${tripsPhrase()}을 날씨별로 나눠 배운 값이에요.</p>
      </section>

      <section class="section">
        <h2 class="section-title">평소와 비교</h2>
        ${timelineHTML(r, day, rt)}
      </section>

      <section class="section">
        <h2 class="section-title">출발 시각별 지각 확률</h2>
        ${lateChartHTML(rt, r, src)}
      </section>

      <section class="section">
        <h2 class="section-title">다른 길</h2>
        ${altHTML(r, src, rt)}
      </section>
    `;
    bindLateChart(view.querySelector('.chart'));
  }

  /** 탈 수 있는 버스마다 알람을 비교하는 목록 (가장 늦게 일어나도 되는 버스를 골랐다는 근거) */
  function candsHTML(t) {
    const SHOW = 6;
    const rows = t.cands.slice().sort((a, b) => b.r.alarm - a.r.alarm).slice(0, SHOW).map(c => {
      const on = c.rt.id === t.rt.id;
      return `<li class="cand${on ? ' on' : ''}">
        ${chip(c.rt)}<span class="cand-main"><b>${fmt(c.r.alarm)}</b> 알람${on ? ' <span class="tag">선택</span>' : ''}</span>
        <span class="cand-sub">${c.rt.dir ? esc(c.rt.dir) + ', ' : ''}버스 ${c.r.ride}분(평소 ${c.r.rideClear}분) + 걷기·대기 ${c.r.walk}분, 정류장 ${c.rt.stopCount}개</span>
      </li>`;
    }).join('');
    const why = t.switched
      ? `평소에는 ${esc(t.habit.rt.name)}이 더 빠르지만, 이 날씨에는 ${esc(t.rt.name)}이 덜 늦어서 이 버스로 계산했어요.`
      : '가장 늦게 일어나도 되는 버스를 골랐어요.';
    const more = t.cands.length > SHOW ? ` 탈 수 있는 버스 ${t.cands.length}개 중 알람이 늦은 ${SHOW}개만 보여 줘요.` : '';
    return `<ul class="cands">${rows}</ul><p class="small muted" style="margin-top:10px">${why}${more}</p>`;
  }

  function timelineHTML(r, day, rt) {
    const V = vw(rt), Wk = isCar(rt) ? '주차' : '걷기';
    const rows = [
      { label: '평소', alarm: r.usualAlarm, bus: r.rideClear, extra: 0, prep: r.prep },
      { label: dayWord(day), alarm: r.alarm, bus: r.ride, extra: Math.max(0, r.ride - r.rideClear), prep: r.prep + (r.clear || 0) },
    ];
    const start = Math.min(rows[0].alarm, rows[1].alarm);
    const span = Math.max(1, r.arrive - start);
    const trackPx = Math.min(window.innerWidth, 480) - 40 - 66;
    const seg = (cls, min, label, style) => {
      const wide = (min / span) * trackPx >= 44;
      return `<span class="tl-seg ${cls}" style="flex:${min} 0 0;${style || ''}" title="${label} ${min}분">${wide ? `${label} ${min}` : ''}</span>`;
    };
    const rowHTML = x => {
      const total = x.prep + r.walk + x.bus;
      const busStyle = x.extra ? `--base:${((x.bus - x.extra) / x.bus) * 100}%` : '';
      return `<div class="tl-row">
        <span class="tl-label">${x.label}<b>${fmt(x.alarm)}</b></span>
        <div class="tl-track" role="img" aria-label="${x.label}: ${fmt(x.alarm)} 기상, 준비 ${x.prep}분, ${walkWord(rt)} ${r.walk}분, ${V} ${x.bus}분">
          <div class="tl-bar" style="width:${(total / span) * 100}%">
            ${seg('prep', x.prep, '준비')}${seg('walk', r.walk, Wk)}${seg('bus' + (x.extra ? ' extra' : ''), x.bus, V, busStyle)}
          </div>
        </div>
      </div>`;
    };
    const extraKey = rows[1].extra ? `<span><i class="k-extra"></i>늘어난 ${V} 시간</span>` : '';
    return `<div class="timeline">${rowHTML(rows[0])}${rowHTML(rows[1])}</div>
      <div class="tl-axis"><span>${fmt(start)}</span><span>${fmt(r.arrive)} 도착</span></div>
      <p class="tl-note"><span><i class="k-prep"></i>준비${r.clear ? '(눈 치우기 포함)' : ''}</span><span><i class="k-walk"></i>${walkWord(rt)}</span><span><i class="k-bus"></i>${V}</span>${extraKey}</p>`;
  }

  // 출발 시각별 지각 확률 그래프 (SVG, 손가락으로 따라가면 값 표시)
  function lateChartHTML(rt, r, src) {
    const hasFc = !!src.w;
    const a = Math.min(r.aiDepart, r.usualDepart), b = Math.max(r.aiDepart, r.usualDepart);
    const x0 = Math.floor((a - 20) / 5) * 5, x1 = Math.ceil((b + 20) / 5) * 5;
    const fc = hasFc ? MBI.lateCurve(rt, r.arrive, src.w, x0, x1, 1) : null;
    const cl = MBI.lateCurve(rt, r.arrive, MBI.CLEAR, x0, x1, 1);
    const W = 360, H = 220, L = 38, R = 12, T = 18, B = 28;
    const sx = d => L + ((d - x0) / (x1 - x0)) * (W - L - R);
    const sy = p => T + (1 - p) * (H - T - B);
    const path = pts => pts.map((p, i) => (i ? 'L' : 'M') + sx(p.depart).toFixed(1) + ',' + sy(p.p).toFixed(1)).join('');
    const stepX = x1 - x0 > 80 ? 20 : x1 - x0 > 45 ? 10 : 5;
    let ticks = '';
    for (let d = Math.ceil(x0 / stepX) * stepX; d <= x1; d += stepX) {
      ticks += `<text class="tick" x="${sx(d)}" y="${H - 8}" text-anchor="middle">${fmt(d)}</text>`;
    }
    const grid = [0, 0.5, 1].map(p =>
      `<line class="gridline" x1="${L}" x2="${W - R}" y1="${sy(p)}" y2="${sy(p)}"/><text class="tick" x="${L - 6}" y="${sy(p) + 4}" text-anchor="end">${p * 100}%</text>`).join('');

    // 점 이름은 선과 겹치지 않게 그래프 아래 목록으로
    const wMark = hasFc ? src.w : MBI.CLEAR;
    const markList = r.depart !== r.usualDepart && hasFc
      ? [{ d: r.usualDepart, cls: 'inkf', text: `평소처럼 ${fmt(r.usualDepart)}에 나가면` },
         { d: r.depart, cls: 's1f', text: `알람대로 ${fmt(r.depart)}에 나가면` }]
      : [{ d: r.depart, cls: 's1f', text: `${fmt(r.depart)}에 나가면` }];
    markList.forEach(m => { m.p = MBI.lateProbability(rt, r.arrive, m.d, wMark); });
    const marks = markList.map(m => `<circle class="mark ${m.cls}" cx="${sx(m.d)}" cy="${sy(m.p)}" r="5.5"/>`).join('');
    const key = `<ul class="mark-key">${markList.map(m =>
      `<li><i class="${m.cls}"></i>${m.text} 지각 확률 <b>${pct(m.p)}</b></li>`).join('')}</ul>`;

    const legend = hasFc
      ? `<div class="legend"><span><i></i>${src.demo ? '시연 날씨' : '예보 날씨'}</span><span><i class="ref"></i>맑은 날</span></div>`
      : '<div class="legend"><span><i class="ref"></i>맑은 날 (예보 없음)</span></div>';

    const chart = `<div class="chart" data-x0="${x0}" data-x1="${x1}" data-l="${L}" data-r="${R}" data-w="${W}" data-h="${H}" data-t="${T}" data-b="${B}">
      ${legend}
      <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="출발 시각이 늦을수록 지각 확률이 올라가는 그래프. 평소 출발 ${fmt(r.usualDepart)}은 지각 ${pct(r.pLateUsual)}, 추천 출발 ${fmt(r.depart)}은 ${pct(r.pLateShown)}">
        <g class="axis">${grid}${ticks}</g>
        ${hasFc ? `<path class="line ref" d="${path(cl)}"/><path class="line s1" d="${path(fc)}"/>` : `<path class="line ref" d="${path(cl)}"/>`}
        ${marks}
        <g class="cross" visibility="hidden"><line y1="${T}" y2="${H - B}"/><circle r="4" class="mark s1f"/><circle r="4" class="mark" style="fill:var(--series-ref)"/></g>
        <rect class="hit" x="${L}" y="0" width="${W - L - R}" height="${H}" fill="transparent"/>
      </svg>
      <div class="tooltip" hidden></div>
    </div>
    ${key}
    ${hasFc ? '' : '<p class="chart-caption">예보가 없어서 맑은 날 기준만 보여 줘요.</p>'}
    <p class="src">${tripsPhrase()}으로 학습한 예측표로 그렸어요.</p>`;
    S._chart = { fc, cl, x0, x1, hasFc };
    return chart;
  }

  function bindLateChart(box) {
    if (!box || !S._chart) return;
    const { fc, cl, x0, x1, hasFc } = S._chart;
    const svg = box.querySelector('svg'), tip = box.querySelector('.tooltip');
    const cross = svg.querySelector('.cross'), line = cross.querySelector('line');
    const [dotF, dotC] = cross.querySelectorAll('circle');
    const W = +box.dataset.w, H = +box.dataset.h, L = +box.dataset.l, R = +box.dataset.r, T = +box.dataset.t, B = +box.dataset.b;
    const sy = p => T + (1 - p) * (H - T - B);
    function show(ev) {
      const rect = svg.getBoundingClientRect();
      const px = ((ev.clientX - rect.left) / rect.width) * W;
      const d = Math.max(x0, Math.min(x1, Math.round(x0 + ((px - L) / (W - L - R)) * (x1 - x0))));
      const i = d - x0;
      const x = L + ((d - x0) / (x1 - x0)) * (W - L - R);
      cross.setAttribute('visibility', 'visible');
      line.setAttribute('x1', x); line.setAttribute('x2', x);
      dotC.setAttribute('cx', x); dotC.setAttribute('cy', sy(cl[i].p));
      if (hasFc) { dotF.setAttribute('cx', x); dotF.setAttribute('cy', sy(fc[i].p)); } else dotF.setAttribute('cx', -99);
      tip.hidden = false;
      tip.innerHTML = `${fmt(d)}에 출발하면<br>${hasFc ? `예보 날씨: 지각 ${pct(fc[i].p)}<br>` : ''}맑은 날: 지각 ${pct(cl[i].p)}`;
      const left = Math.max(80, Math.min(rect.width - 80, (x / W) * rect.width));
      tip.style.left = left + 'px';
      const topP = hasFc ? Math.max(fc[i].p, cl[i].p) : cl[i].p;
      tip.style.top = Math.max(0, (sy(topP) / H) * rect.height - 70 + box.querySelector('.legend').offsetHeight) + 'px';
    }
    function hide() { cross.setAttribute('visibility', 'hidden'); tip.hidden = true; }
    svg.addEventListener('pointermove', show);
    svg.addEventListener('pointerdown', show);
    svg.addEventListener('pointerleave', hide);
    svg.addEventListener('pointercancel', hide);
  }

  function altHTML(r, src, rt) {
    if (isCar(rt)) {
      return r.extreme || r.aiRatio > MBI.RULES.altRatio
        ? '<p class="muted">길이 많이 막히는 날이에요. 지하철처럼 도로 영향을 덜 받는 길이 있으면 함께 알아보세요. 설정에서 이동 수단을 버스로 바꾸면 비교할 수 있어요.</p>'
        : '<p class="muted">길이 크게 막히지 않는 날이라 자가용으로 충분해요.</p>';
    }
    if (!src.w) return '<p class="muted">예보가 있을 때 지하철이 더 나은 날인지 알려 드려요.</p>';
    if (r.alt) {
      return `<div class="alt-card">
        <h3>지하철로 가면 ${fmt(r.alt.alarm)}에 일어나도 돼요</h3>
        <p>${r.alt.gain}분 더 잘 수 있어요. ${fmt(r.alt.depart)}에 나가서 걷기·대기 ${r.alt.walk}분, 지하철 ${r.alt.ride}분이에요.</p>
        <p>지하철은 도로가 막혀도 늦지 않는다고 보고 계산했어요.</p>
      </div>${r.extreme ? `<div class="notice-flush">${notice('warn', '예측이 불확실한 날이에요', '90분 넘게 당겨야 할 만큼 심한 날이에요. 출발을 미룰 수 있는지도 알아보세요.')}</div>` : ''}`;
    }
    if (r.aiRatio > MBI.RULES.altRatio) return '<p class="muted">버스가 늦어지는 날이지만, 지하철로 바꿔도 3분 이상 더 잘 수 없어서 버스를 그대로 추천해요.</p>';
    return '<p class="muted">버스가 크게 늦어지지 않는 날이라 버스로 충분해요.</p>';
  }

  // ── 설정 ────────────────────────────────────────────
  // 출발·도착 정류장 고르기: 이름을 쳐서 찾는 입력 칸 (전 노선이면 정류장이 수만 곳이라 목록으로는 못 고름)
  // 도착은 출발 정류장에서 탈 수 있는 버스로 갈 수 있는 정류장 안에서만 찾음.
  // 출발만 바꾸고 도착이 안 이어지면, 도착을 고를 때까지 저장하지 않음(다른 화면은 계속 예전 정류장으로 계산)
  const PICK = {};   // prefix → {from, to}
  const reachCache = new Map();
  const reach = from => {
    if (!reachCache.has(from)) reachCache.set(from, MBI.reachableFrom(from));
    return reachCache.get(from);
  };
  function stopInput(p, which, label, value) {
    const id = `${p}-${which}`;
    return `<div class="stop-field">
      <label for="${id}">${label}</label>
      <input type="search" id="${id}" value="${esc(value || '')}" placeholder="정류장 이름" autocomplete="off" spellcheck="false"
        role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="${id}-list" enterkeyhint="done">
      <ul class="sugg" id="${id}-list" role="listbox" hidden></ul>
    </div>`;
  }
  function stopPicker(p) {
    const s = S.settings;
    PICK[p] = { from: s.fromStop, to: s.toStop };
    return `<div class="stop-pick">
      ${stopInput(p, 'from', '출발 정류장', s.fromStop)}
      ${stopInput(p, 'to', '도착 정류장', s.toStop)}
      <div class="trip-cands" id="${p}-cands" aria-live="polite">${pickedHTML(p)}</div>
    </div>`;
  }
  /** 고른 정류장으로 갈 수 있는 버스와, 그중 자동으로 고른 버스 */
  function pickedHTML(p) {
    const st = PICK[p];
    if (st && st.from !== S.settings.fromStop) {
      return `<p class="help">${esc(st.from)}에서 갈 도착 정류장을 골라 주세요. 고르기 전에는 ${esc(S.settings.fromStop)} → ${esc(S.settings.toStop)}로 계산해요.</p>`;
    }
    const t = trip(source().w);
    if (!t) return '<p class="help">이 두 정류장을 잇는 버스가 없어요.</p>';
    const SHOW = 5;
    const sorted = t.cands.slice().sort((a, b) => (a.rt.id === t.rt.id ? -1 : b.rt.id === t.rt.id ? 1 : b.r.alarm - a.r.alarm));
    const list = sorted.slice(0, SHOW).map(c => `<li>${chip(c.rt)}<span>${esc(c.rt.type_name || c.rt.type)}버스${c.rt.dir ? ' ' + esc(c.rt.dir) : ''}, 정류장 ${c.rt.stopCount}개, 맑은 날 버스 ${Math.round(c.rt.base)}분${c.rt.timed ? '(구간 실제 평균)' : c.rt.base_estimated ? '(거리로 추정)' : ''} + 걷기·대기 ${c.rt.walk}분${c.rt.id === t.rt.id ? ' <span class="tag">자동 선택</span>' : ''}</span></li>`).join('');
    const more = t.cands.length > SHOW ? `<li class="more">그 밖에 ${t.cands.length - SHOW}개 버스</li>` : '';
    const note = t.cands.length > 1
      ? `탈 수 있는 버스 ${t.cands.length}개 중 날씨를 보고 가장 늦게 일어나도 되는 버스를 골라요.`
      : '이 구간을 가는 버스는 하나예요.';
    return `<ul class="picked">${list}${more}</ul><p class="help">${note}</p>`;
  }
  function bindStopPicker(p, onChange) {
    const out = view.querySelector('#' + p + '-cands');
    const update = () => { out.innerHTML = pickedHTML(p); if (onChange) onChange(); };
    const st = PICK[p];

    function choose(which, name) {
      if (which === 'from') {
        st.from = name;
        if (reach(name).includes(st.to)) { save({ fromStop: name, toStop: st.to }); update(); return; }
        st.to = '';
        const toInp = view.querySelector(`#${p}-to`);
        toInp.value = '';
        update();
        toInp.focus();
      } else {
        st.to = name;
        save({ fromStop: st.from, toStop: name });
        update();
      }
    }
    ['from', 'to'].forEach(which => {
      const inp = view.querySelector(`#${p}-${which}`), list = view.querySelector(`#${p}-${which}-list`);
      let items = [], active = -1;
      const open = on => { list.hidden = !on; inp.setAttribute('aria-expanded', String(on)); };
      function draw() {
        const q = inp.value.trim();
        const within = which === 'to' ? reach(st.from) : null;
        // 이미 고른 이름 그대로면 전체 후보를 보여 줌
        const query = q === st[which] ? '' : q;
        items = (which === 'from' && !query) ? [] : MBI.searchStops(query, 8, within);
        active = items.length ? 0 : -1;
        if (!items.length) {
          list.innerHTML = q || which === 'to' ? `<li class="none">${which === 'to' ? '이 정류장에서 버스로 갈 수 있는 곳이 아니에요' : '맞는 정류장이 없어요'}</li>` : '';
          open(!!(q || which === 'to'));
          return;
        }
        list.innerHTML = items.map((h, i) => `<li role="option" id="${p}-${which}-o${i}" data-i="${i}" aria-selected="${i === active}">
          <b>${esc(h.name)}</b><span>버스 ${h.count}개</span></li>`).join('');
        inp.setAttribute('aria-activedescendant', `${p}-${which}-o${active}`);
        open(true);
      }
      function pick(i) {
        const h = items[i];
        if (!h) return;
        inp.value = h.name;
        open(false);
        choose(which, h.name);
      }
      inp.addEventListener('input', draw);
      inp.addEventListener('focus', () => { inp.select(); draw(); });
      inp.addEventListener('keydown', e => {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          if (!items.length) return;
          e.preventDefault();
          active = (active + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
          list.querySelectorAll('[role="option"]').forEach((li, i) => li.setAttribute('aria-selected', String(i === active)));
          inp.setAttribute('aria-activedescendant', `${p}-${which}-o${active}`);
        } else if (e.key === 'Enter') {
          e.preventDefault();
          pick(active);
          inp.blur();
        } else if (e.key === 'Escape') open(false);
      });
      // 손가락을 대는 순간 고름 (blur보다 먼저)
      list.addEventListener('pointerdown', e => {
        const li = e.target.closest('[data-i]');
        if (!li) return;
        e.preventDefault();
        pick(+li.dataset.i);
        inp.blur();
      });
      inp.addEventListener('blur', () => {
        open(false);
        if (inp.value.trim() !== st[which]) inp.value = st[which] || '';   // 고르지 않고 나가면 원래 이름으로
      });
    });
  }
  /** 온보딩 '다음' 전에: 출발만 바꾸고 도착을 아직 안 골랐으면 false */
  const pickDone = p => !PICK[p] || PICK[p].from === S.settings.fromStop;
  // 분 단위 stepper: 설정 키마다 [최소, 최대, 한 번에]
  const STEP = { prep: [5, 180, 5], carDrive: [5, 180, 5], carPark: [0, 30, 1] };
  function minStepper(id, key, label) {
    const [, , d] = STEP[key], v = S.settings[key];
    return `<div class="stepper" id="${id}" data-key="${key}">
      <button type="button" data-d="-${d}" aria-label="${label} ${d}분 줄이기">${MINUS}</button>
      <output aria-live="polite">${v}분</output>
      <button type="button" data-d="${d}" aria-label="${label} ${d}분 늘리기">+</button></div>`;
  }
  const prepStepper = id => minStepper(id, 'prep', '준비 시간');
  function bindStepper(el, onChange) {
    const key = el.dataset.key || 'prep', [lo, hi] = STEP[key];
    el.addEventListener('click', e => {
      const b = e.target.closest('button[data-d]');
      if (!b) return;
      const v = Math.max(lo, Math.min(hi, (+S.settings[key] || 0) + Number(b.dataset.d)));
      save({ [key]: v });
      el.querySelector('output').textContent = v + '분';
      if (onChange) onChange(v);
    });
  }
  // 이동 수단: 버스 | 자가용 (model.json에 자가용 예측표가 있을 때만 고를 수 있음)
  function travelHTML(p) {
    if (!MBI.hasCar()) return '';
    return `<div class="field"><span class="label">이동 수단</span>
      <div class="segmented" role="radiogroup" aria-label="이동 수단">
        <label><input type="radio" name="${p}-travel" value="bus" ${carMode() ? '' : 'checked'}><span>버스</span></label>
        <label><input type="radio" name="${p}-travel" value="car" ${carMode() ? 'checked' : ''}><span>자가용</span></label>
      </div></div>`;
  }
  function carFieldsHTML(p) {
    return `<div class="field"><span class="label">평소 운전 시간</span>${minStepper(p + '-drive', 'carDrive', '운전 시간')}
        <p class="help">맑은 날, 평소 나가는 시각에 집에서 주차장까지 걸리는 시간. 날씨에 따른 정체는 ${esc(tripsPhrase())}으로 배운 배율로 더해요.</p></div>
      <div class="field"><span class="label">주차·걷기</span>${minStepper(p + '-park', 'carPark', '주차·걷기 시간')}
        <p class="help">주차하고 걸어 들어가는 시간</p></div>`;
  }
  /** 수단 고르는 칸 + 그 수단의 입력 칸 */
  function commuteFieldsHTML(p) {
    return travelHTML(p) + (carMode() ? carFieldsHTML(p)
      : `<div class="field"><span class="label">출발·도착 정류장</span>${stopPicker(p)}</div>`);
  }
  function bindCommuteFields(p, onChange) {
    view.querySelectorAll(`input[name="${p}-travel"]`).forEach(inp => inp.addEventListener('change', () => {
      save({ travel: inp.value });
      render();
      toast(inp.value === 'car' ? '자가용으로 계산해요' : '버스로 계산해요');
    }));
    if (carMode()) {
      [p + '-drive', p + '-park'].forEach(id => bindStepper(view.querySelector('#' + id), onChange));
    } else bindStopPicker(p, onChange);
  }
  function alarmMethodHTML(prefix) {
    const s = S.settings;
    return `<div class="choices" role="radiogroup" aria-label="알람 연결 방법">
      <label class="choice"><input type="radio" name="${prefix}-method" value="manual" ${s.alarmMethod !== 'webhook' ? 'checked' : ''}>
        <span class="box no-lead"><span class="title">직접 맞추기</span>
        <span class="sub">[알람 맞추기]를 누르면 시각을 크게 보여 줘요. 시계 앱에서 그 시각으로 맞추면 돼요.</span></span></label>
      <label class="choice"><input type="radio" name="${prefix}-method" value="webhook" ${s.alarmMethod === 'webhook' ? 'checked' : ''}>
        <span class="box no-lead"><span class="title">자동화 앱으로 보내기</span>
        <span class="sub">MacroDroid 같은 자동화 앱이 시계 앱에 알람을 만들어요. 인터넷이 필요해요.</span></span></label>
    </div>
    <div class="field" id="${prefix}-hook" ${s.alarmMethod === 'webhook' ? '' : 'hidden'} style="border:0;padding-bottom:0">
      <label for="${prefix}-url">웹훅 주소</label>
      <input type="url" id="${prefix}-url" inputmode="url" autocomplete="off" placeholder="https://trigger.macrodroid.com/…/mbi" value="${esc(s.webhookUrl)}">
      <p class="help">자동화 앱의 웹훅 트리거 주소를 붙여 넣으세요. 시각은 mbi_hour, mbi_minute, mbi_time 값으로 보내요.</p>
      ${prefix === 'set' ? '<button type="button" class="btn btn-line" data-act="test-hook" style="margin-top:10px">시험으로 보내기</button>' : ''}
    </div>`;
  }
  function bindAlarmMethod(prefix) {
    view.querySelectorAll(`input[name="${prefix}-method"]`).forEach(inp => inp.addEventListener('change', () => {
      save({ alarmMethod: inp.value });
      view.querySelector('#' + prefix + '-hook').hidden = inp.value !== 'webhook';
    }));
    const url = view.querySelector('#' + prefix + '-url');
    url.addEventListener('change', () => {
      const v = url.value.trim();
      if (v && !validUrl(v)) { toast('https://로 시작하는 주소를 넣어 주세요'); return; }
      save({ webhookUrl: v });
    });
    const test = view.querySelector('[data-act="test-hook"]');
    if (test) test.addEventListener('click', async () => {
      const v = url.value.trim();
      if (!validUrl(v)) { toast('웹훅 주소를 먼저 넣어 주세요'); return; }
      save({ webhookUrl: v });
      const tm = fmt(trip(source().w).r.alarm), [hh, mm] = tm.split(':').map(Number);
      try { await sendWebhook(v, hh, mm, tm, true); toast(`${tm}로 시험 요청을 보냈어요. 시계 앱을 확인해 보세요`); }
      catch (e) { toast('보내지 못했어요. 인터넷 연결과 주소를 확인해 주세요'); }
    });
  }
  const isStandalone = () => window.matchMedia('(display-mode: standalone)').matches;
  function installHTML() {
    if (isStandalone()) return '<p>홈 화면 앱으로 실행 중이에요.</p>';
    return `<button type="button" class="btn" data-install ${S.installEvt ? '' : 'hidden'}>홈 화면에 앱 설치</button>
      <p class="help" data-install-help ${S.installEvt ? 'hidden' : ''}>Chrome 오른쪽 위 ⋮ 메뉴에서 '홈 화면에 추가' 또는 '앱 설치'를 누르세요. 설치하면 주소창 없이 열려요.</p>`;
  }
  function bindInstall() {
    view.querySelectorAll('[data-install]').forEach(b => b.addEventListener('click', async () => {
      const ev = S.installEvt;
      if (!ev) return;
      ev.prompt();
      try { await ev.userChoice; } catch (e) { /* 무시 */ }
      S.installEvt = null;
      syncInstall();
    }));
  }
  function syncInstall() {
    document.querySelectorAll('[data-install]').forEach(b => { b.hidden = !S.installEvt; });
    document.querySelectorAll('[data-install-help]').forEach(p => { p.hidden = !!S.installEvt; });
  }

  function renderSettings() {
    const s = S.settings, m = S.model;
    const fc = S.forecast;
    view.innerHTML = `
      <header class="page-head"><h1>설정</h1></header>

      <section class="section">
        <h2 class="section-title">출근 정보</h2>
        <div class="group">
          ${commuteFieldsHTML('set')}
          <div class="field"><label for="arrive">도착 목표</label><input type="time" id="arrive" value="${esc(s.arrive)}" step="60" required></div>
          <div class="field"><span class="label">준비 시간</span>${prepStepper('prep')}<p class="help">일어나서 집을 나서기까지 걸리는 시간</p></div>
        </div>
      </section>

      <section class="section">
        <h2 class="section-title">안전 기준</h2>
        <div class="group">
          <div class="field">
            <div class="segmented" role="radiogroup" aria-label="안전 기준">
              <label><input type="radio" name="mode" value="normal" ${s.mode !== 'important' ? 'checked' : ''}><span>보통 날</span></label>
              <label><input type="radio" name="mode" value="important" ${s.mode === 'important' ? 'checked' : ''}><span>중요한 날</span></label>
            </div>
            <p class="help" id="mode-help">${s.mode === 'important' ? '100번 중 99번은 안 늦게 깨워요. 시험·면접처럼 늦으면 안 되는 날에 쓰세요.' : '10번 중 9번은 안 늦게 깨워요.'}</p>
          </div>
          <div class="field switch-row">
            <div><label for="later" style="font-weight:650">여유 있으면 늦추기</label>
              <p class="help">평소보다 빨리 갈 수 있을 것 같은 날 알람을 늦춰요. 꺼 두면 평소 알람을 지켜요.</p></div>
            <span class="switch"><input type="checkbox" id="later" role="switch" ${s.allowLater ? 'checked' : ''}><span></span></span>
          </div>
        </div>
      </section>

      <section class="section">
        <h2 class="section-title">알람 연결</h2>
        <div class="group"><div class="field">${alarmMethodHTML('set')}</div></div>
      </section>

      <section class="section">
        <h2 class="section-title">홈 화면 앱</h2>
        <div class="group"><div class="field">${installHTML()}</div></div>
      </section>

      <section class="section">
        <h2 class="section-title">모델 정보</h2>
        <div class="group">
          <dl class="info-list">
            <div><dt>${m.car ? '버스 학습 자료' : '학습 자료'}</dt><dd>${m.synthetic ? '<span class="tag warn">합성 데이터</span> 실제 데이터로 다시 학습하면 이 표시가 사라져요' : esc(m.source)}</dd></div>
            <div><dt>학습량</dt><dd>${busTrips() ? `버스 이동 <span class="num">${busTrips().toLocaleString()}</span>건` : '-'}${S.backtest && S.backtest.n_trips ? `<br>학습에 쓰지 않은 <span class="num">${S.backtest.n_trips.toLocaleString()}</span>건으로 검증` : ''}</dd></div>
            <div><dt>데이터 출처</dt><dd>기상청 단기예보·ASOS 적설 관측${realStops() ? '<br>서울·경기 버스 노선 OpenAPI' : ''}${carInfo() ? `<br>${esc(carInfo().source)} (서울 열린데이터광장)` : ''}<br><span class="small muted">공공데이터포털(data.go.kr)</span></dd></div>
            <div><dt>모델 버전</dt><dd class="num">${esc(m.version)}</dd></div>
            <div><dt>학습한 때</dt><dd class="num">${esc(m.trained_at)}</dd></div>
            <div><dt>노선</dt><dd>${(() => {
              const own = m.routes.filter(r => !r.group), rest = m.routes.length - own.length;
              return `따로 학습: ${own.map(r => esc(r.name)).join(', ')}${rest ? `<br>그 밖에 ${rest.toLocaleString()}개 노선은 종류별 평균 예측표` : ''}<br>정류장 ${MBI.stopNames().length.toLocaleString()}곳`;
            })()}</dd></div>
            ${m.car ? `<div><dt>자가용</dt><dd>${carReal() ? '<span class="tag">실제 데이터</span> ' : '<span class="tag warn">합성 데이터</span> '}${esc(m.car.info ? m.car.info.unit_label : '자동차 이동 기록')} <span class="num">${(m.car.n_trips || 0).toLocaleString()}</span>건으로 따로 학습한 예측표${S.backtest && S.backtest.car ? `, <span class="num">${S.backtest.car.n_trips.toLocaleString()}</span>건으로 검증` : ''}${m.car.info ? `<br><span class="small muted">${esc(m.car.info.period)} · ${esc((m.car.info.roads || []).join(', ') || '도시 평균')} · 링크 ${(m.car.info.links || 0).toLocaleString()}개${m.car.info.km ? `, ${m.car.info.km}km` : ''}<br>날씨: ${esc(m.car.info.weather || '')}</span>` : ''}<br><span class="small muted">눈 ${m.car.clear.snow}cm 이상 쌓이면 눈 치우기 ${m.car.clear.snow_min}분(${m.car.clear.heavy_snow}cm 이상 ${m.car.clear.heavy_min}분), ${m.car.clear.frost_temp}° 이하면 성에 제거 ${m.car.clear.frost_min}분</span></dd></div>` : ''}
            <div><dt>정류장</dt><dd>${m.routes.some(r => r.region)
              ? `서울·경기 버스 API에서 받은 실제 정류장${m.routes.some(r => r.base_source === 'sections') ? `<br><span class="small muted">버스 시간: 서울 노선 <span class="num">${m.routes.filter(r => r.base_source === 'sections').length.toLocaleString()}</span>개는 TOPIS 정류장 구간별 실제 평균 운행시간${m.routes.some(r => r.base_estimated) ? ', 나머지는 거리로 추정' : ''}</span>` : m.routes.some(r => r.base_estimated) ? '. 버스 시간은 거리로 추정했어요' : ''}`
              : '<span class="tag warn">예시</span> fetch_routes.py로 실제 정류장을 받으면 바뀌어요'}</dd></div>
            <div><dt>예보</dt><dd>${fc ? `${esc(issuedLabel(fc.issued))} 발표, ${esc(fc.place)}${MBI.isFresh(fc) ? '' : ' (6시간 넘게 지남 · 새 예보가 올 때까지 이 예보로 계산)'}` : '받지 못함'}</dd></div>
          </dl>
        </div>
      </section>

      <section class="section">
        <div class="group">
          <button type="button" class="link-row" data-act="reset" style="width:100%;background:none;border:0;padding:0">처음 설정 다시 하기</button>
          <a class="link-row" href="#demo">발표 모드</a>
        </div>
      </section>
    `;

    bindCommuteFields('set', carMode() ? null : () => toast('정류장을 바꿨어요'));
    const arrive = view.querySelector('#arrive');
    arrive.addEventListener('change', () => { if (/^\d{2}:\d{2}$/.test(arrive.value)) save({ arrive: arrive.value }); });
    bindStepper(view.querySelector('#prep'));
    view.querySelectorAll('input[name="mode"]').forEach(inp => inp.addEventListener('change', () => {
      save({ mode: inp.value });
      view.querySelector('#mode-help').textContent = inp.value === 'important'
        ? '100번 중 99번은 안 늦게 깨워요. 시험·면접처럼 늦으면 안 되는 날에 쓰세요.' : '10번 중 9번은 안 늦게 깨워요.';
    }));
    view.querySelector('#later').addEventListener('change', e => save({ allowLater: e.target.checked }));
    bindAlarmMethod('set');
    bindInstall();
    view.querySelector('[data-act="reset"]').addEventListener('click', () => {
      save({ onboarded: false });
      S.step = 1;
      render();
    });
  }

  // ── 발표 모드 ───────────────────────────────────────
  function demoWeather() {
    if (S.demoPick === 'custom') return { w: Object.assign({}, S.demoCustom), label: '직접 고른 날씨', hours: null };
    const sc = S.scenarios[S.demoPick];
    return sc ? { w: sc.hours, label: scenarioName(S.demoPick), hours: sc.hours } : { w: null, label: '시나리오 없음' };
  }
  function demoIsOnHome() {
    const d = S.settings.demo;
    if (!d) return false;
    if (S.demoPick === 'custom') return d.type === 'custom';
    return d.type === 'scenario' && d.id === S.demoPick;
  }

  function renderDemo() {
    const s = S.settings;
    const picks = SCENARIOS.filter(x => S.scenarios[x.id]).concat([{ id: 'custom', name: '직접' }]);
    view.innerHTML = `
      <header class="page-head">
        <h1>발표 모드</h1>
        <p>날씨를 골라 알람이 어떻게 바뀌는지 보여 줘요.</p>
      </header>

      <section class="section">
        <h2 class="section-title">날씨 고르기</h2>
        <div class="segmented" role="radiogroup" aria-label="시연 날씨">
          ${picks.map(p => `<label><input type="radio" name="pick" value="${p.id}" ${S.demoPick === p.id ? 'checked' : ''}><span>${esc(p.name)}</span></label>`).join('')}
        </div>
        <div id="custom" class="group" style="margin-top:12px" ${S.demoPick === 'custom' ? '' : 'hidden'}>
          ${slider('snow', '쌓인 눈', 0, 30, 1)}
          ${slider('precip', '시간당 강수', 0, 30, 0.5)}
          ${slider('temp', '기온', -15, 30, 1)}
        </div>
        <div class="segmented" role="radiogroup" aria-label="안전 기준" style="margin-top:12px">
          <label><input type="radio" name="dmode" value="normal" ${s.mode !== 'important' ? 'checked' : ''}><span>보통 날</span></label>
          <label><input type="radio" name="dmode" value="important" ${s.mode === 'important' ? 'checked' : ''}><span>중요한 날</span></label>
        </div>
      </section>

      <div id="demo-out"></div>

      <section class="section">
        <h2 class="section-title">검증 A/B/C</h2>
        ${backtestHTML()}
      </section>
    `;
    view.querySelectorAll('input[name="pick"]').forEach(inp => inp.addEventListener('change', () => {
      S.demoPick = inp.value;
      view.querySelector('#custom').hidden = inp.value !== 'custom';
      if (S.settings.demo) applyDemoToHome(true);
      demoOut();
    }));
    view.querySelectorAll('#custom input[type="range"]').forEach(inp => inp.addEventListener('input', () => {
      S.demoCustom[inp.name] = Number(inp.value);
      view.querySelector(`output[for="sl-${inp.name}"]`).textContent = sliderText(inp.name, Number(inp.value));
      if (S.settings.demo && S.settings.demo.type === 'custom') applyDemoToHome(true);
      demoOut();
    }));
    view.querySelectorAll('input[name="dmode"]').forEach(inp => inp.addEventListener('change', () => { save({ mode: inp.value }); demoOut(); }));
    demoOut();
  }
  function sliderText(name, v) {
    if (name === 'temp') return temp(v);
    return f1(v) + (name === 'snow' ? 'cm' : 'mm');
  }
  function slider(name, label, min, max, step) {
    const v = S.demoCustom[name];
    return `<div class="field slider">
      <label for="sl-${name}">${label}</label><output for="sl-${name}">${sliderText(name, v)}</output>
      <input type="range" id="sl-${name}" name="${name}" min="${min}" max="${max}" step="${step}" value="${v}">
    </div>`;
  }
  function applyDemoToHome(on) {
    if (!on) { save({ demo: null }); return; }
    if (S.demoPick === 'custom') save({ demo: { type: 'custom', w: Object.assign({}, S.demoCustom) } });
    else save({ demo: { type: 'scenario', id: S.demoPick } });
  }

  function demoOut() {
    const out = view.querySelector('#demo-out');
    if (!out) return;
    const s = S.settings, dw = demoWeather();
    const t = trip(dw.w), rt = t.rt, r = t.r;
    const changed = r.status === 'earlier' || r.status === 'later' || t.switched;
    const day = targetDate({ demo: true });
    // 탈 수 있는 버스가 여럿이면 그 버스끼리, 하나뿐이면 전체 노선끼리 비교
    const multi = t.cands.length > 1;
    // 전 노선을 받았으면 노선이 수천 개라, 하나뿐일 때는 따로 학습한 노선(ROUTES)끼리만 비교
    // 자가용이면 자가용 + 따로 학습한 버스 노선을 같이 놓고 수단별로 비교
    const car = isCar(rt);
    const all = (multi ? t.cands : (car ? [{ rt, r }] : []).concat(S.model.routes.filter(x => !x.group).map(x => ({ rt: x, r: MBI.computeAlarm(s, x, dw.w) }))))
      .slice().sort((a, b) => b.r.aiShift - a.r.aiShift).slice(0, 8);
    const maxShift = Math.max(10, ...all.map(x => Math.max(0, x.r.aiShift)));
    const onHome = demoIsOnHome();

    out.innerHTML = `
      <section class="section">
        <h2 class="section-title">${esc(rt.name)} ${esc(rt.from)} → ${esc(rt.to)}, ${fmt(r.arrive)} 도착</h2>
        <div class="hero demo-hero" data-changed="${changed}">
          <p class="hero-date">${dayLabel(day)} 알람</p>
          <p class="alarm-time">${fmt(r.alarm)}</p>
          <p class="shift">${tripShiftText(t)}</p>
          <p class="reason">${esc(reasonText(r, day, dw.hours, rt))}</p>
          ${t.switched ? `<p class="reason">평소 타는 ${esc(t.habit.rt.name)} 대신 ${esc(t.rt.name)}이 덜 늦어요</p>` : ''}
          <p class="reason" style="color:var(--night-mute);font-size:15px">평소처럼 나가면 지각 확률 ${pct(r.pLateUsual)}, 이 알람이면 ${pct(r.pLateShown)}</p>
        </div>
        <button type="button" class="btn btn-wide ${onHome ? 'btn-line' : ''}" data-act="to-home" style="margin-top:12px">
          ${onHome ? '홈 화면에 보여 주는 중이에요. 끝내기' : '이 날씨로 홈 화면 보여 주기'}</button>
      </section>

      <section class="section">
        <h2 class="section-title">${multi ? '버스별' : car ? '수단별' : '노선별'} 차이: 평소보다 몇 분 일찍</h2>
        <div class="bars">
          ${all.map(({ rt: x, r: rr }) => {
            const v = Math.max(0, rr.aiShift);
            const w = (v / maxShift) * 72;
            return `<div class="bar-row">
              <span>${chip(x)}</span>
              <div class="bar-track" role="img" aria-label="${esc(x.name)} 평소보다 ${rr.aiShift}분 일찍">
                <span class="bar ${x.id === rt.id ? '' : 'base'}" style="width:${w}%"></span>
                <span class="bar-val" style="left:calc(${w}% + 8px)">${rr.aiShift > 0 ? '+' : ''}${rr.aiShift}분</span>
              </div>
              <span class="bar-sub">${esc(x.from)} → ${esc(x.to)}: 평소 ${fmt(rr.usualAlarm)} → ${fmt(rr.aiAlarm)}, ${vw(x)} ${rr.rideClear}분 → ${rr.rideAI}분${rr.clearAI ? `, 눈 치우기 ${rr.clearAI}분` : ''}</span>
            </div>`;
          }).join('')}
        </div>
        <p class="chart-caption">${multi
          ? `${esc(rt.from)} → ${esc(rt.to)}를 가는 버스끼리 비교했어요. 파란 막대가 자동으로 고른 버스예요.`
          : car ? '같은 날씨에 자가용과 버스 노선(노선 전체 구간)이 얼마나 늦어지는지 비교했어요. 파란 막대가 자가용이에요.'
          : `같은 날씨여도 노선마다 늦어지는 정도가 달라요(노선 전체 구간 기준). 파란 막대가 지금 타는 노선이에요.`}</p>
      </section>
    `;
    out.querySelector('[data-act="to-home"]').addEventListener('click', () => {
      if (onHome) { applyDemoToHome(false); toast('시연을 끝냈어요'); demoOut(); return; }
      applyDemoToHome(true);
      go('home');
    });
  }

  function backtestHTML() {
    const bt = S.backtest;
    if (!bt || !bt.methods) return '<p class="muted">data/backtest.json이 없어요. train_model.py를 실행하면 만들어져요.</p>';
    const worst = Math.max(...bt.methods.map(m => m.late_rate_severe || 0), 0.01);
    const p = v => (v == null ? '-' : Math.round(v * 100) + '%');
    const mins = v => (v == null ? '-' : (v > 0 ? '+' : '') + f1(v) + '분');
    return `
      <p class="small muted" style="margin-bottom:10px">학습에 쓰지 않은 이동 기록 ${(bt.n_trips || 0).toLocaleString()}건에 세 방법을 똑같이 적용해 비교했어요.</p>
      ${bt.synthetic ? '<p style="margin-bottom:10px"><span class="tag warn">합성 데이터</span> <span class="small muted">발표 전에 실제 데이터로 다시 돌린 숫자로 바꾸세요.</span></p>' : ''}
      <table class="bt">
        <thead><tr><th>방법</th><th class="n">큰 눈·비<br>지각률</th><th class="n">약한 눈·비<br>더 일찍</th><th class="n">맑은 날<br>지각률</th></tr></thead>
        <tbody>${bt.methods.map(m => `
          <tr class="${m.id === 'C' ? 'hl' : ''}">
            <td>${esc(m.id)}. ${esc(m.name)}</td>
            <td class="n">${p(m.late_rate_severe)}<span class="mini" style="width:${((m.late_rate_severe || 0) / worst) * 100}%"></span></td>
            <td class="n">${mins(m.early_min_mild)}</td>
            <td class="n">${p(m.late_rate_clear)}</td>
          </tr>`).join('')}
        </tbody>
      </table>
      ${bt.car ? carBacktestHTML(bt.car, p) : ''}
      <p class="chart-caption">${esc(bt.period)}. 버스 이동 ${(bt.n_trips || 0).toLocaleString()}건 가운데 눈·비 온 날 ${(bt.n_bad || 0).toLocaleString()}건, 그중 큰 눈·비 ${(bt.n_severe || 0).toLocaleString()}건. 큰 눈·비: ${esc(bt.severe_rule || '')}.</p>`;
  }

  /** 자가용 검증 한 줄: 큰 눈·비 날 지각률 A → C */
  function carBacktestHTML(c, p) {
    const m = id => c.methods.find(x => x.id === id) || {};
    return `<p class="chart-caption"><span class="bus-chip" data-type="자가용">자가용</span>
      ${carReal() ? esc(c.period || '') + ' ' : '따로 떼어 둔 자동차 이동 '}${(c.n_trips || 0).toLocaleString()}건: 큰 눈·비 날 지각률
      평소 알람 그대로 <b>${p(m('A').late_rate_severe)}</b> → 몇 분 일찍? <b>${p(m('C').late_rate_severe)}</b></p>`;
  }

  // ── 온보딩 ──────────────────────────────────────────
  function renderOnboarding() {
    const s = S.settings, step = S.step;
    const bar = `<div class="onb-progress" aria-label="3단계 중 ${step}단계">${[1, 2, 3].map(i => `<i class="${i <= step ? 'on' : ''}"></i>`).join('')}</div>`;
    let body = '';
    if (step === 1) {
      body = `
        <div class="brand"><img src="icons/icon-192.png" alt="">몇 분 일찍?</div>
        ${bar}
        <h1>${MBI.hasCar() ? '어떻게 출근해요?' : '어디서 어디로 가요?'}</h1>
        <p class="lead">${carMode()
          ? `평소 운전 시간을 알려 주세요. ${tripsPhrase()}과 기상청 예보로 내일 아침 길이 얼마나 막힐지 계산해서 알람 시각을 알려 드려요.`
          : `출발·도착 정류장을 고르면 탈 수 있는 버스를 찾아요. ${tripsPhrase()}과 기상청 예보로 내일 아침 버스가 얼마나 늦을지 계산해서 알람 시각을 알려 드려요.`}</p>
        <div class="onb-body"><div class="group">${commuteFieldsHTML('onb-stop')}</div></div>
        <div class="onb-actions"><button class="btn btn-wide" data-act="next">다음</button></div>`;
    } else if (step === 2) {
      body = `
        ${bar}
        <h1>몇 시까지 도착해야 해요?</h1>
        <p class="lead">일어나서 나가기까지 걸리는 시간도 알려 주세요.</p>
        <div class="onb-body">
          <div class="group">
            <div class="field"><label for="oarrive">도착 목표</label><input type="time" id="oarrive" value="${esc(s.arrive)}" step="60" required></div>
            <div class="field"><span class="label">준비 시간</span>${prepStepper('oprep')}</div>
          </div>
        </div>
        <div class="onb-actions">
          <button class="btn btn-wide" data-act="next">다음</button>
          <button class="btn btn-quiet btn-wide" data-act="prev">이전</button>
        </div>`;
    } else {
      body = `
        ${bar}
        <h1>알람은 어떻게 맞출까요?</h1>
        <p class="lead">웹앱은 휴대폰 알람을 직접 바꿀 수 없어서, 둘 중 하나로 이어 드려요. 나중에 설정에서 바꿀 수 있어요.</p>
        <div class="onb-body">
          ${alarmMethodHTML('onb')}
          ${isStandalone() ? '' : `<div class="group"><div class="field"><span class="label">홈 화면에 앱 설치</span>${installHTML()}</div></div>`}
        </div>
        <div class="onb-actions">
          <button class="btn btn-wide" data-act="finish">시작하기</button>
          <button class="btn btn-quiet btn-wide" data-act="skip">건너뛰기</button>
          <button class="btn btn-quiet btn-wide" data-act="prev">이전</button>
        </div>`;
    }
    view.innerHTML = `<div class="onb">${body}</div>`;

    if (step === 1) bindCommuteFields('onb-stop');
    const arrive = view.querySelector('#oarrive');
    if (arrive) arrive.addEventListener('change', () => { if (/^\d{2}:\d{2}$/.test(arrive.value)) save({ arrive: arrive.value }); });
    const prep = view.querySelector('#oprep');
    if (prep) bindStepper(prep);
    if (step === 3) { bindAlarmMethod('onb'); bindInstall(); }

    const act = (name, fn) => { const b = view.querySelector(`[data-act="${name}"]`); if (b) b.addEventListener('click', fn); };
    act('next', () => {
      if (step === 1 && !carMode() && !pickDone('onb-stop')) { toast('도착 정류장을 골라 주세요'); return; }
      if (step === 2 && arrive && !/^\d{2}:\d{2}$/.test(arrive.value)) { toast('도착 시각을 넣어 주세요'); return; }
      S.step = step + 1; render(); window.scrollTo(0, 0);
    });
    act('prev', () => { S.step = Math.max(1, step - 1); render(); window.scrollTo(0, 0); });
    const finish = () => {
      save({ onboarded: true });
      if (location.hash !== '#home') location.replace('#home');
      render();
      window.scrollTo(0, 0);
    };
    act('finish', () => {
      const url = view.querySelector('#onb-url');
      if (S.settings.alarmMethod === 'webhook') {
        const v = url ? url.value.trim() : '';
        if (!validUrl(v)) { toast('웹훅 주소를 넣거나 직접 맞추기를 골라 주세요'); return; }
        save({ webhookUrl: v });
      }
      finish();
    });
    act('skip', () => { save({ alarmMethod: S.settings.webhookUrl ? S.settings.alarmMethod : 'manual' }); finish(); });
  }

  // ── 화면 이동 (안드로이드 뒤로 가기: 다른 탭 → 홈 → 앱 닫기) ──
  const VIEWS = { home: renderHome, why: renderWhy, settings: renderSettings, demo: renderDemo };
  function currentRoute() {
    const h = location.hash.replace('#', '').split('?')[0];
    return VIEWS[h] ? h : 'home';
  }
  function go(target) {
    const cur = currentRoute();
    if (target === cur) { render(); window.scrollTo(0, 0); return; }
    if (cur === 'home') { S.fromHome = true; location.hash = '#' + target; }
    else if (target === 'home' && S.fromHome) { S.fromHome = false; history.back(); }
    else location.replace('#' + target);
  }
  function setThemeColor(r) {
    const meta = document.querySelector('meta[name="theme-color"]');
    const bg = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
    meta.setAttribute('content', r === 'home' ? NIGHT : bg || NIGHT);
  }
  function render() {
    if (!S.model) return;
    if (!S.settings.onboarded) {
      document.body.classList.add('no-tabs');
      renderOnboarding();
      setThemeColor('onb');
      return;
    }
    document.body.classList.remove('no-tabs');
    const r = currentRoute();
    VIEWS[r]();
    const tab = r === 'demo' ? 'settings' : r;
    document.querySelectorAll('.tabbar a').forEach(a => {
      if (a.dataset.tab === tab) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    });
    setThemeColor(r);
  }

  document.addEventListener('click', e => {
    const a = e.target.closest('a[href^="#"]');
    if (!a) return;
    const target = a.getAttribute('href').slice(1);
    if (!VIEWS[target]) return;
    e.preventDefault();
    go(target);
  });
  window.addEventListener('hashchange', () => {
    if (S.sheetOpen) hideSheet();
    render();
    window.scrollTo(0, 0);
    view.focus({ preventScroll: true });
  });

  // ── 알림 한 줄 ──────────────────────────────────────
  let toastTimer = null;
  function toast(msg) {
    const el = document.getElementById('toast');
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
  }

  // ── 설치·오프라인 ───────────────────────────────────
  window.addEventListener('beforeinstallprompt', e => {
    e.preventDefault();
    S.installEvt = e;
    syncInstall();
  });
  window.addEventListener('appinstalled', () => {
    S.installEvt = null;
    toast('홈 화면에 설치했어요');
    syncInstall();
  });
  if ('serviceWorker' in navigator && window.isSecureContext && !window.MBI_EMBED) {
    navigator.serviceWorker.register('sw.js').catch(() => { /* 없어도 동작 */ });
  }
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') refreshForecast(); });
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => setThemeColor(currentRoute()));

  // ── 시작 ────────────────────────────────────────────
  async function start() {
    try {
      await loadData();
    } catch (e) {
      document.body.classList.add('no-tabs');
      const fileUrl = location.protocol === 'file:';
      view.innerHTML = `<div class="error-page">
        <h1>데이터를 불러오지 못했어요</h1>
        <p>${fileUrl
          ? '파일을 더블클릭해서 열면 model.json을 읽을 수 없어요. 폴더에서 <code>python -m http.server 8000</code>을 실행하고 http://localhost:8000 으로 여세요.'
          : '인터넷 연결을 확인하고 다시 열어 주세요.'}</p>
        <p class="small muted" style="margin-top:12px">${esc(e.message)}</p></div>`;
      return;
    }
    if (!location.hash) history.replaceState(null, '', '#home');
    render();
  }

  window.MBI_APP = { state: S, render, go };   // 콘솔에서 확인용
  start();
})();
