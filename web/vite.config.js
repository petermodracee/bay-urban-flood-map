import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_OUTPUTS_DIR = path.resolve(__dirname, "../data/web_outputs");

const MIME_TYPES = {
	".tif": "image/tiff",
	".tiff": "image/tiff",
	".json": "application/json; charset=utf-8",
	".geojson": "application/geo+json; charset=utf-8",
	".pmtiles": "application/octet-stream",
};

/**
 * Serve ../data/web_outputs at /data/ with HTTP Range support so
 * @geomatico/maplibre-cog-protocol can stream local COGs during dev/preview.
 */
function serveWebOutputsPlugin() {
	const middleware = (req, res, next) => {
		if (!req.url?.startsWith("/data/")) {
			return next();
		}

		const reqPath = decodeURIComponent(
			req.url.split("?")[0].slice("/data/".length),
		);
		let filePath = path.resolve(WEB_OUTPUTS_DIR, reqPath);
		if (
			(!filePath.startsWith(WEB_OUTPUTS_DIR + path.sep) ||
				!fs.existsSync(filePath)) &&
			/^v[^/]+\/(.+)$/.test(reqPath)
		) {
			const unversionedPath = reqPath.replace(/^v[^/]+\//, "");
			filePath = path.resolve(WEB_OUTPUTS_DIR, unversionedPath);
		}
		if (
			!filePath.startsWith(WEB_OUTPUTS_DIR + path.sep) ||
			!fs.existsSync(filePath)
		) {
			res.statusCode = 404;
			res.setHeader("Content-Type", "text/plain; charset=utf-8");
			res.end("Not Found");
			return;
		}

		const stat = fs.statSync(filePath);
		if (!stat.isFile()) {
			return next();
		}

		const ext = path.extname(filePath).toLowerCase();
		const contentType = MIME_TYPES[ext] || "application/octet-stream";
		res.setHeader("Content-Type", contentType);
		res.setHeader("Accept-Ranges", "bytes");

		if (req.method === "HEAD") {
			res.setHeader("Content-Length", stat.size);
			res.statusCode = 200;
			res.end();
			return;
		}

		const rangeHeader = req.headers.range;
		if (rangeHeader) {
			const match = /bytes=(\d*)-(\d*)/.exec(rangeHeader);
			if (match) {
				const start = match[1] ? Number.parseInt(match[1], 10) : 0;
				const end = match[2] ? Number.parseInt(match[2], 10) : stat.size - 1;
				if (start >= stat.size || end >= stat.size || start > end) {
					res.statusCode = 416;
					res.setHeader("Content-Range", `bytes */${stat.size}`);
					res.end();
					return;
				}
				res.statusCode = 206;
				res.setHeader("Content-Range", `bytes ${start}-${end}/${stat.size}`);
				res.setHeader("Content-Length", end - start + 1);
				fs.createReadStream(filePath, { start, end }).pipe(res);
				return;
			}
		}

		res.statusCode = 200;
		res.setHeader("Content-Length", stat.size);
		fs.createReadStream(filePath).pipe(res);
	};

	return {
		name: "serve-data-web-outputs",
		configureServer(server) {
			server.middlewares.use(middleware);
		},
		configurePreviewServer(server) {
			server.middlewares.use(middleware);
		},
	};
}

const SITE_VERSION = "v0.8.0";

/**
 * Build-time HTML partial injector for shared doc-page header, 3-column footer,
 * and version string across all static documentation entrypoints (zero extra deps).
 */
function injectSiteChromePlugin() {
	const renderHeader = (prefix, activeKey) => {
		const navItems = [
			{ key: "about", href: `${prefix}about.html`, label: "About" },
			{
				key: "methodology",
				href: `${prefix}methodology.html`,
				label: "Methodology",
			},
			{
				key: "validation",
				href: `${prefix}validation/`,
				label: "Validation",
			},
		];
		const linksHtml = navItems
			.map((item) => {
				const isActive = item.key === activeKey;
				return `<a href="${item.href}" class="nav-link${isActive ? " active" : ""}"${isActive ? ' aria-current="page"' : ""}>${item.label}</a>`;
			})
			.join("\n            ");
		return `<header class="site-header">
      <div class="header-inner">
        <a href="${prefix}" class="brand-link">SF Bay Area Urban Flood Map</a>
        <nav class="header-nav" aria-label="Primary navigation">
          <a href="${prefix}" class="nav-link">&larr; Flood Map</a>
          ${linksHtml}
        </nav>
      </div>
    </header>`;
	};

	const renderFooter = (prefix) => `<footer class="site-footer">
      <div class="footer-grid">
        <div class="footer-col">
          <h4>SF Bay Area Urban Flood Map</h4>
          <p class="footer-blurb">
            Open-source 2D urban stormwater, fluvial creek, and compound sea level rise flood screening for the San Francisco Bay Area (${SITE_VERSION}).
          </p>
          <p class="footer-meta">Code: Apache-2.0 &middot; Docs &amp; Data: CC BY 4.0</p>
        </div>
        <div class="footer-col">
          <h4>Explore &amp; Docs</h4>
          <ul class="footer-col-list">
            <li><a href="${prefix}">Interactive Flood Map</a></li>
            <li><a href="${prefix}about.html">About &amp; Coverage</a></li>
            <li><a href="${prefix}methodology.html">Methodology</a></li>
            <li><a href="${prefix}validation/">Regional Validation</a></li>
            <li><a href="${prefix}run.html">Run Locally / Reproduce</a></li>
          </ul>
        </div>
        <div class="footer-col">
          <h4>Open Science &amp; DOIs</h4>
          <ul class="footer-col-list">
            <li><a href="https://github.com/petermodracee/bay-urban-flood-map" target="_blank" rel="noopener noreferrer">GitHub Repository</a></li>
            <li><a href="https://doi.org/10.5281/zenodo.25042164" target="_blank" rel="noopener noreferrer">Code DOI: 10.5281/zenodo.25042164</a></li>
            <li><a href="https://doi.org/10.5281/zenodo.25041526" target="_blank" rel="noopener noreferrer">Dataset DOI: 10.5281/zenodo.25041526</a></li>
            <li><a href="https://github.com/petermodracee/bay-urban-flood-map/blob/main/docs/DATA_SOURCES.md" target="_blank" rel="noopener noreferrer">Upstream Data Sources</a></li>
          </ul>
        </div>
      </div>
    </footer>`;

	return {
		name: "inject-site-chrome",
		transformIndexHtml(html, ctx) {
			if (
				!html.includes("<!-- SITE_HEADER") &&
				!html.includes("<!-- SITE_FOOTER")
			) {
				return html;
			}
			const relPath = (ctx.path || "").replace(/^\/+/, "");
			const isNested = relPath.startsWith("validation/");
			const prefix = isNested ? "../" : "./";
			let activeKey = "";
			if (relPath.startsWith("about")) {
				activeKey = "about";
			} else if (relPath.startsWith("methodology")) {
				activeKey = "methodology";
			} else if (relPath.startsWith("validation")) {
				activeKey = "validation";
			}
			return html
				.replace(/<!--\s*SITE_HEADER\s*-->/g, renderHeader(prefix, activeKey))
				.replace(/<!--\s*SITE_FOOTER\s*-->/g, renderFooter(prefix))
				.replace(/<!--\s*SITE_VERSION\s*-->/g, SITE_VERSION);
		},
	};
}

export default defineConfig({
	plugins: [serveWebOutputsPlugin(), injectSiteChromePlugin()],
	build: {
		rollupOptions: {
			input: {
				main: path.resolve(__dirname, "index.html"),
				about: path.resolve(__dirname, "about.html"),
				methodology: path.resolve(__dirname, "methodology.html"),
				run: path.resolve(__dirname, "run.html"),
				validation: path.resolve(__dirname, "validation/index.html"),
				validationSf: path.resolve(__dirname, "validation/sf.html"),
				validationSfcEpa: path.resolve(__dirname, "validation/sfc-epa.html"),
			},
		},
	},
});
