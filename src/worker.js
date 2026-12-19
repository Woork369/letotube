export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    // Разрешаем CORS-запросы
    const corsHeaders = {
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type"
    };

    if (request.method === "OPTIONS") {
      return new Response(null, { headers: corsHeaders });
    }

    // 1. API ЕДИНОЙ ЛЕНТЫ И ПОИСКА (/api/feed?q=...&cat=...)
    if (url.pathname === "/api/feed") {
      const q = url.searchParams.get("q") || "";
      const cat = url.searchParams.get("cat") || "Все";
      const query = q.trim() || (cat === "Все" ? "тренды игры музыка юмор" : cat);

      const [rutubeRes, vkRes, ytRes] = await Promise.allSettled([
        fetchRutube(query),
        fetchVK(query),
        fetchYouTube(query, url.origin)
      ]);

      const items = [
        ...(ytRes.status === "fulfilled" ? ytRes.value : []),
        ...(vkRes.status === "fulfilled" ? vkRes.value : []),
        ...(rutubeRes.status === "fulfilled" ? rutubeRes.value : [])
      ];

      // Перемешиваем выдачу с разных платформ
      const mixed = interleaveArrays(
        ytRes.status === "fulfilled" ? ytRes.value : [],
        vkRes.status === "fulfilled" ? vkRes.value : [],
        rutubeRes.status === "fulfilled" ? rutubeRes.value : []
      );

      return new Response(JSON.stringify({ items: mixed }), {
        headers: { ...corsHeaders, "Content-Type": "application/json; charset=utf-8" }
      });
    }

    // 2. ВСТРОЕННЫЙ ПРОКСИ-ТУННЕЛЬ ИСКЛЮЧИТЕЛЬНО ДЛЯ YOUTUBE (/api/yt-proxy?url=...)
    if (url.pathname === "/api/yt-proxy") {
      const target = url.searchParams.get("url");
      if (!target) {
        return new Response("Missing url parameter", { status: 400 });
      }

      try {
        const targetUrl = new URL(target);
        const allowedHosts = [
          "googlevideo.com",
          "youtube.com",
          "https://youtube.com",
          "https://youtube.com",
          "https://ytimg.com",
          "https://ggpht.com"
        ];
        const isAllowed = allowedHosts.some(
          (host) => targetUrl.hostname === host || targetUrl.hostname.endsWith("." + host)
        );

        if (!isAllowed) {
          return new Response("Forbidden host", { status: 403 });
        }

        const proxyHeaders = new Headers();
        proxyHeaders.set(
          "User-Agent",
          "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        );
        if (request.headers.has("Range")) {
          proxyHeaders.set("Range", request.headers.get("Range"));
        }

        const upstream = await fetch(targetUrl.toString(), {
          headers: proxyHeaders,
          redirect: "follow"
        });

        const respHeaders = new Headers(upstream.headers);
        respHeaders.set("Access-Control-Allow-Origin", "*");
        respHeaders.delete("X-Frame-Options");
        respHeaders.delete("Content-Security-Policy");

        return new Response(upstream.body, {
          status: upstream.status,
          headers: respHeaders
        });
      } catch (err) {
        return new Response("Proxy error: " + err.message, { status: 502 });
      }
    }

    // 3. ПОЛУЧЕНИЕ ПРЯМОГО ПОТОКА YOUTUBE ЧЕРЕЗ INVIDIOUS/PIPED API (/api/yt-stream?id=...)
    if (url.pathname === "/api/yt-stream") {
      const videoId = url.searchParams.get("id");
      if (!videoId) return new Response("Missing id", { status: 400 });

      const streamData = await resolveYouTubeStream(videoId, url.origin);
      return new Response(JSON.stringify(streamData), {
        headers: { ...corsHeaders, "Content-Type": "application/json" }
      });
    }

    // 4. ОТДАЧА СТАТИКИ (public/index.html)
    return env.ASSETS.fetch(request);
  }
};

// --- ПАРСЕР RUTUBE (ПУБЛИЧНОЕ API) ---
async function fetchRutube(query) {
  const apiUrl = `https://rutube.ru{encodeURIComponent(query)}&page=1&per_page=8`;
  const res = await fetch(apiUrl, {
    headers: { "User-Agent": "Mozilla/5.0" }
  });
  if (!res.ok) return [];
  const data = await res.json();

  return (data.results || []).map((v) => ({
    id: `rt-${v.id}`,
    rawId: v.id,
    platform: "rutube",
    platformLabel: "Rutube",
    title: v.title,
    channel: v.author?.name || "Rutube Автор",
    views: formatViews(v.hits),
    duration: formatDuration(v.duration),
    thumb: v.thumbnail_url,
    embedUrl: `https://rutube.ru{v.id}`
  }));
}

// --- ПАРСЕР VK ВИДЕО (ОТКРЫТЫЙ ПОИСК) ---
async function fetchVK(query) {
  // Используем публичный поиск видеороликов через открытый индекс VK
  const searchUrl = `https://vk.com{encodeURIComponent(query)}`;
  const res = await fetch(searchUrl, {
    headers: {
      "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
      "Accept-Language": "ru-RU,ru;q=0.9"
    }
  });
  const html = await res.text();
  const items = [];
  const regex = /data-id="(-?\d+_\d+)"[\s\S]*?alt="([^"]+)"[\s\S]*?src="(https:\/\/[^"]+\.(?:jpg|webp)[^"]*)"/g;
  let match;
  while ((match = regex.exec(html)) !== null && items.length < 8) {
    const [ownerId, vidId] = match[1].split("_");
    items.push({
      id: `vk-${match[1]}`,
      rawId: match[1],
      platform: "vk",
      platformLabel: "VK Видео",
      title: decodeHtml(match[2]),
      channel: "VK Видео Канал",
      views: "VK Видео",
      duration: "HD",
      thumb: match[3].replace(/&amp;/g, "&"),
      embedUrl: `https://vk.com{ownerId}&id=${vidId}&hd=2`
    });
  }
  return items;
}

// --- ПАРСЕР YOUTUBE ЧЕРЕЗ INVIDIOUS / PIPED ---
async function fetchYouTube(query, origin) {
  const instances = [
    "https://nadeko.net",
    "https://nerdvpn.de",
    "https://artemislena.eu"
  ];

  for (const host of instances) {
    try {
      const res = await fetch(`${host}/api/v1/search?q=${encodeURIComponent(query)}&type=video`);
      if (!res.ok) continue;
      const list = await res.json();
      if (!Array.isArray(list) || list.length === 0) continue;

      return list.slice(0, 8).map((v) => {
        const rawThumb = `https://ytimg.com{v.videoId}/hqdefault.jpg`;
        return {
          id: `yt-${v.videoId}`,
          rawId: v.videoId,
          platform: "youtube",
          platformLabel: "YouTube",
          title: v.title,
          channel: v.author || "YouTube Канал",
          views: formatViews(v.viewCount),
          duration: formatDuration(v.lengthSeconds),
          rawThumb,
          proxiedThumb: `${origin}/api/yt-proxy?url=${encodeURIComponent(rawThumb)}`
        };
      });
    } catch (_) {}
  }
  return [];
}

// --- ПОЛУЧЕНИЕ ПОТОКА YOUTUBE ДЛЯ ПЛЕЕРА ---
async function resolveYouTubeStream(videoId, origin) {
  const instances = [
    "https://nadeko.net",
    "https://nerdvpn.de",
    "https://artemislena.eu"
  ];

  for (const host of instances) {
    try {
      const res = await fetch(`${host}/api/v1/videos/${videoId}`);
      if (!res.ok) continue;
      const data = await res.json();
      const format = (data.formatStreams || []).find((f) => f.container === "mp4") || data.formatStreams?.[0];
      if (format && format.url) {
        return {
          directUrl: format.url,
          proxiedUrl: `${origin}/api/yt-proxy?url=${encodeURIComponent(format.url)}`
        };
      }
    } catch (_) {}
  }
  return { error: "Не удалось извлечь поток" };
}

// --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ---
function interleaveArrays(...arrays) {
  const maxLen = Math.max(...arrays.map((a) => a.length));
  const result = [];
  for (let i = 0; i < maxLen; i++) {
    for (const arr of arrays) {
      if (arr[i]) result.push(arr[i]);
    }
  }
  return result;
}

function formatDuration(sec) {
  if (!sec || isNaN(sec)) return "Видео";
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function formatViews(num) {
  if (!num) return "Новое видео";
  if (num >= 1_000_000) return `${(num / 1_000_000).toFixed(1)} млн просмотров`;
  if (num >= 1_000) return `${Math.floor(num / 1_000)} тыс. просмотров`;
  return `${num} просмотров`;
}

function decodeHtml(str) {
  return str.replace(/&quot;/g, '"').replace(/&amp;/g, "&").replace(/&#39;/g, "'");
}
