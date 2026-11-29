import assert from "node:assert/strict";
import test from "node:test";
import {
	buildGeocoderUrl,
	computePointAttribution,
	findCompanionScenarios,
	formatEmptyScenarioNotice,
	formatManifestSubtitle,
	formatOpcPathway,
	formatScenarioStats,
	formatSlrOptionLabel,
	formatUrlHash,
	getAvailableModes,
	getAvailableSlrLevels,
	getAvailableStorms,
	getRainBoundaryLabel,
	getScenarioMode,
	groupAvailableEventsForMode,
	groupAvailableStorms,
	hasDeltaForSelection,
	hasSynergyForSelection,
	isEmptyScenario,
	isHistoricalStorm,
	isInlandOnlyManifest,
	parseUrlHash,
	resolveDefaultMode,
	resolveScenario,
} from "./scenarioControls.js";

const SAMPLE_SCENARIOS = [
	{
		id: "sf_citywide_100yr_slr0ft_depth",
		storm: "100yr",
		slr_ft: 0,
		metric: "depth",
		opc_2024_pathway: "Baseline (Present Day)",
	},
	{
		id: "sf_citywide_100yr_slr3ft_depth",
		storm: "100yr",
		slr_ft: 3,
		metric: "depth",
		opc_2024_pathway: "2024 CA OPC Intermediate (~2100)",
	},
	{
		id: "sf_citywide_100yr_slr3ft_delta",
		storm: "100yr",
		slr_ft: 3,
		metric: "delta",
		opc_2024_pathway: "2024 CA OPC Intermediate (~2100)",
	},
	{
		id: "sf_citywide_ar_20221231_depth",
		storm: "ar_20221231",
		slr_ft: 0,
		metric: "depth",
		opc_2024_pathway: "Observed Hindcast (NOAA 9414290)",
	},
];

const V07_SCENARIOS = [
	{
		id: "sf_citywide_100yr_slr0ft_depth",
		mode: "compound",
		coastal_tier: "winter_tide",
		storm: "100yr",
		slr_ft: 0,
		metric: "depth",
		wet_area_km2: 7.37,
		max_depth_m: 7.97,
		url: "/data/v0.7.0/sf_citywide_100yr_slr0ft_depth_3857.tif",
	},
	{
		id: "sf_citywide_100yr_slr3ft_depth",
		mode: "compound",
		coastal_tier: "winter_tide",
		storm: "100yr",
		slr_ft: 3,
		metric: "depth",
		wet_area_km2: 8.62,
		max_depth_m: 7.97,
		url: "/data/v0.7.0/sf_citywide_100yr_slr3ft_depth_3857.tif",
	},
	{
		id: "sf_citywide_100yr_slr3ft_delta",
		mode: "compound",
		coastal_tier: "winter_tide",
		storm: "100yr",
		slr_ft: 3,
		metric: "delta",
		wet_area_km2: 2.67,
		max_depth_m: 1.79,
		url: "/data/v0.7.0/sf_citywide_100yr_slr3ft_delta_3857.tif",
	},
	{
		id: "sf_citywide_100yr_slr3ft_synergy",
		mode: "compound",
		coastal_tier: "winter_tide",
		storm: "100yr",
		slr_ft: 3,
		metric: "synergy",
		wet_area_km2: 1.53,
		max_depth_m: 2.03,
		url: "/data/v0.7.0/sf_citywide_100yr_slr3ft_synergy_3857.tif",
	},
	{
		id: "sf_citywide_ar_20221231_depth",
		mode: "compound",
		coastal_tier: "observed",
		storm: "ar_20221231",
		slr_ft: 0,
		metric: "depth",
		wet_area_km2: 2.35,
		max_depth_m: 5.48,
		url: "/data/v0.7.0/sf_citywide_ar_20221231_depth_3857.tif",
	},
	{
		id: "sf_citywide_ar_20221231_synergy",
		mode: "compound",
		coastal_tier: "observed",
		storm: "ar_20221231",
		slr_ft: 0,
		metric: "synergy",
		wet_area_km2: 0.0,
		max_depth_m: 0.0,
		url: "/data/v0.7.0/sf_citywide_ar_20221231_synergy_3857.tif",
	},
	{
		id: "sf_citywide_10yr_rain_depth",
		mode: "rain",
		storm: "10yr",
		slr_ft: null,
		metric: "depth",
		wet_area_km2: 3.1,
		max_depth_m: 5.71,
		url: "/data/v0.7.0/sf_citywide_10yr_rain_depth_3857.tif",
		opc_2024_pathway: "Constant MSL (Rain-Only Coastal Boundary)",
	},
	{
		id: "sf_citywide_100yr_rain_depth",
		mode: "rain",
		storm: "100yr",
		slr_ft: null,
		metric: "depth",
		wet_area_km2: 6.66,
		max_depth_m: 7.98,
		url: "/data/v0.7.0/sf_citywide_100yr_rain_depth_3857.tif",
		opc_2024_pathway: "Constant MSL (Rain-Only Coastal Boundary)",
	},
	{
		id: "sf_citywide_ar_20221231_rain_depth",
		mode: "rain",
		storm: "ar_20221231",
		slr_ft: null,
		metric: "depth",
		wet_area_km2: 2.04,
		max_depth_m: 5.48,
		url: "/data/v0.7.0/sf_citywide_ar_20221231_rain_depth_3857.tif",
	},
	{
		id: "sf_citywide_coast_winter_tide_slr0ft_depth",
		mode: "coast",
		coastal_tier: "winter_tide",
		storm: null,
		slr_ft: 0,
		metric: "depth",
		wet_area_km2: 0.85,
		max_depth_m: 4.18,
		url: "/data/v0.7.0/sf_citywide_coast_winter_tide_slr0ft_depth_3857.tif",
	},
	{
		id: "sf_citywide_coast_winter_tide_slr3ft_depth",
		mode: "coast",
		coastal_tier: "winter_tide",
		storm: null,
		slr_ft: 3,
		metric: "depth",
		wet_area_km2: 2.66,
		max_depth_m: 4.05,
		url: "/data/v0.7.0/sf_citywide_coast_winter_tide_slr3ft_depth_3857.tif",
	},
	{
		id: "sf_citywide_coast_surge_100yr_slr3ft_depth",
		mode: "coast",
		coastal_tier: "surge_100yr",
		storm: null,
		slr_ft: 3,
		metric: "depth",
		wet_area_km2: 4.21,
		max_depth_m: 4.29,
		url: "/data/v0.7.0/sf_citywide_coast_surge_100yr_slr3ft_depth_3857.tif",
	},
	{
		id: "sf_citywide_coast_surge_100yr_slr3ft_delta",
		mode: "coast",
		coastal_tier: "surge_100yr",
		storm: null,
		slr_ft: 3,
		metric: "delta",
		wet_area_km2: 4.21,
		max_depth_m: 3.01,
		url: "/data/v0.7.0/sf_citywide_coast_surge_100yr_slr3ft_delta_3857.tif",
	},
	{
		id: "sf_citywide_ar_20221231_coast_depth",
		mode: "coast",
		coastal_tier: "observed",
		storm: "ar_20221231",
		slr_ft: 0,
		metric: "depth",
		wet_area_km2: 0.5,
		max_depth_m: 1.75,
		url: "/data/v0.7.0/sf_citywide_ar_20221231_coast_depth_3857.tif",
	},
];

test("getAvailableStorms and getAvailableSlrLevels extract unique sorted controls", () => {
	const storms = getAvailableStorms(SAMPLE_SCENARIOS);
	assert.deepEqual(
		storms.map((s) => s.id),
		["100yr", "ar_20221231"],
	);
	assert.equal(storms[1].label, "Dec 31, 2022 Atmospheric River");

	assert.deepEqual(getAvailableSlrLevels(SAMPLE_SCENARIOS, "100yr"), [0, 3]);
	assert.deepEqual(getAvailableSlrLevels(SAMPLE_SCENARIOS, "ar_20221231"), [0]);
	assert.equal(formatSlrOptionLabel(3), "+3 ft SLR (~2080–2100)");
});

test("hasDeltaForSelection and resolveScenario handle depth, delta, and fallback", () => {
	assert.equal(hasDeltaForSelection(SAMPLE_SCENARIOS, "100yr", 0), false);
	assert.equal(hasDeltaForSelection(SAMPLE_SCENARIOS, "100yr", 3), true);
	assert.equal(hasDeltaForSelection(SAMPLE_SCENARIOS, "ar_20221231", 0), false);

	const deltaPick = resolveScenario(SAMPLE_SCENARIOS, {
		storm: "100yr",
		slrFt: 3,
		metric: "delta",
	});
	assert.equal(deltaPick?.id, "sf_citywide_100yr_slr3ft_delta");
	assert.equal(formatOpcPathway(deltaPick), "2024 CA OPC Intermediate (~2100)");

	// Auto-falls back to depth when delta is unavailable at 0 ft or on AR hindcast
	const fallbackZero = resolveScenario(SAMPLE_SCENARIOS, {
		storm: "100yr",
		slrFt: 0,
		metric: "delta",
	});
	assert.equal(fallbackZero?.id, "sf_citywide_100yr_slr0ft_depth");

	const fallbackAr = resolveScenario(SAMPLE_SCENARIOS, {
		storm: "ar_20221231",
		slrFt: 3,
		metric: "delta",
	});
	assert.equal(fallbackAr?.id, "sf_citywide_ar_20221231_depth");
});

test("groupAvailableStorms, formatManifestSubtitle, URL hash, and geocoder helpers", () => {
	assert.equal(isHistoricalStorm("ar_20221231"), true);
	assert.equal(isHistoricalStorm("100yr"), false);

	const grouped = groupAvailableStorms(SAMPLE_SCENARIOS);
	assert.deepEqual(
		grouped.design.map((s) => s.id),
		["100yr"],
	);
	assert.deepEqual(
		grouped.historical.map((s) => s.id),
		["ar_20221231"],
	);

	assert.equal(
		formatManifestSubtitle({
			version: "0.6",
			drainage_tier: "tier0",
			rain_source: "mrms",
		}),
		"v0.6 San Francisco (2 m Subgrid · tier0 · mrms)",
	);
	assert.equal(
		formatManifestSubtitle({
			version: "v0.7.0",
			drainage_tier: "tier0",
			rain_source: "mrms",
		}),
		"v0.7.0 San Francisco (2 m Subgrid · tier0 · mrms)",
	);

	const hash = formatUrlHash({
		mode: "compound",
		storm: "ar_20211024",
		slrFt: 0,
		metric: "synergy",
		lat: 37.734,
		lng: -122.411,
		zoom: 15,
		terrain3d: true,
	});
	const parsed = parseUrlHash(hash);
	assert.equal(parsed.mode, "compound");
	assert.equal(parsed.storm, "ar_20211024");
	assert.equal(parsed.slrFt, 0);
	assert.equal(parsed.metric, "synergy");
	assert.equal(parsed.lat, 37.734);
	assert.equal(parsed.lng, -122.411);
	assert.equal(parsed.zoom, 15);
	assert.equal(parsed.terrain3d, true);

	// Backwards compatibility: pre-v0.7 hash without mode omits mode (defaults to compound)
	const legacy = parseUrlHash("#storm=100yr&slr=3&metric=delta");
	assert.equal(legacy.mode, undefined);
	assert.equal(legacy.storm, "100yr");
	assert.equal(legacy.slrFt, 3);
	assert.equal(legacy.metric, "delta");

	// Coast-only hash uses tier param for design coastal tiers
	const coastHash = formatUrlHash({
		mode: "coast",
		coastalTier: "surge_100yr",
		slrFt: 3,
		metric: "delta",
	});
	const parsedCoast = parseUrlHash(coastHash);
	assert.equal(parsedCoast.mode, "coast");
	assert.equal(parsedCoast.coastalTier, "surge_100yr");
	assert.equal(parsedCoast.slrFt, 3);
	assert.equal(parsedCoast.metric, "delta");

	const url = buildGeocoderUrl("Alemany Blvd");
	assert.ok(url.startsWith("https://photon.komoot.io/api/?"));
	assert.ok(url.includes("bbox=-122.53%2C37.70%2C-122.35%2C37.83"));
});

test("v0.7 3-way hazard modes, event grouping, and scenario resolution", () => {
	assert.equal(getScenarioMode({ storm: "100yr" }), "compound");
	assert.deepEqual(getAvailableModes(V07_SCENARIOS), [
		"rain",
		"compound",
		"coast",
	]);
	assert.equal(isInlandOnlyManifest(V07_SCENARIOS), false);
	assert.equal(resolveDefaultMode(V07_SCENARIOS), "compound");
	assert.equal(resolveDefaultMode(V07_SCENARIOS, "coast"), "coast");

	// Rain-only orders 100yr before 10yr and locks metric to depth
	const rainEvents = groupAvailableEventsForMode(V07_SCENARIOS, "rain");
	assert.deepEqual(
		rainEvents.design.map((e) => e.id),
		["100yr", "10yr"],
	);
	assert.equal(rainEvents.design[0].label, "100-Yr Design Storm (Rain Only)");
	assert.deepEqual(getAvailableSlrLevels(V07_SCENARIOS, "100yr", "rain"), []);
	assert.equal(hasDeltaForSelection(V07_SCENARIOS, "100yr", 3, "rain"), false);
	assert.equal(
		hasSynergyForSelection(V07_SCENARIOS, "100yr", 0, "rain"),
		false,
	);
	const rainPick = resolveScenario(V07_SCENARIOS, {
		mode: "rain",
		storm: "100yr",
		metric: "delta",
	});
	assert.equal(rainPick?.id, "sf_citywide_100yr_rain_depth");
	assert.equal(
		getRainBoundaryLabel(V07_SCENARIOS, rainPick),
		"Constant MSL (Bay)",
	);

	// Coast-only groups design coastal tiers and observed AR tides
	const coastEvents = groupAvailableEventsForMode(V07_SCENARIOS, "coast");
	assert.deepEqual(
		coastEvents.design.map((e) => e.id),
		["winter_tide", "surge_100yr"],
	);
	assert.deepEqual(
		coastEvents.historical.map((e) => e.id),
		["ar_20221231"],
	);
	assert.deepEqual(
		getAvailableSlrLevels(V07_SCENARIOS, "winter_tide", "coast"),
		[0, 3],
	);
	assert.equal(
		hasDeltaForSelection(V07_SCENARIOS, "surge_100yr", 3, "coast"),
		true,
	);
	assert.equal(
		hasSynergyForSelection(V07_SCENARIOS, "surge_100yr", 3, "coast"),
		false,
	);
	const coastDelta = resolveScenario(V07_SCENARIOS, {
		mode: "coast",
		coastalTier: "surge_100yr",
		slrFt: 3,
		metric: "delta",
	});
	assert.equal(coastDelta?.id, "sf_citywide_coast_surge_100yr_slr3ft_delta");

	const coastAr = resolveScenario(V07_SCENARIOS, {
		mode: "coast",
		storm: "ar_20221231",
		slrFt: 0,
		metric: "depth",
	});
	assert.equal(coastAr?.id, "sf_citywide_ar_20221231_coast_depth");

	// Compound supports synergy on both design storms and historical ARs
	assert.equal(
		hasSynergyForSelection(V07_SCENARIOS, "100yr", 3, "compound"),
		true,
	);
	assert.equal(
		hasSynergyForSelection(V07_SCENARIOS, "ar_20221231", 0, "compound"),
		true,
	);
	const synergyPick = resolveScenario(V07_SCENARIOS, {
		mode: "compound",
		storm: "100yr",
		slrFt: 3,
		metric: "synergy",
	});
	assert.equal(synergyPick?.id, "sf_citywide_100yr_slr3ft_synergy");
});

test("inland-only manifest gracefully degrades to rain-only mode", () => {
	const inlandScenarios = [
		{
			id: "sanjose_100yr_rain_depth",
			mode: "rain",
			storm: "100yr",
			slr_ft: null,
			metric: "depth",
			wet_area_km2: 4.12,
			max_depth_m: 1.85,
		},
		{
			id: "sanjose_10yr_rain_depth",
			mode: "rain",
			storm: "10yr",
			slr_ft: null,
			metric: "depth",
			wet_area_km2: 1.9,
			max_depth_m: 1.1,
		},
	];

	assert.deepEqual(getAvailableModes(inlandScenarios), ["rain"]);
	assert.equal(isInlandOnlyManifest(inlandScenarios), true);
	assert.equal(resolveDefaultMode(inlandScenarios), "rain");
	assert.equal(resolveDefaultMode(inlandScenarios, "compound"), "rain");
	assert.equal(resolveDefaultMode(inlandScenarios, "coast"), "rain");
	assert.equal(
		getRainBoundaryLabel(inlandScenarios, inlandScenarios[0]),
		"Free Outflow",
	);
});

test("findCompanionScenarios and computePointAttribution attribute compound depth", () => {
	const designCompound = V07_SCENARIOS.find(
		(s) => s.id === "sf_citywide_100yr_slr3ft_depth",
	);
	const companions = findCompanionScenarios(V07_SCENARIOS, designCompound);
	assert.equal(companions.compoundDepth?.id, "sf_citywide_100yr_slr3ft_depth");
	assert.equal(companions.rain?.id, "sf_citywide_100yr_rain_depth");
	assert.equal(
		companions.coast?.id,
		"sf_citywide_coast_winter_tide_slr3ft_depth",
	);
	assert.equal(companions.synergy?.id, "sf_citywide_100yr_slr3ft_synergy");

	const arCompound = V07_SCENARIOS.find(
		(s) => s.id === "sf_citywide_ar_20221231_depth",
	);
	const arCompanions = findCompanionScenarios(V07_SCENARIOS, arCompound);
	assert.equal(arCompanions.rain?.id, "sf_citywide_ar_20221231_rain_depth");
	assert.equal(arCompanions.coast?.id, "sf_citywide_ar_20221231_coast_depth");

	const attr = computePointAttribution({
		compoundM: 0.8,
		rainM: 0.5,
		coastM: 0.3,
	});
	assert.equal(attr.isDry, false);
	assert.equal(attr.compoundM, 0.8);
	assert.equal(attr.rainM, 0.5);
	assert.equal(attr.coastM, 0.3);
	assert.ok(Math.abs(attr.synergyM - 0.3) < 1e-9);

	const dryAttr = computePointAttribution({
		compoundM: -9999,
		rainM: 0.01,
		coastM: Number.NaN,
	});
	assert.equal(dryAttr.isDry, true);
	assert.equal(dryAttr.synergyM, 0);
});

test("empty-scenario notice and summary stats formatting", () => {
	const emptySynergy = V07_SCENARIOS.find(
		(s) => s.id === "sf_citywide_ar_20221231_synergy",
	);
	assert.equal(isEmptyScenario(emptySynergy), true);
	assert.equal(
		formatEmptyScenarioNotice(emptySynergy),
		"No compound synergy ≥ 2 in (0.05 m) for this scenario.",
	);
	assert.equal(formatScenarioStats(emptySynergy), "Wet area: 0.00 km²");

	const wetDepth = V07_SCENARIOS.find(
		(s) => s.id === "sf_citywide_100yr_slr0ft_depth",
	);
	assert.equal(isEmptyScenario(wetDepth), false);
	assert.equal(formatEmptyScenarioNotice(wetDepth), "");
	assert.ok(formatScenarioStats(wetDepth).includes("7.37 km²"));
	assert.ok(formatScenarioStats(wetDepth).includes("7.97 m"));
});
