import {
	normalizeDataVersion,
	resolveDataAssetUrl,
	resolveLatestPointerUrl,
	resolveManifestUrl,
} from "./dataUrls.js";
import { getScenarioMode, resolveScenario } from "./scenarioControls.js";

/**
 * Resolve the regions.json index URL, checking latest.json's optional "regions"
 * field first when VITE_DATA_VERSION is not pinned.
 */
export async function resolveRegionsIndexUrl({
	rawBaseUrl,
	rawDataVersion,
	origin = "",
	fetchImpl = fetch,
}) {
	const pinnedVersion = normalizeDataVersion(rawDataVersion);
	if (pinnedVersion) {
		return resolveDataAssetUrl(
			`${pinnedVersion}/regions.json`,
			rawBaseUrl,
			origin,
		);
	}

	try {
		const pointerUrl = resolveLatestPointerUrl(rawBaseUrl, origin);
		const resp = await fetchImpl(pointerUrl, { cache: "no-store" });
		if (resp.ok) {
			const ct = resp.headers?.get?.("content-type") ?? "";
			if (!/text\/html/i.test(ct)) {
				const pointer = await resp.json();
				const regionsPath =
					typeof pointer?.regions === "string" ? pointer.regions.trim() : "";
				if (regionsPath) {
					return resolveDataAssetUrl(regionsPath, rawBaseUrl, origin);
				}
			}
		}
	} catch {
		// Fall through to root regions.json
	}

	return resolveDataAssetUrl("regions.json", rawBaseUrl, origin);
}

/**
 * Load the multi-region catalog (regions.json + each region's manifest.json),
 * falling back cleanly to a single-region manifest.json when regions.json is absent.
 */
export async function loadRegionsCatalog({
	rawBaseUrl,
	rawDataVersion,
	origin = "",
	fetchImpl = fetch,
}) {
	const regionsUrl = await resolveRegionsIndexUrl({
		rawBaseUrl,
		rawDataVersion,
		origin,
		fetchImpl,
	});

	let indexPayload = null;
	try {
		const idxResp = await fetchImpl(regionsUrl, { cache: "no-store" });
		if (idxResp.ok) {
			const ct = idxResp.headers?.get?.("content-type") ?? "";
			if (!/text\/html/i.test(ct)) {
				const parsed = await idxResp.json();
				if (Array.isArray(parsed?.regions) && parsed.regions.length > 0) {
					indexPayload = parsed;
				}
			}
		}
	} catch {
		indexPayload = null;
	}

	if (indexPayload) {
		const loaded = await Promise.all(
			indexPayload.regions.map(async (entry) => {
				const manifestUrl = resolveDataAssetUrl(
					entry.manifest_url,
					rawBaseUrl,
					origin,
				);
				try {
					const resp = await fetchImpl(manifestUrl, { cache: "no-store" });
					if (!resp.ok) {
						return null;
					}
					const manifest = await resp.json();
					const scenarios = Array.isArray(manifest?.scenarios)
						? manifest.scenarios
						: [];
					if (scenarios.length === 0) {
						return null;
					}
					const inferredModes =
						Array.isArray(entry.modes) && entry.modes.length > 0
							? entry.modes
							: [...new Set(scenarios.map((s) => getScenarioMode(s)))];
					return {
						id: String(entry.id),
						label: String(entry.label || entry.id),
						bounds: Array.isArray(entry.bounds) ? entry.bounds : null,
						center: Array.isArray(entry.center) ? entry.center : null,
						zoom: Number.isFinite(Number(entry.zoom))
							? Number(entry.zoom)
							: 12.2,
						modes: inferredModes,
						manifestUrl,
						manifest,
						scenarios,
						overlays: manifest?.overlays ?? {},
					};
				} catch {
					return null;
				}
			}),
		);
		const validRegions = loaded.filter(Boolean);
		if (validRegions.length > 0) {
			return {
				isMultiRegion: validRegions.length > 1,
				version: String(
					indexPayload.version || validRegions[0].manifest?.version || "v0.8.0",
				),
				defaultCamera: indexPayload.default_camera ?? {
					center: [-122.28, 37.62],
					zoom: 9.8,
				},
				regions: validRegions,
			};
		}
	}

	// Single-region fallback (backwards compatible with v0.1–v0.7 manifests)
	const manifestUrl = await resolveManifestUrl({
		rawBaseUrl,
		rawDataVersion,
		origin,
		fetchImpl,
	});
	const resp = await fetchImpl(manifestUrl, { cache: "no-store" });
	if (!resp.ok) {
		throw new Error(`HTTP ${resp.status} loading manifest.json`);
	}
	const manifest = await resp.json();
	const scenarios = Array.isArray(manifest?.scenarios)
		? manifest.scenarios
		: [];
	if (scenarios.length === 0) {
		throw new Error("manifest.json contains no scenarios");
	}
	return {
		isMultiRegion: false,
		version: String(manifest?.version || "v0.7.0"),
		defaultCamera: { center: [-122.443, 37.759], zoom: 12.2 },
		regions: [
			{
				id: "sf_citywide",
				label: "San Francisco",
				bounds: [-122.517, 37.703, -122.369, 37.815],
				center: [-122.443, 37.759],
				zoom: 12.2,
				modes: [...new Set(scenarios.map((s) => getScenarioMode(s)))],
				manifestUrl,
				manifest,
				scenarios,
				overlays: manifest?.overlays ?? {},
			},
		],
	};
}

/**
 * Resolve the active scenario for a single region given the UI selection.
 * Returns null if the region does not support the active hazard mode
 * (e.g., an inland-only domain when Coast Only is selected).
 */
export function resolveRegionScenario(region, selection) {
	if (
		!region ||
		!Array.isArray(region.scenarios) ||
		region.scenarios.length === 0
	) {
		return null;
	}
	const mode = selection?.mode ?? "compound";
	if (Array.isArray(region.modes) && !region.modes.includes(mode)) {
		return null;
	}
	return resolveScenario(region.scenarios, selection);
}

/**
 * Return the region whose WGS84 bounding box [west, south, east, north] contains
 * the clicked { lng, lat } coordinate, or null if outside all modeled domains.
 */
export function findRegionAtLngLat(regions, lngLat) {
	if (!Array.isArray(regions) || !lngLat) {
		return null;
	}
	const lng = Number(lngLat.lng);
	const lat = Number(lngLat.lat);
	if (!Number.isFinite(lng) || !Number.isFinite(lat)) {
		return null;
	}
	for (const region of regions) {
		const b = region?.bounds;
		if (!Array.isArray(b) || b.length !== 4) {
			continue;
		}
		if (lng >= b[0] && lng <= b[2] && lat >= b[1] && lat <= b[3]) {
			return region;
		}
	}
	return null;
}

/**
 * Build a GeoJSON FeatureCollection of subtle bounding-box outlines for all
 * modeled regions so users can spot modeled watersheds at Bay-wide zoom.
 */
export function buildDomainOutlinesGeoJson(regions) {
	const features = [];
	for (const region of regions ?? []) {
		const b = region?.bounds;
		if (!Array.isArray(b) || b.length !== 4) {
			continue;
		}
		const [w, s, e, n] = b;
		features.push({
			type: "Feature",
			properties: { id: region.id, label: region.label },
			geometry: {
				type: "Polygon",
				coordinates: [
					[
						[w, s],
						[e, s],
						[e, n],
						[w, n],
						[w, s],
					],
				],
			},
		});
	}
	return { type: "FeatureCollection", features };
}

/**
 * Aggregate wet_area_km2 (sum) and max_depth_m (max) across active region scenarios.
 */
export function computeCombinedSummaryStats(activeRegionScenarios) {
	let totalWetAreaKm2 = 0;
	let maxDepthM = 0;
	let hasAnyStats = false;
	for (const item of activeRegionScenarios ?? []) {
		const sc = item?.scenario;
		if (!sc) {
			continue;
		}
		if (
			typeof sc.wet_area_km2 === "number" &&
			Number.isFinite(sc.wet_area_km2)
		) {
			totalWetAreaKm2 += sc.wet_area_km2;
			hasAnyStats = true;
		}
		if (typeof sc.max_depth_m === "number" && Number.isFinite(sc.max_depth_m)) {
			maxDepthM = Math.max(maxDepthM, sc.max_depth_m);
			hasAnyStats = true;
		}
	}
	return hasAnyStats
		? { wet_area_km2: totalWetAreaKm2, max_depth_m: maxDepthM }
		: null;
}
