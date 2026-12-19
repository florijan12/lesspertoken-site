import express from 'express';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildSite } from './scripts/build-site.ts';

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const DIST = path.join(ROOT, 'dist');
const PORT = Number(process.env.PORT || 3000);

async function start(): Promise<void> {
  if (!fs.existsSync(path.join(DIST, 'index.html'))) {
    await buildSite();
  }

  const app = express();
  app.use(express.json());
  app.use(express.urlencoded({ extended: false }));

  // Local preview stubs matching worker.js endpoints
  app.post('/api/seen', (_req, res) => {
    res.status(204).end();
  });

  app.post('/api/waitlist', (req, res) => {
    const isForm = /application\/x-www-form-urlencoded|multipart\/form-data/i.test(
      req.headers['content-type'] || '',
    );
    const email = String(req.body?.email || '').trim().toLowerCase();
    const ok = /^[^\s@]+@[^\s@]+\.[a-z]{2,}$/i.test(email);
    if (isForm) {
      res.redirect(303, `/check/?joined=${ok ? '1' : '0'}#pro`);
      return;
    }
    res
      .status(ok ? 200 : 400)
      .json({
        ok,
        message: ok
          ? "You're on the list. We'll email you once, when it launches."
          : "That email address doesn't look right.",
      });
  });

  app.post('/api/report', (req, res) => {
    const isForm = /application\/x-www-form-urlencoded|multipart\/form-data/i.test(
      req.headers['content-type'] || '',
    );
    const message = String(req.body?.message || '').trim();
    const ok = message.length >= 5;
    if (isForm) {
      res.redirect(303, `/corrections/?reported=${ok ? '1' : '0'}`);
      return;
    }
    res
      .status(ok ? 200 : 400)
      .json({
        ok,
        message: ok
          ? 'Thanks, we got it. We check every report against the source.'
          : "Please say what's wrong.",
      });
  });

  // Match worker.js behavior: redirect browser visits to /mcp -> /mcp/
  app.get('/mcp', (req, res, next) => {
    if (/text\/html/i.test(req.headers.accept || '')) {
      res.redirect(302, '/mcp/');
      return;
    }
    next();
  });

  // Serve Markdown alternates when Accept: text/markdown is requested (matches worker.js)
  app.use((req, res, next) => {
    if (req.method !== 'GET' && req.method !== 'HEAD') {
      next();
      return;
    }

    const reqPath = req.path;
    const isPage = !/\.[a-z0-9]+$/i.test(reqPath) && !reqPath.startsWith('/go/');
    const normalizedDir = reqPath.replace(/\/?$/, '/');
    const mdRelPath = path.join(normalizedDir, 'index.md').replace(/^\/+/, '');
    const mdFullPath = path.resolve(DIST, mdRelPath);

    if (
      isPage &&
      /text\/markdown/i.test(req.headers.accept || '') &&
      mdFullPath.startsWith(DIST + path.sep) &&
      fs.existsSync(mdFullPath)
    ) {
      res.setHeader('Content-Type', 'text/markdown; charset=utf-8');
      res.setHeader('Vary', 'Accept');
      res.setHeader('X-Robots-Tag', 'noindex');
      res.sendFile(mdFullPath);
      return;
    }

    if (reqPath.endsWith('.md')) {
      res.setHeader('Content-Type', 'text/markdown; charset=utf-8');
      res.setHeader('Vary', 'Accept');
      res.setHeader('X-Robots-Tag', 'noindex');
    } else if (isPage) {
      res.setHeader('Vary', 'Accept');
      res.setHeader('Link', `<${normalizedDir}index.md>; rel="alternate"; type="text/markdown"`);
    }

    next();
  });

  // Static site assets built into dist/
  app.use(
    express.static(DIST, {
      extensions: ['html'],
      redirect: true,
    }),
  );

  // Clean 404 fallback
  app.use((_req, res) => {
    const notFound = path.join(DIST, '404.html');
    if (fs.existsSync(notFound)) {
      res.status(404).sendFile(notFound);
      return;
    }
    res.status(404).send('Not found');
  });

  app.listen(PORT, '0.0.0.0', () => {
    console.log(`LessPerToken preview server running at http://0.0.0.0:${PORT}`);
  });
}

start().catch((err) => {
  console.error('Failed to start server:', err);
  process.exit(1);
});
