// Serves the static site from dist/. When a request asks for Markdown
// (Accept: text/markdown), it returns the page's index.md copy instead, which md.py writes at build time.
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const wantsMd = /text\/markdown/i.test(request.headers.get("Accept") || "");
    const isPage = !/\.[a-z0-9]+$/i.test(url.pathname) && !url.pathname.startsWith("/go/");
    const mdPath = url.pathname.replace(/\/?$/, "/") + "index.md";

    if (wantsMd && isPage && (request.method === "GET" || request.method === "HEAD")) {
      const res = await env.ASSETS.fetch(new Request(new URL(mdPath, url.origin), { method: request.method }));
      if (res.ok) return markdown(res);
    }

    const res = await env.ASSETS.fetch(request);
    if (url.pathname.endsWith(".md")) return markdown(res);
    if (isPage && (res.headers.get("Content-Type") || "").includes("text/html")) {
      const h = new Headers(res.headers);
      h.append("Vary", "Accept");
      h.append("Link", `<${mdPath}>; rel="alternate"; type="text/markdown"`);
      return new Response(res.body, { status: res.status, statusText: res.statusText, headers: h });
    }
    return res;
  },
};

function markdown(res) {
  const h = new Headers(res.headers);
  h.set("Content-Type", "text/markdown; charset=utf-8");
  h.append("Vary", "Accept");
  h.set("X-Robots-Tag", "noindex"); // keep Google on the HTML pages
  return new Response(res.body, { status: res.status, statusText: res.statusText, headers: h });
}
