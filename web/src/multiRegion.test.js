import assert from "node:assert/strict";
import test from "node:test";
import {
	buildDomainOutlinesGeoJson,
	computeCombinedSummaryStats,
	findRegionAtLngLat,
	loadRegionsCatalog,
	resolveRegionScenario,
} from "./multiRegion.js";

function makeJsonResponse(body, status = 200) {
	return {
		ok: status >= 200 && status < 300,
		status,
		headers: new Headers({ "content-type": "application/json" }),
		async json() {
			return body;
		},
	};
}

test("loadRegionsCatalog loads multi-region regions.json and all per-region manifests", async () => {
	const mockData = {
		"/data/latest.json": {
			version: "v0.8.0",
			manifest: "v0.7.0/manifest.json",
			regions: "v0.8.0/regions.json",
		},
		"/data/v0.8.0/regions.json": {
			version: "v0.8.0",
			default_camera: { center: [-122.28, 37.62], zoom: 9.8 },
			regions: [
				{
					id: "sf_citywide",
					label: "San Francisco",
					bounds: [-122.517, 37.703, -122.369, 37.815],
					center: [-122.443, 37.759],
					zoom: 12.2,
					modes: ["rain", "compound", "coast"],
					manifest_url: "/data/v0.7.0/manifest.json",
				},
				{
					id: "sfc_epa",
					label: "San Francisquito Creek / East Palo Alto",
					bounds: [-122.193, 37.418, -122.095, 37.487],
					center: [-122.144, 37.452],
					zoom: 12.8,
					modes: ["rain", "compound", "coast"],
					manifest_url: "/data/v0.8.0/sfc_epa/manifest.json",
				},
			],
		},
		"/data/v0.7.0/manifest.json": {
			version: "v0.7.0",
			scenarios: [
				{
					id: "sf_100yr_slr0ft_depth",
					mode: "compound",
					storm: "100yr",
					slr_ft: 0,
					metric: "depth",
					wet_area_km2: 14.2,
					max_depth_m: 2.4,
					url: "/data/v0.7.0/sf.tif",
				},
			],
		},
		"/data/v0.8.0/sfc_epa/manifest.json": {
			version: "v0.8.0",
			scenarios: [
				{
					id: "sfc_epa_100yr_slr0ft_depth",
					mode: "compound",
					storm: "100yr",
					slr_ft: 0,
					metric: "depth",
					wet_area_km2: 9.18,
					max_depth_m: 9.45,
					url: "/data/v0.8.0/sfc_epa/sfc.tif",
				},
			],
		},
	};

	const catalog = await loadRegionsCatalog({
		rawBaseUrl: "/data",
		rawDataVersion: "",
		origin: "",
		fetchImpl: async (url) =>
			mockData[url]
				? makeJsonResponse(mockData[url])
				: makeJsonResponse({}, 404),
	});

	assert.equal(catalog.isMultiRegion, true);
	assert.equal(catalog.regions.length, 2);
	assert.equal(catalog.regions[0].id, "sf_citywide");
	assert.equal(catalog.regions[1].id, "sfc_epa");
});

test("findRegionAtLngLat routes clicks to containing region bbox", () => {
	const regions = [
		{
			id: "sf_citywide",
			label: "San Francisco",
			bounds: [-122.517, 37.703, -122.369, 37.815],
		},
		{
			id: "sfc_epa",
			label: "San Francisquito Creek / East Palo Alto",
			bounds: [-122.193, 37.418, -122.095, 37.487],
		},
	];
	assert.equal(
		findRegionAtLngLat(regions, { lng: -122.42, lat: 37.76 })?.id,
		"sf_citywide",
	);
	assert.equal(
		findRegionAtLngLat(regions, { lng: -122.14, lat: 37.46 })?.id,
		"sfc_epa",
	);
	assert.equal(findRegionAtLngLat(regions, { lng: -122.3, lat: 37.6 }), null);
});

test("resolveRegionScenario hides inland-only regions in Coast Only mode", () => {
	const inlandRegion = {
		id: "inland_demo",
		modes: ["rain"],
		scenarios: [
			{
				id: "inland_100yr_rain",
				mode: "rain",
				storm: "100yr",
				slr_ft: null,
				metric: "depth",
				url: "/data/inland.tif",
			},
		],
	};
	assert.equal(
		resolveRegionScenario(inlandRegion, {
			mode: "coast",
			coastalTier: "winter_tide",
			slrFt: 0,
			metric: "depth",
		}),
		null,
	);
	assert.equal(
		resolveRegionScenario(inlandRegion, {
			mode: "rain",
			storm: "100yr",
			slrFt: null,
			metric: "depth",
		})?.id,
		"inland_100yr_rain",
	);
});

test("buildDomainOutlinesGeoJson and computeCombinedSummaryStats aggregate regions cleanly", () => {
	const outlines = buildDomainOutlinesGeoJson([
		{
			id: "sf_citywide",
			label: "San Francisco",
			bounds: [-122.5, 37.7, -122.3, 37.8],
		},
	]);
	assert.equal(outlines.features.length, 1);
	assert.equal(outlines.features[0].geometry.type, "Polygon");

	const stats = computeCombinedSummaryStats([
		{ scenario: { wet_area_km2: 14.2, max_depth_m: 2.4 } },
		{ scenario: { wet_area_km2: 9.18, max_depth_m: 9.45 } },
	]);
	assert.equal(Number(stats.wet_area_km2.toFixed(2)), 23.38);
	assert.equal(stats.max_depth_m, 9.45);
});
