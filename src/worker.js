export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const cors = {
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type"
    };

    if (request.method === "OPTIONS") {
      return new Response(null, { headers: cors });
    }

    // 1. Универсальный CORS-прокси для публичных API (Rutube, VK, YouTube инстансы)
    if (url.pathname === "/api/cors") {
      const target = url.searchParams.get("url");
      if (!target) return new Response("Missing url", { status: 400, headers: cors });
      try {
        const upstream = await fetch(target, {
          headers: {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept": "application/json, text/html, */*",
            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8"
          },
          redirect: "follow"
        });
        const headers = new Headers(upstream.headers);
        headers.set("Access-Control-Allow-Origin", "*");
        headers.delete("X-Frame-Options");
        headers.delete("Content-Security-Policy");
        return new Response(upstream.body, { status: upstream.status, headers });
      } catch (e) {
        return new Response(JSON.stringify({ error: e.message }), { status: 502, headers: { ...cors, "Content-Type": "application/json" } });
      }
    }

    // 2. Туннелирование видеопотоков и обложек YouTube (с поддержкой перемотки Range)
    if (url.pathname === "/api/yt-proxy") {
      const target = url.searchParams.get("url");
      if (!target) return new Response("Missing url", { status: 400, headers: cors });
      try {
        const reqHeaders = new Headers();
        reqHeaders.set("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36");
        if (request.headers.has("Range")) {
          reqHeaders.set("Range", request.headers.get("Range"));
        }
        const upstream = await fetch(target, { headers: reqHeaders, redirect: "follow" });
        const respHeaders = new Headers(upstream.headers);
        respHeaders.set("Access-Control-Allow-Origin", "*");
        respHeaders.set("Access-Control-Expose-Headers", "Content-Range, Content-Length, Accept-Ranges");
        return new Response(upstream.body, { status: upstream.status, headers: respHeaders });
      } catch (e) {
        return new Response("Proxy stream error", { status: 502, headers: cors });
      }
    }

    // 3. Единая агрегированная лента (YouTube + Rutube + VK Видео)
    if (url.pathname === "/api/feed") {
      const q = url.searchParams.get("q") || "";
      const cat = url.searchParams.get("cat") || "Все";
      const query = q.trim() || (cat === "Все" ? "популярное игры музыка" : cat);

      const [yt, rt, vk] = await Promise.allSettled([
        fetchYouTubeList(query, url.origin),
        fetchRutubeList(query),
        fetchVKList(query)
      ]);

      const ytItems = yt.status === "fulfilled" ? yt.value : [];
      const rtItems = rt.status === "fulfilled" ? rt.value : [];
      const vkItems = vk.status === "fulfilled" ? vk.value : [];

      const mixed = [];
      const maxLen = Math.max(ytItems.length, rtItems.length, vkItems.length);
      for (let i = 0; i < maxLen; i++) {
        if (ytItems[i]) mixed.push(ytItems[i]);
        if (vkItems[i]) mixed.push(vkItems[i]);
        if (rtItems[i]) mixed.push(rtItems[i]);
      }

      return new Response(JSON.stringify({ items: mixed }), {
        headers: { ...cors, "Content-Type": "application/json; charset=utf-8" }
      });
    }

    // 4. Извлечение MP4-потока YouTube для проигрывания через встроенный прокси
    if (url.pathname === "/api/yt-stream") {
      const id = url.searchParams.get("id");
      if (!id) return new Response("Missing id", { status: 400, headers: cors });

      const instances = [
        "https://inv.nadeko.net",
        "https://invidious.nerdvpn.de",
        "https://yt.artemislena.eu",
        "https://invidious.privacyredirect.com"
      ];

      for (const host of instances) {
        try {
          const r = await fetch(`${host}/api/v1/videos/${id}`);
          if (!r.ok) continue;
          const data = await r.json();
          const stream = (data.formatStreams || []).find(f => f.container === "mp4") || (data.formatStreams || [])[0];
          if (stream && stream.url) {
            return new Response(JSON.stringify({
              directUrl: stream.url,
              proxiedUrl: `${url.origin}/api/yt-proxy?url=${encodeURIComponent(stream.url)}`
            }), { headers: { ...cors, "Content-Type": "application/json" } });
          }
        } catch (_) {}
      }
      return new Response(JSON.stringify({ error: "Stream unavailable" }), { status: 502, headers: { ...cors, "Content-Type": "application/json" } });
    }

    if (env && env.ASSETS) {
      return env.ASSETS.fetch(request);
    }
    return new Response("LetoTube Worker Active", { headers: cors });
  }
};

async function fetchYouTubeList(query, origin) {
  // Способ 1: Прямой парсинг ytInitialData из поиска YouTube (работает с серверов Cloudflare без ключей и падений зеркал)
  try {
    const res = await fetch(`https://www.youtube.com/results?search_query=${encodeURIComponent(query)}&hl=ru&gl=RU`, {
      headers: {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Accept-Language": "ru-RU,ru;q=0.9"
      }
    });
    const html = await res.text();
    const match = html.match(/var ytInitialData = ({.+?});<\/script>/);
    if (match) {
      const json = JSON.parse(match[1]);
      const contents = json?.contents?.twoColumnSearchResultsRenderer?.primaryContents?.sectionListRenderer?.contents || [];
      const items = [];
      for (const section of contents) {
        const list = section?.itemSectionRenderer?.contents || [];
        for (const entry of list) {
          const v = entry.videoRenderer;
          if (!v || !v.videoId) continue;
          const rawThumb = `https://i.ytimg.com/vi/${v.videoId}/hqdefault.jpg`;
          items.push({
            id: `yt-${v.videoId}`,
            rawId: v.videoId,
            platform: "youtube",
            platformLabel: "YouTube",
            title: v.title?.runs?.[0]?.text || "YouTube видео",
            channel: v.ownerText?.runs?.[0]?.text || "YouTube Канал",
            views: v.shortViewCountText?.simpleText || v.viewCountText?.simpleText || "YouTube",
            duration: v.lengthText?.simpleText || "HD",
            rawThumb,
            proxiedThumb: `${origin}/api/yt-proxy?url=${encodeURIComponent(rawThumb)}`
          });
          if (items.length >= 10) break;
        }
        if (items.length >= 10) break;
      }
      if (items.length > 0) return items;
    }
  } catch (_) {}

  // Способ 2: Резервный через Invidious API
  const hosts = ["https://inv.nadeko.net", "https://invidious.nerdvpn.de"];
  for (const h of hosts) {
    try {
      const r = await fetch(`${h}/api/v1/search?q=${encodeURIComponent(query)}&type=video`);
      if (!r.ok) continue;
      const arr = await r.json();
      return (arr || []).slice(0, 10).map(v => {
        const rawThumb = `https://i.ytimg.com/vi/${v.videoId}/hqdefault.jpg`;
        return {
          id: `yt-${v.videoId}`,
          rawId: v.videoId,
          platform: "youtube",
          platformLabel: "YouTube",
          title: v.title,
          channel: v.author || "YouTube",
          views: v.viewCount ? `${Math.floor(v.viewCount / 1000)} тыс. просмотров` : "YouTube",
          duration: v.lengthSeconds ? `${Math.floor(v.lengthSeconds / 60)}:${String(v.lengthSeconds % 60).padStart(2, "0")}` : "HD",
          rawThumb,
          proxiedThumb: `${origin}/api/yt-proxy?url=${encodeURIComponent(rawThumb)}`
        };
      });
    } catch (_) {}
  }
  return [];
}

async function fetchRutubeList(query) {
  try {
    const res = await fetch(`https://rutube.ru/api/search/video/?query=${encodeURIComponent(query)}&page=1&per_page=10`, {
      headers: { "User-Agent": "Mozilla/5.0" }
    });
    if (!res.ok) return [];
    const data = await res.json();
    return (data.results || []).map(v => ({
      id: `rt-${v.id}`,
      rawId: v.id,
      platform: "rutube",
      platformLabel: "Rutube",
      title: v.title,
      channel: v.author?.name || "Rutube Автор",
      views: v.hits ? `${Math.floor(v.hits / 1000) || v.hits} просм.` : "Rutube",
      duration: v.duration ? `${Math.floor(v.duration / 60)}:${String(v.duration % 60).padStart(2, "0")}` : "Видео",
      thumb: v.thumbnail_url,
      embedUrl: `https://rutube.ru/play/embed/${v.id}`
    }));
  } catch (_) {
    return [];
  }
}

async function fetchVKList(query) {
  try {
    const res = await fetch(`https://vk.com/video?q=${encodeURIComponent(query)}`, {
      headers: {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept-Language": "ru-RU,ru;q=0.9"
      }
    });
    const html = await res.text();
    const items = [];
    const regex = /data-id="(-?\d+_\d+)"[\s\S]*?alt="([^"]+)"[\s\S]*?src="(https:\/\/[^"]+\.(?:jpg|webp)[^"]*)"/g;
    let m;
    while ((m = regex.exec(html)) !== null && items.length < 10) {
      const [oid, vid] = m[1].split("_");
      items.push({
        id: `vk-${m[1]}`,
        rawId: m[1],
        platform: "vk",
        platformLabel: "VK Видео",
        title: m[2].replace(/&quot;/g, '"').replace(/&amp;/g, "&"),
        channel: "VK Видео",
        views: "VK Видео",
        duration: "HD",
        thumb: m[3].replace(/&amp;/g, "&"),
        embedUrl: `https://vk.com/video_ext.php?oid=${oid}&id=${vid}&hd=2`
      });
    }
    return items;
  } catch (_) {
    return [];
  }
}
