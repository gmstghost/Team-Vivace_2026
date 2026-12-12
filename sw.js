/* 몇 분 일찍? — 오프라인 캐시 (https 또는 localhost에서만 동작)
 * 항상 네트워크를 먼저 쓰고, 안 될 때만 저장해 둔 파일을 씁니다.
 * 그래서 개발 중에 파일을 고쳐도 옛날 화면이 남지 않습니다. */
const CACHE = 'mbi-v1';
const SHELL = [
  './', './index.html', './css/app.css', './js/model.js', './js/app.js', './manifest.webmanifest',
  './icons/icon-192.png', './icons/icon-512.png', './icons/icon-maskable-512.png',
  './data/model.json', './data/backtest.json', './data/forecast.json',
  './data/scenarios/snow.json', './data/scenarios/clear.json', './data/scenarios/rain.json',
];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE)
      .then(cache => Promise.allSettled(SHELL.map(url => cache.add(url))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET' || new URL(req.url).origin !== self.location.origin) return;  // 웹훅 등 다른 주소는 건드리지 않음
  event.respondWith(
    fetch(req)
      .then(res => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then(cache => cache.put(req, copy));
        }
        return res;
      })
      .catch(async () => {
        const hit = await caches.match(req, { ignoreSearch: true });
        if (hit) return hit;
        if (req.mode === 'navigate') return caches.match('./index.html');
        return Response.error();
      })
  );
});
