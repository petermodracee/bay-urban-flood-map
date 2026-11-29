import {
	formatDepth,
	isDryOrNoData,
	MIN_FLOOD_DEPTH_M,
} from "./floodColors.js";

export const HAZARD_MODES = ["rain", "compound", "coast"];

export const STORM_LABELS = {
	"100yr": "100-Yr Rain + High Tide (Stress Scenario)",
	"10yr": "10-Yr Rain + High Tide (Stress Scenario)",
	ar_20211024: "Oct 24, 2021 Atmospheric River",
	ar_20221231: "Dec 31, 2022 Atmospheric River",
	ar_20230109: "Jan 9, 2023 Atmospheric River",
	ar_20241122: "Nov 22, 2024 Atmospheric River",
};

export const RAIN_STORM_LABELS = {
	"100yr": "100-Yr Design Storm (Rain Only)",
	"10yr": "10-Yr Design Storm (Rain Only)",
	ar_20211024: "Oct 24, 2021 Atmospheric River",
	ar_20221231: "Dec 31, 2022 Atmospheric River",
	ar_20230109: "Jan 9, 2023 Atmospheric River",
	ar_20241122: "Nov 22, 2024 Atmospheric River",
};

export const COASTAL_TIER_LABELS = {
	winter_tide: "Winter Storm Tide (MHHW + 0.35 m)",
	surge_100yr: "100-Yr Coastal Surge (NOAA 1% AEP)",
};

const DESIGN_STORM_ORDER = ["100yr", "10yr"];
const COASTAL_TIER_ORDER = ["winter_tide", "surge_100yr"];

export const HOTSPOTS = [
	{ id: "alemany", label: "Alemany", lng: -122.411, lat: 37.734, zoom: 15.0 },
	{
		id: "soma",
		label: "SOMA / Mission Bay",
		lng: -122.398,
		lat: 37.775,
		zoom: 14.8,
	},
	{
		id: "bayview",
		label: "Bayview / Islais",
		lng: -122.393,
		lat: 37.743,
		zoom: 14.5,
	},
	{
		id: "sunset",
		label: "Sunset / Wawona",
		lng: -122.495,
		lat: 37.737,
		zoom: 15.0,
	},
];

export function isHistoricalStorm(stormId) {
	return String(stormId ?? "").startsWith("ar_");
}

export function getScenarioMode(scenario) {
	const raw = scenario?.mode;
	if (raw === "rain" || raw === "coast" || raw === "compound") {
		return raw;
	}
	return "compound";
}

export function getAvailableModes(scenarios) {
	const present = new Set();
	for (const sc of scenarios ?? []) {
		present.add(getScenarioMode(sc));
	}
	return HAZARD_MODES.filter((mode) => present.has(mode));
}

export function isInlandOnlyManifest(scenarios) {
	const modes = getAvailableModes(scenarios);
	return modes.length === 1 && modes[0] === "rain";
}

export function resolveDefaultMode(scenarios, requestedMode) {
	const available = getAvailableModes(scenarios);
	if (available.length === 0) {
		return "compound";
	}
	if (requestedMode && available.includes(requestedMode)) {
		return requestedMode;
	}
	if (available.includes("compound")) {
		return "compound";
	}
	if (available.includes("rain")) {
		return "rain";
	}
	return available[0];
}

export function getRainBoundaryLabel(scenarios, scenario) {
	const pathway = String(scenario?.opc_2024_pathway ?? "").toLowerCase();
	if (pathway.includes("outflow")) {
		return "Free Outflow";
	}
	if (isInlandOnlyManifest(scenarios)) {
		return "Free Outflow";
	}
	return "Constant MSL (Bay)";
}

function matchesEventKey(scenario, eventKey, mode) {
	if (!scenario || !eventKey) {
		return false;
	}
	if (mode === "coast") {
		if (isHistoricalStorm(eventKey)) {
			return scenario.storm === eventKey;
		}
		return !scenario.storm && scenario.coastal_tier === eventKey;
	}
	return scenario.storm === eventKey;
}

export function getEventKeyForScenario(scenario) {
	if (!scenario) {
		return null;
	}
	if (getScenarioMode(scenario) === "coast" && !scenario.storm) {
		return scenario.coastal_tier ?? null;
	}
	return scenario.storm ?? null;
}

export function groupAvailableEventsForMode(scenarios, mode = "compound") {
	const filtered = (scenarios ?? []).filter(
		(sc) => getScenarioMode(sc) === mode,
	);

	if (mode === "coast") {
		const seenDesign = new Set();
		const design = [];
		const seenHist = new Set();
		const historical = [];

		for (const sc of filtered) {
			if (sc.storm && isHistoricalStorm(sc.storm)) {
				if (!seenHist.has(sc.storm)) {
					seenHist.add(sc.storm);
					const baseLabel = STORM_LABELS[sc.storm] ?? sc.label ?? sc.storm;
					historical.push({
						id: sc.storm,
						label: `${baseLabel} (Observed Tide)`,
					});
				}
			} else if (sc.coastal_tier && !seenDesign.has(sc.coastal_tier)) {
				seenDesign.add(sc.coastal_tier);
				design.push({
					id: sc.coastal_tier,
					label:
						COASTAL_TIER_LABELS[sc.coastal_tier] ?? sc.label ?? sc.coastal_tier,
				});
			}
		}

		design.sort((a, b) => {
			const ia = COASTAL_TIER_ORDER.indexOf(a.id);
			const ib = COASTAL_TIER_ORDER.indexOf(b.id);
			return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
		});
		return { design, historical };
	}

	const labelMap = mode === "rain" ? RAIN_STORM_LABELS : STORM_LABELS;
	const seen = new Set();
	const storms = [];
	for (const sc of filtered) {
		if (!sc?.storm || seen.has(sc.storm)) {
			continue;
		}
		seen.add(sc.storm);
		storms.push({
			id: sc.storm,
			label: labelMap[sc.storm] ?? sc.label ?? sc.storm,
		});
	}

	const design = storms
		.filter((st) => !isHistoricalStorm(st.id))
		.sort((a, b) => {
			const ia = DESIGN_STORM_ORDER.indexOf(a.id);
			const ib = DESIGN_STORM_ORDER.indexOf(b.id);
			return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
		});
	const historical = storms.filter((st) => isHistoricalStorm(st.id));
	return { design, historical };
}

export function groupAvailableStorms(scenarios) {
	const storms = getAvailableStorms(scenarios);
	return {
		design: storms.filter((st) => !isHistoricalStorm(st.id)),
		historical: storms.filter((st) => isHistoricalStorm(st.id)),
	};
}

export function formatManifestSubtitle(manifest) {
	const rawVersion = String(manifest?.version ?? "").trim();
	const version = rawVersion
		? rawVersion.startsWith("v")
			? rawVersion
			: `v${rawVersion}`
		: "v0.7";
	const parts = ["2 m Subgrid"];
	if (manifest?.drainage_tier) {
		parts.push(manifest.drainage_tier);
	}
	if (manifest?.rain_source) {
		parts.push(manifest.rain_source);
	}
	return `${version} San Francisco (${parts.join(" · ")})`;
}

export function parseUrlHash(hashString) {
	const raw = String(hashString ?? "")
		.replace(/^#/, "")
		.trim();
	if (!raw) {
		return {};
	}
	const params = new URLSearchParams(raw);
	const parsed = {};
	const mode = params.get("mode");
	if (mode === "rain" || mode === "compound" || mode === "coast") {
		parsed.mode = mode;
	}
	const storm = params.get("storm");
	if (storm) {
		parsed.storm = storm;
	}
	const tier = params.get("tier");
	if (tier) {
		parsed.coastalTier = tier;
	}
	const slrRaw = params.get("slr");
	if (slrRaw !== null && slrRaw !== "" && Number.isFinite(Number(slrRaw))) {
		parsed.slrFt = Number(slrRaw);
	}
	const metric = params.get("metric");
	if (metric === "depth" || metric === "delta" || metric === "synergy") {
		parsed.metric = metric;
	}
	const latRaw = params.get("lat");
	const lngRaw = params.get("lng");
	const zRaw = params.get("z");
	if (latRaw !== null && lngRaw !== null) {
		const lat = Number(latRaw);
		const lng = Number(lngRaw);
		if (
			Number.isFinite(lat) &&
			Number.isFinite(lng) &&
			lat >= -90 &&
			lat <= 90 &&
			lng >= -180 &&
			lng <= 180
		) {
			parsed.lat = lat;
			parsed.lng = lng;
		}
	}
	if (zRaw !== null && zRaw !== "" && Number.isFinite(Number(zRaw))) {
		parsed.zoom = Number(zRaw);
	}
	if (params.get("3d") === "1") {
		parsed.terrain3d = true;
	}
	return parsed;
}

export function formatUrlHash({
	mode,
	storm,
	coastalTier,
	slrFt,
	metric,
	lat,
	lng,
	zoom,
	terrain3d,
}) {
	const params = new URLSearchParams();
	if (mode === "rain" || mode === "compound" || mode === "coast") {
		params.set("mode", mode);
	}
	if (mode === "coast" && coastalTier && !isHistoricalStorm(storm)) {
		params.set("tier", coastalTier);
	} else if (storm) {
		params.set("storm", storm);
	}
	if (mode !== "rain" && typeof slrFt === "number" && Number.isFinite(slrFt)) {
		params.set("slr", String(slrFt));
	}
	if (metric) {
		params.set("metric", metric);
	}
	if (typeof lat === "number" && Number.isFinite(lat)) {
		params.set("lat", lat.toFixed(4));
	}
	if (typeof lng === "number" && Number.isFinite(lng)) {
		params.set("lng", lng.toFixed(4));
	}
	if (typeof zoom === "number" && Number.isFinite(zoom)) {
		params.set("z", zoom.toFixed(2));
	}
	if (terrain3d) {
		params.set("3d", "1");
	}
	return `#${params.toString()}`;
}

export function buildGeocoderUrl(query) {
	const q = String(query ?? "").trim();
	const params = new URLSearchParams({
		q,
		bbox: "-122.53,37.70,-122.35,37.83",
		limit: "5",
	});
	return `https://photon.komoot.io/api/?${params.toString()}`;
}

const SLR_LABELS = {
	0: "Today (0 ft SLR)",
	1: "+1 ft SLR (~2040–2050)",
	3: "+3 ft SLR (~2080–2100)",
	5: "+5 ft SLR (~2100)",
};

export function formatSlrOptionLabel(slrFt) {
	if (Object.hasOwn(SLR_LABELS, slrFt)) {
		return SLR_LABELS[slrFt];
	}
	return slrFt === 0 ? "Today (0 ft SLR)" : `+${slrFt} ft SLR`;
}

export function getAvailableStorms(scenarios) {
	const seen = new Set();
	const storms = [];
	for (const sc of scenarios ?? []) {
		if (!sc?.storm || seen.has(sc.storm)) {
			continue;
		}
		seen.add(sc.storm);
		storms.push({
			id: sc.storm,
			label: STORM_LABELS[sc.storm] ?? sc.label ?? sc.storm,
		});
	}
	return storms;
}

export function getAvailableSlrLevels(scenarios, eventKey, mode = "compound") {
	if (mode === "rain") {
		return [];
	}
	const levels = new Set();
	for (const sc of scenarios ?? []) {
		if (
			getScenarioMode(sc) === mode &&
			matchesEventKey(sc, eventKey, mode) &&
			typeof sc.slr_ft === "number"
		) {
			levels.add(sc.slr_ft);
		}
	}
	return [...levels].sort((a, b) => a - b);
}

export function hasDeltaForSelection(
	scenarios,
	eventKey,
	slrFt,
	mode = "compound",
) {
	if (mode === "rain" || typeof slrFt !== "number" || slrFt <= 0) {
		return false;
	}
	return (scenarios ?? []).some(
		(sc) =>
			getScenarioMode(sc) === mode &&
			matchesEventKey(sc, eventKey, mode) &&
			sc.slr_ft === slrFt &&
			sc.metric === "delta",
	);
}

export function hasSynergyForSelection(
	scenarios,
	eventKey,
	slrFt,
	mode = "compound",
) {
	if (mode !== "compound") {
		return false;
	}
	return (scenarios ?? []).some(
		(sc) =>
			getScenarioMode(sc) === "compound" &&
			sc.storm === eventKey &&
			sc.slr_ft === slrFt &&
			sc.metric === "synergy",
	);
}

export function resolveScenario(
	scenarios,
	{ mode = "compound", storm, coastalTier, slrFt = 0, metric = "depth" },
) {
	const list = scenarios ?? [];
	if (list.length === 0) {
		return null;
	}

	const modeList = list.filter((sc) => getScenarioMode(sc) === mode);
	const pool = modeList.length > 0 ? modeList : list;

	if (mode === "rain") {
		return (
			pool.find((sc) => sc.storm === storm && sc.metric === "depth") ??
			pool.find((sc) => sc.storm === storm) ??
			pool[0]
		);
	}

	const eventKey = mode === "coast" ? (coastalTier ?? storm) : storm;
	let effectiveMetric = "depth";
	if (metric === "delta" && hasDeltaForSelection(pool, eventKey, slrFt, mode)) {
		effectiveMetric = "delta";
	} else if (
		metric === "synergy" &&
		hasSynergyForSelection(pool, eventKey, slrFt, mode)
	) {
		effectiveMetric = "synergy";
	}

	return (
		pool.find(
			(sc) =>
				matchesEventKey(sc, eventKey, mode) &&
				sc.slr_ft === slrFt &&
				sc.metric === effectiveMetric,
		) ??
		pool.find(
			(sc) =>
				matchesEventKey(sc, eventKey, mode) &&
				sc.slr_ft === slrFt &&
				sc.metric === "depth",
		) ??
		pool.find((sc) => matchesEventKey(sc, eventKey, mode)) ??
		pool[0]
	);
}

export function findCompanionScenarios(scenarios, scenario) {
	const list = scenarios ?? [];
	if (!scenario || getScenarioMode(scenario) !== "compound") {
		return { compoundDepth: null, rain: null, coast: null, synergy: null };
	}

	const { storm, slr_ft: slrFt } = scenario;
	const historical = isHistoricalStorm(storm);
	const coastalTier =
		scenario.coastal_tier ?? (historical ? "observed" : "winter_tide");

	const compoundDepth =
		list.find(
			(sc) =>
				getScenarioMode(sc) === "compound" &&
				sc.storm === storm &&
				sc.slr_ft === slrFt &&
				sc.metric === "depth",
		) ?? null;

	const rain =
		list.find(
			(sc) =>
				getScenarioMode(sc) === "rain" &&
				sc.storm === storm &&
				sc.metric === "depth",
		) ?? null;

	const coast =
		list.find((sc) => {
			if (getScenarioMode(sc) !== "coast" || sc.metric !== "depth") {
				return false;
			}
			if (historical) {
				return sc.storm === storm;
			}
			return (
				!sc.storm && sc.coastal_tier === coastalTier && sc.slr_ft === slrFt
			);
		}) ?? null;

	const synergy =
		list.find(
			(sc) =>
				getScenarioMode(sc) === "compound" &&
				sc.storm === storm &&
				sc.slr_ft === slrFt &&
				sc.metric === "synergy",
		) ?? null;

	return { compoundDepth, rain, coast, synergy };
}

export function computePointAttribution({
	compoundM,
	rainM,
	coastM,
	minDepthM = MIN_FLOOD_DEPTH_M,
}) {
	const clean = (val) => (isDryOrNoData(val, minDepthM) ? 0 : val);
	const c = clean(compoundM);
	const r = clean(rainM);
	const k = clean(coastM);
	const rawSynergy = Math.max(0, c - Math.max(r, k));
	const synergyM = rawSynergy >= minDepthM ? rawSynergy : 0;
	return {
		isDry: c === 0 && r === 0 && k === 0,
		compoundM: c,
		rainM: r,
		coastM: k,
		synergyM,
	};
}

export function isEmptyScenario(scenario) {
	return (
		typeof scenario?.wet_area_km2 === "number" &&
		Number.isFinite(scenario.wet_area_km2) &&
		scenario.wet_area_km2 === 0
	);
}

export function formatEmptyScenarioNotice(scenario) {
	if (!isEmptyScenario(scenario)) {
		return "";
	}
	if (scenario?.metric === "synergy") {
		return "No compound synergy ≥ 2 in (0.05 m) for this scenario.";
	}
	if (scenario?.metric === "delta") {
		return "No added SLR depth ≥ 2 in (0.05 m) for this scenario.";
	}
	return "No flooded area ≥ 2 in (0.05 m) for this scenario.";
}

export function formatScenarioStats(scenario) {
	if (
		typeof scenario?.wet_area_km2 !== "number" ||
		!Number.isFinite(scenario.wet_area_km2)
	) {
		return "";
	}
	const areaText = `${scenario.wet_area_km2.toFixed(2)} km²`;
	if (
		typeof scenario?.max_depth_m === "number" &&
		Number.isFinite(scenario.max_depth_m) &&
		scenario.max_depth_m >= MIN_FLOOD_DEPTH_M
	) {
		return `Wet area: ${areaText} · Max: ${formatDepth(scenario.max_depth_m)}`;
	}
	return `Wet area: ${areaText}`;
}

export function formatOpcPathway(scenario) {
	return scenario?.opc_2024_pathway ?? "";
}
