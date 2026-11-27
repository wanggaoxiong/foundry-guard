// Foundry Guard — Resilient PWA Wake-Up Shell for Zero-Jank 5s Sidecar Rollbacks & Daemon Restarts
const CACHE_NAME = "foundry-guard-shell-v4";

self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

const RECOVERY_HTML = `<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Foundry Guard · 服务自愈重连中</title>
  <style>
    body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center; background:#F5F5F7; font-family:-apple-system,BlinkMacSystemFont,sans-serif; color:#1D1D1F; }
    .card { background:#fff; border-radius:20px; padding:28px 32px; max-width:400px; text-align:center; box-shadow:0 8px 30px rgba(0,0,0,0.06); border:1px solid rgba(0,0,0,0.06); }
    .dot { width:10px; height:10px; border-radius:50%; background:#0071E3; display:inline-block; margin-right:8px; animation:pulse 1.2s infinite; }
    @keyframes pulse { 0%,100%{opacity:.3} 50%{opacity:1} }
    p { font-size:13px; color:#515154; line-height:1.6; margin:10px 0 0; }
  </style>
</head>
<body>
  <div class="card">
    <div><span class="dot"></span><strong>Foundry Guard 正在秒级自愈升级中</strong></div>
    <p>控制面守护进程正在完成平滑切换与数据库探活，就绪后将自动为您恢复当前页面…</p>
  </div>
  <script>
    setInterval(async () => {
      try {
        const r = await fetch('/api/v1/health', { cache: 'no-store' });
        if (r.ok) location.reload();
      } catch (_) {}
    }, 1800);
  </script>
</body>
</html>`;

self.addEventListener("fetch", (event) => {
  if (event.request.mode === "navigate") {
    event.respondWith(
      fetch(event.request).catch(
        () => new Response(RECOVERY_HTML, { status: 503, headers: { "Content-Type": "text/html; charset=utf-8" } })
      )
    );
  }
});
