const USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

function stripHtml(html) {
  return html
    .replace(/<script[\s\S]*?<\/script>/gi, " ")
    .replace(/<style[\s\S]*?<\/style>/gi, " ")
    .replace(/<svg[\s\S]*?<\/svg>/gi, " ")
    .replace(/<[^>]+>/g, " ")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/[ \t]+/g, " ")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

export async function customWebSearch(query, maxResults = 5) {
  const limit = Math.max(1, Math.min(10, Number(maxResults) || 5));
  const results = [];
  let error = null;
  try {
    const resp = await fetch("https://html.duckduckgo.com/html/", {
      method: "POST",
      headers: {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8",
      },
      body: new URLSearchParams({ q: query }).toString(),
    });
    const html = await resp.text();
    const linkRx = /<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>([\s\S]*?)<\/a>/gi;
    const snipRx = /<a[^>]*class="result__snippet"[^>]*>([\s\S]*?)<\/a>/gi;
    const links = [...html.matchAll(linkRx)];
    const snips = [...html.matchAll(snipRx)];

    for (let i = 0; i < links.length && results.length < limit; i++) {
      let url = links[i][1];
      if (url.startsWith("//")) url = "https:" + url;
      try {
        const parsed = new URL(url);
        if (parsed.hostname.includes("duckduckgo.com") && parsed.searchParams.get("uddg")) {
          url = decodeURIComponent(parsed.searchParams.get("uddg"));
        }
      } catch {}
      const title = stripHtml(links[i][2]);
      const snippet = snips[i] ? stripHtml(snips[i][1]) : "";
      if (title && url) results.push({ title, url, snippet });
    }
  } catch (err) {
    error = String(err.message || err);
  }
  return { query, count: results.length, results, error };
}

export async function fetchPageExcerpt(url, maxChars = 12000) {
  try {
    const resp = await fetch(url, { headers: { "User-Agent": USER_AGENT }, redirect: "follow" });
    if (!resp.ok) return { url, text: "", error: `HTTP ${resp.status}` };
    const ctype = (resp.headers.get("content-type") || "").toLowerCase();
    const raw = await resp.text();
    if (ctype.includes("text/plain") || ctype.includes("text/markdown") || /\.(md|json|txt)$/i.test(url)) {
      return { url, text: raw.slice(0, maxChars), error: null };
    }
    return { url, text: stripHtml(raw).slice(0, maxChars), error: null };
  } catch (err) {
    return { url, text: "", error: String(err.message || err) };
  }
}

export async function fetchUrlSmart(url, maxChars = 12000) {
  const clean = url.trim();
  const blobM = clean.match(/^https?:\/\/github\.com\/([^/]+)\/([^/]+)\/blob\/([^/]+)\/(.*)$/);
  if (blobM) {
    return fetchPageExcerpt(`https://raw.githubusercontent.com/${blobM[1]}/${blobM[2]}/${blobM[3]}/${blobM[4]}`, maxChars);
  }
  const repoM = clean.match(/^https?:\/\/github\.com\/([^/]+)\/([^/?#]+)\/?$/);
  if (repoM) {
    const owner = repoM[1];
    const repo = repoM[2].replace(/\.git$/, "");
    const cands = [
      `https://raw.githubusercontent.com/${owner}/${repo}/main/SKILL.md`,
      `https://raw.githubusercontent.com/${owner}/${repo}/main/README.md`,
      `https://raw.githubusercontent.com/${owner}/${repo}/master/SKILL.md`,
      `https://raw.githubusercontent.com/${owner}/${repo}/master/README.md`,
    ];
    for (const cand of cands) {
      const r = await fetchPageExcerpt(cand, maxChars);
      if (!r.error && r.text.length > 30) return r;
    }
  }
  return fetchPageExcerpt(clean, maxChars);
}
