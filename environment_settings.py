"""Decode captured CPU environment values from the local 25480438 mappings.

The table preserves the ordered entity_setting_mappings of each original
shading_environment_mapping resource. Keys identify CPU properties. Names
are the corresponding shader_variable_mappings or, for texture slots, the
separate texture_names table. Outputs retain each contributing entity.
"""

import hashlib
import json
import math
from pathlib import Path
import struct

from asset_grading import BINDINGS as ASSET_GRADE_BINDINGS
from lighting import resolve_sun
from terrain_materials import _resource


_CORE = "core/stingray_renderer/shading_environment_components/"
_TEMPLATE = 0x8e63db56
_NAME = 0x31545b46
# Derived with Filediver v0.7.74 from the local game's resource named by
# each template. Leave unmapped and unnamed hashes in the source capture.
_BINDINGS = {
    "time_of_day_utility": ("Time Of Day Settings", "rendering/components/time_of_day_utility", {
        "sun_light_direction": (0xc708aa58,),
        "time_of_day_overrides_enabled": (0xd55d9d03,),
        "time_of_day_blend_lightsource": (0x91a01a97,),
        "lightsource_angular_size": (0xa4aabbae,),
        "fake_space_light_color": (0x842466b6, 0xf5113f3d),
        "atmosphere_light_color": (0x6e06bf4d, 0x1f33e6c6),
        "atmosphere_light_direction": (0xc731ae19,),
        "fake_space_light_direction": (0x10daa732,),
        "skydome_rotation_row2": (0x8bc25ac0,),
        "space_sun_light_color": (0x55741608, 0x24414f83),
        "skydome_rotation_row0": (0xab896424,),
        "night_amount": (0x1f0129a7,),
        "high_altitude_atmosphere_light_color": (0x41420681, 0x30775f0a),
        "sun_light_color": (0xed74c69c, 0x9c419f17),
        "flare_light_direction": (0x38d1e6ad,),
        "sun_eclipsed_amount": (0xc5e42ab2,),
        "sunset_amount": (0x5a6159d3,),
        "sun_angular_size": (0xe2b25742,),
        "skydome_rotation_row1": (0x1bc05991,),
        "star_intensity": (0x09d95fa4,),
        "fog_ambient_during_transition_color_boost": (0xfffde76b, 0x8ec8bee0),
    }),
    "atmosphere": ("Atmosphere", _CORE + "atmosphere", {
        "atmosphere_enabled": (0x214b0356,),
        "atmosphere_minimum_light": (0xd17431a1,),
        "mie_beta": (0xaf664c1e,),
        "rayleigh_tint_hax": (0x74d0d89a,),
        "sky_phase_g": (0x8c9866b1,),
        "rayleigh_beta": (0x42951e83,),
        "atmosphere_saturation": (0x8c8790ec,),
        "mie_tint_hax": (0x2dde1926,),
        "mie_height": (0x44c65427,),
        "atmosphere_intensity": (0x6d8e4cc2,),
    }),
    "fog": ("Fog", _CORE + "fog", {
        "near_ground_fog_height": (0x68fbadb5,),
        "fog_backscatter_lerp": (0x7225db59,),
        "fog_enabled": (0x81836beb,),
        "fog_shadow_intensity": (0x012c7b43,),
        "near_ground_fog_color": (0x9cdae29d, 0xedefbb16),
        "fog_backscatter_phase": (0xe131ebcc,),
        "fog_dustiness": (0x7c1c4a86,),
        "fog_color": (0x706f4bce, 0x015a1245),
        "fog_parameters": (0x17dc6f01, 0x42411d3e, 0x88ba5089),
        "fog_sun_intensity": (0x83efe3f4,),
        "fog_light_pollution": (0x71ba337f, 0x008f6af4),
        "fog_forwardscatter_phase": (0x8226f15e,),
        "fog_noise_amount": (0xd5b261bf,),
        "near_ground_fog_curve": (0xef043213,),
        "near_ground_fog_density": (0x5ec872dd,),
        "near_ground_fog_noise_amount": (0xb7ddeedf,),
        "zone_fog_tint": (0x1c4a50b0, 0x6d7f093b),
    }),
    "global_lighting": ("Global Lighting", _CORE + "global_lighting", {
        "global_diffuse_map": (0xd5e568de,),
        "ambient_diffuse_near_far_probe_lerp": (0x9e506cff,),
        "fog_ambient_ground_bounce_tint": (0x4b00ac73, 0x3a35f5f8),
        "fog_light_ambient_intensity": (0xc3a319d4,),
        "skydome_map": (0x146809b9,),
        "fog_ambient_tint": (0x8df793ed, 0xfcc2ca66),
        "ambient_diffuse_ground_bounce_tint": (0xa968cb33, 0xd85d92b8),
        "skydome_intensity": (0x70113917,),
        "global_specular_map": (0xc3667fac,),
        "global_radiance_map": (0x456e9994,),
        "ambient_diffuse_tint": (0xf3fc1488, 0x82c94d03),
        "material_wetness": (0x80c77fd8,),
    }),
    "asset_color_grading": ("Asset Color Grading", _CORE + "asset_color_grading", ASSET_GRADE_BINDINGS),
    "exposure": ("Exposure", _CORE + "exposure", {
        "exposure": (0xa802f64c,),
    }),
    "parametric_color_grading": ("Parametric Color Grading", _CORE + "parametric_color_grading", {
        "pcg_mixer_red_to_red": (0x1020d254,),
        "pcg_midtones_balance": (0xa82e1e29,),
        "pcg_temperature": (0x77bb8030,),
        "pcg_mixer_red_to_blue": (0xf62798f6,),
        "pcg_shadows_start": (0x49e5042a,),
        "pcg_shadows_balance": (0x4d8e6001,),
        "pcg_exposure": (0xe228780a,),
        "pcg_mixer_green_to_red": (0x8984562f,),
        "pcg_highlights_end": (0x5addb1a7,),
        "pcg_saturation": (0x54cd1721,),
        "pcg_contrast": (0xade37d90,),
        "color_grading_enabled": (0x14047f68,),
        "pcg_mixer_green_to_green": (0x460a8c06,),
        "pcg_mixer_blue_to_green": (0xacddcc16,),
        "pcg_midtones": (0x87b55d82, 0xf6800409),
        "pcg_highlights": (0x85a6a055, 0xf493f9de),
        "pcg_tint": (0xf9311dba,),
        "color_grading_cloudy_new_math_enabled": (0xca89d8d5,),
        "pcg_hue_shift": (0xa50146b3,),
        "pcg_shadows": (0xc2b58653, 0xb380dfd8),
        "pcg_mixer_green_to_blue": (0xba79078c,),
        "pcg_mixer_blue_to_blue": (0x6bfe70c9,),
        "pcg_mixer_blue_to_red": (0x98b23191,),
        "pcg_mixer_red_to_green": (0x4364d5ad,),
        "pcg_shadows_end": (0x52865c19,),
        "pcg_highlights_start": (0xec84e150,),
        "pcg_highlights_balance": (0x2df2bb04,),
    }),
    "auto_exposure": ("Auto Exposure", _CORE + "auto_exposure", {
        "exposure_drift_interval_shrink_amount": (0xcc96d0f7,),
        "exposure_environment_luminance_max": (0xc8d3aa2a,),
        "exposure_max_speed": (0xc171bbf4,),
        "exposure_target": (0xefc82d51,),
        "exposure_min_log_luma": (0x24eada62,),
        "exposure_auto_enabled": (0x55615813,),
        "exposure_environment_luminance_min": (0x440896de,),
        "exposure_max_log_luma": (0x8afaf342,),
        "exposure_median_lerp": (0xe560b565,),
        "exposure_offset_up": (0x044d2536,),
        "exposure_target_drift_up": (0x411b0240,),
        "exposure_dampening_down": (0x695ddae2,),
        "exposure_center_size": (0xed81caaa,),
        "exposure_offset_down": (0xa91c733a,),
        "exposure_target_drift_down": (0xb39963ca,),
        "exposure_environment_luminance_target": (0x9f7c3c3e,),
        "exposure_dampening_up": (0xaca3b8ee,),
    }),
    "weather_settings": ("Weather Settings", "rendering/components/weather_settings", {
        "weather_effect_color": (0x651089bc, 0x1425d037),
        "weather_effect_dustiness": (0x71a12ba2,),
        "last_distant_weather_effect1": (0x5c7ebae7,),
        "distant_weather_effect0": (0xb5ed93e1,),
        "distant_weather_effects_color": (0xf4aae0ba, 0x859fb931),
        "global_rain_amount": (0x6d78b282,),
        "weather_effect_billboard_size": (0x431f3236,),
        "weather_effect_billboard_opacity": (0x21c329ab,),
        "rain_direction": (0x239b3127,),
        "weather_effect_amount": (0x6edaf608,),
        "distant_weather_effect1": (0x07eba8dd,),
        "last_distant_weather_effect0": (0x137cc00e,),
    }),
    "volumetric_clouds_lighting": ("Volumetric Clouds Lighting", _CORE + "volumetric_clouds_lighting", {
        "cloud_color": (0x820acc70, 0xf33f95fb),
        "cloud_beer": (0x0893226c,),
        "cloud_in_vs_outscatter": (0x2f222776,),
        "cloud_inscatter": (0x1222dd2e,),
        "cloud_outscatter": (0x632044b2,),
        "cloud_absorption_ambient": (0x51032a81,),
        "cloud_ambient_minimum": (0x31f576ca,),
    }),
    "volumetric_clouds_dynamic": ("Volumetric Clouds Dynamic", _CORE + "volumetric_clouds_dynamic", {
        "cloud_density_multiplier": (0xfda8c718,),
        "cloud_detail_noise_offset": (0x165b964c,),
        "weather_map_lerp": (0x09ae94d8,),
        "high_alt_cloud_sharpness": (0x6bf1f834,),
        "cloud_offset0": (0x7814d5e5,),
        "vista_cloud_height_variance0": (0xd3c51a41,),
        "vista_cloud_size1": (0x36598654,),
        "volumetric_cloud_weather_map0": (0xd0470baa,),
        "vista_cloud_color": (0xc9a9673e, 0xb89c3eb5),
        "vista_cloud_spawn_height2": (0x26d975d7,),
        "vista_cloud_spawn_height0": (0xb2d11067,),
        "vista_cloud_atlas": (0x4eb0ba14,),
        "vista_cloud_size2": (0x413b37a0,),
        "cloud_noise_offset": (0x0947708d,),
        "high_alt_shadow_intensity": (0xafde5dfc,),
        "cloud_coverage": (0xfc2fcd83,),
        "volumetric_high_altitude_clouds0": (0xbf400fb1,),
        "high_alt_cloud_shadow_total_distance": (0x15fc30ce,),
        "vista_cloud_spawn_height1": (0x215827e3,),
        "cloud_height_mult": (0x347cafbe,),
        "high_altitude_cloud_smudge_offset": (0x808b0a36,),
        "vista_cloud_rotation_speed": (0xc56871f2,),
        "cloud_offset1": (0x71e9ecd2,),
        "high_altitude_cloud_coverage_offset": (0x5d33b076,),
        "volumetric_high_altitude_clouds1": (0xd7768c5a,),
        "volumetric_high_altitude_weather_map1": (0x5a1d3bd4,),
        "volumetric_cloud_weather_map1": (0x3d739be5,),
        "cloud_start_height": (0xeda919db,),
        "volumetric_high_altitude_weather_map0": (0xf225333a,),
        "high_alt_cloud_coverage": (0x77715be0,),
        "cloud_speed": (0xe4a08cfc,),
        "high_altitude_cloud_offset": (0x3d61777d,),
        "vista_cloud_amount": (0x4dda147d,),
        "vista_cloud_size0": (0xc5f1aa28,),
        "vista_cloud_height_variance1": (0x51e6a9a3,),
        "vista_cloud_height_variance2": (0xfd45c0d4,),
        "vista_cloud_elevation_speed": (0x41d635c0,),
        "vista_cloud_subsurface_atlas": (0x3cef0afc,),
    }),
    "volumetric_clouds_shadows": ("Volumetric Clouds: Shadows", _CORE + "volumetric_clouds_shadows", {
        "cloud_shadows_enabled": (0x90ef407a,),
        "cloud_shadows_opacity": (0x4f196d1b,),
        "cloud_shadows_density": (0xd91329fd,),
        "cloud_shadows_density_offset": (0x7b073607,),
    }),
    "volumetric_clouds": ("Volumetric Clouds", _CORE + "volumetric_clouds", {
        "clouds_enabled": (0x87f2401c,),
    }),
    "wind_shader_settings": ("Wind Shader Settings", "rendering/components/wind_shader_settings", {
        "wind_generator_frequency": (0xe072d63b,),
        "wind_generator_min_intensity": (0xd014c05f,),
        "wind_generator_offset": (0x1c534bf7,),
        "wind_generator_direction": (0x4a5576df,),
        "wind_generator_inverted_ridges": (0xb27e9a95,),
        "wind_generator_octaves": (0x3670dde5,),
        "wind_generator_amplitude": (0xd8127684,),
        "wind_generator_lacunarity": (0xb2f3eafe,),
        "wind_generator_persistence": (0x75114779,),
        "wind_generator_ridged_octaves": (0xdcc50ebb,),
        "wind_generator_max_intensity": (0x3af2a7b9,),
    }),
    "water_surface": ("Water Surface", _CORE + "water_surface", {
        "water_murkyness": (0x45a8804a, 0x67a5f7c5),
        "water_time": (0xb90d270a,),
        "water_enabled": (0x5df9f437,),
        "vista_water_height": (0x3e55a6b4,),
        "water_opacity": (0xc5317ddd,),
        "ripple_displacement": (0x801b1cc6,),
        "caustics_intensity": (0x663e00dd,),
        "water_deep_tint": (0xe2a48972, 0x9391d0f9),
        "ripple_res": (0x0f452338,),
        "water_z_height": (0x7967c8fd,),
        "ripple_speed": (0xbffd095a,),
        "water_shallow_tint": (0x160f7bf3, 0x673a2278),
    }),
}


# The five SDK-visible templates of the packaged dynamic environment.
# Record only property IDs added to the named bindings, template and name.
# Validate the entire schema independently of session-local entity numbers.
_DYNAMIC = "content/art_shared/shading_environments/shading_env_code_dynamic"
_DYNAMIC_EXTRA = {
    "volumetric_clouds_lighting": {
        0x08cb0732, 0x6ca5d4c8, 0x7c51455a, 0x83acb8c6, 0x93315f5a,
        0xbe8738db, 0xbf1a7315, 0xc1523a25, 0xd306e80c, 0xe769a817},
    "fog": {0x32e2c52a, 0x3337bd9b, 0x5f12a6e5, 0xcc34966d, 0xdf8214c8},
    "volumetric_clouds": {0x5dc0f9d8, 0x76e5cbce, 0xbea0b248},
    "global_lighting": {
        0x08585a26, 0x61616b2d, 0x7e596296, 0xb0a4e2dd, 0xc661f25e,
        0xcb3608de, 0xceaf65b8, 0xdd10ad9c, 0xea303d66},
    "atmosphere": {
        0x008f6af4, 0x012c7b43, 0x015a1245, 0x17dc6f01, 0x42411d3e,
        0x706f4bce, 0x71ba337f, 0x7225db59, 0x7c1c4a86, 0x81836beb,
        0x8226f15e, 0x83efe3f4, 0x88ba5089, 0xdec1e95d, 0xe131ebcc},
}


def _fog_digest(props):
    """Same canonical representation as the 30 fields of the standalone Fog asset."""
    blob = bytearray()
    for key, value in sorted(props.items()):
        blob += struct.pack("<I", key)
        if isinstance(value, str):
            blob += value.rstrip("\0").encode() + b"\0"
        elif isinstance(value, list):
            blob += struct.pack(f"<{len(value)}f", *value)
        else:
            blob += struct.pack("<f", value)
    return hashlib.sha256(blob).hexdigest()


def _dynamic_schema(keys, entity):
    verified = 0
    for short, extra in _DYNAMIC_EXTRA.items():
        expected = {key for ids in _BINDINGS[short][2].values() for key in ids}
        expected |= extra | {_TEMPLATE, _NAME}
        if keys.get((entity, short)) != expected:
            return 0
        verified += len(expected)
    return verified


def _fog_reference(result, keys):
    """Identify a dynamic contributor without inferring blend weights."""
    groups = result["components"]
    weather = groups.get("weather_settings", [])
    if len(weather) != 1:
        return
    tint = weather[0]["values"].get("weather_effect_color")
    if not _vector(tint, 4):
        return
    fogs = groups.get("fog", [])
    static = [f for f in fogs if "matching_static_asset" in f]
    matches = []
    for row in fogs:
        entity, values = row["entity"], row["values"]
        if ("height_fog_ue" not in row or values.get("fog_enabled") is not True
                or "matching_static_asset" in row):
            continue
        colors = (values.get("fog_color"), values.get("near_ground_fog_color"))
        if not all(_vector(color, 4) and min(color[:3]) >= 0 for color in colors):
            continue
        weather_match = all(color == tint for color in colors)
        # The near-ground, global fog and particle tints can all differ.
        # In that case require the other contributor to be the known
        # standalone Fog asset (all 30 values, not just its property IDs).
        if not weather_match and not (len(fogs) == 2 and len(static) == 1
                                      and static[0]["entity"] != entity and not result["rejected"]):
            continue
        verified = _dynamic_schema(keys, entity)
        if verified:
            matches.append((entity, verified, weather_match))
    if len(matches) == 1:
        entity, verified, weather_match = matches[0]
        result.update(fog_reference_entity=entity,
                      fog_evidence=dict(template_asset=_DYNAMIC, asset_id=_resource(_DYNAMIC),
                                        matched_templates=sorted(_DYNAMIC_EXTRA), matched_property_ids=verified,
                                        weather_color_match=weather_match,
                                        weather_color_entity=weather[0]["entity"], final_weight_known=False))
        if not weather_match:
            result["fog_evidence"].update(excluded_static_entity=static[0]["entity"],
                                          excluded_static_asset=static[0]["matching_static_asset"])


def _number(x):
    return type(x) in (int, float) and math.isfinite(x)


def _vector(value, n):
    return isinstance(value, list) and len(value) == n and all(map(_number, value))


def _valid_grade(values):
    """Constrain CPU slider values before passing them to camera controls."""
    if values.get("color_grading_enabled") is not True:
        return False
    for name, fields in _BINDINGS["parametric_color_grading"][2].items():
        v = values.get(name)
        if name.endswith("_enabled"):
            if type(v) is not bool:
                return False
        elif len(fields) == 2:
            if not _vector(v, 4) or min(v) < 0 or max(v) > 16:
                return False
        elif not _number(v):
            return False
        elif name in ("pcg_exposure", "pcg_contrast", "pcg_saturation"):
            if not 0 <= v <= 8 or (name == "pcg_exposure" and not v):
                return False
        elif name.endswith("_balance") and abs(v) > 1:
            return False
        elif name.startswith("pcg_mixer_") and abs(v) > 4:
            return False
        elif abs(v) > 180:
            return False
    return all(0 <= values[p+"_start"] < values[p+"_end"] <= 1 for p in ("pcg_shadows", "pcg_highlights"))


def _grading(result, keys):
    """Identify planetary grades without blending in the two utility grades.

    In build 25480438 all 35 properties of the three entities immediately
    after shading_env_code_dynamic match the packaged *_day, *_sunset and
    *_night entities in that order. The phase weights are an estimate based
    on the observed time-of-day values, not a measured post-process LUT.
    """
    groups = result["components"]
    tod = groups.get("time_of_day_utility", [])
    anchors = [r["entity"] for r in groups.get("atmosphere", []) if _dynamic_schema(keys, r["entity"])]
    if len(anchors) != 1 or len(tod) != 1:
        return
    sunset, night = (tod[0]["values"].get(k+"_amount") for k in ("sunset", "night"))
    if not all(_number(x) and 0 <= x <= 1 for x in (sunset, night)):
        return
    kind = "parametric_color_grading"
    expected = {k for fields in _BINDINGS[kind][2].values() for k in fields}
    expected |= {_TEMPLATE, _NAME, 0x81ed7006, 0xc4edabd7, 0xc6fe5600}
    entities = [anchors[0] + i for i in (1, 2, 3)]
    if any(keys.get((entity, kind)) != expected for entity in entities):
        return
    rows = {r["entity"]: r["values"] for r in groups[kind]}
    _blend_grades(result, entities, [rows[entity] for entity in entities], sunset, night)


def _blend_grades(result, entities, grades, sunset, night):
    """Apply identical phase weights to decoded F9 or planet asset grades."""
    kind = "parametric_color_grading"
    if not all(_valid_grade(row) for row in grades):
        return
    weights = [(1-sunset)*(1-night), sunset*(1-night), night]

    def blend(xs):
        return sum(x*w for x, w in zip(xs, weights))

    values = {}
    for name in _BINDINGS[kind][2]:
        samples = [grade[name] for grade in grades]
        if type(samples[0]) is bool:
            if len(set(samples)) != 1:
                return
            values[name] = samples[0]
        elif isinstance(samples[0], list):
            values[name] = [blend(channel) for channel in zip(*samples)]
        else:
            values[name] = blend(samples)
    result["grading"] = dict(approximate=True, entities=entities, phases=["day", "sunset", "night"],
                             weights=weights, values=values)


def _property(prop):
    kind, value = prop["type"], prop["value"]
    if ((kind == 1 and type(value) is bool) or (kind == 2 and _number(value)) or
            (kind in (3, 5) and isinstance(value, str)) or
            (kind == 4 and any(_vector(value, n) for n in (2, 3, 4)))):
        return value
    raise ValueError("Invalid environment property")


def _fog_units(row):
    # atmosphere_present 0xfc3d39a0736fe206, c_atmosphere_common cb4[2].
    # Integrating a ray with vertical cosine u from altitude z uses
    # density * exp(-(z+offset)/H) * (1-exp(-length*u/H)) / u.
    params = row["values"].get("fog_parameters")
    if not _vector(params, 3):
        return
    height, offset, density = params
    if height < .0001 or density < 0:
        return
    extinction = density / height * math.exp(max(-40., min(40., -offset / height)))
    if not math.isfinite(extinction * 100):
        return
    row["fog_profile"] = dict(scale_height_m=height, height_offset_m=offset,
                              density=density, extinction_at_z0_per_m=extinction)
    # UE 5.6 SceneCore.cpp divides both editor properties by 1000.
    # HeightFogCommon.ush uses exp2 for both the integrated height profile
    # and transmittance, hence two factors of ln(2) in the density.
    row["height_fog_ue"] = dict(density=10 * extinction / math.log(2)**2,
                                height_falloff=10 / (height * math.log(2)), actor_z_cm=0)


def _scattering_units(row):
    # atmospheric_scattering_calculate 0xf8dae03a38458015 scales cb4[6]
    # by 1e-6 per metre, divides height by cb4[7].w for Mie and uses
    # 0.000125 / m for Rayleigh. Its local origin is 6360500 m from centre.
    data = row["values"]
    rayleigh, mie = data.get("rayleigh_beta"), data.get("mie_beta")
    height, phase = data.get("mie_height"), data.get("sky_phase_g")
    if not (_vector(rayleigh, 3) and min(rayleigh) >= 0 and _number(mie) and mie >= 0
            and _number(height) and height > 0 and _number(phase) and -1 <= phase <= 1):
        return
    row["scattering"] = dict(rayleigh_per_km=[v / 1000 for v in rayleigh], mie_per_km=mie / 1000,
                             rayleigh_height_km=8, mie_height_km=height / 1000, mie_g=phase,
                             bottom_radius_km=6360, atmosphere_height_km=20, origin_altitude_m=500)


def _decode(component, binding):
    display, template, variables = binding
    entity = component["entity"]
    if (type(entity) is not int or not 0 <= entity <= 0xffffffff or
            component["component_hash"] != _resource(display)[:10] or component["template"] != template):
        raise ValueError("Unexpected environment component")
    props = {}
    for prop in component["properties"]:
        key = int(prop["key"], 16)
        if key in props:
            raise ValueError("Duplicate environment property")
        props[key] = _property(prop)
    if props.get(_TEMPLATE) != template or props.get(_NAME, display) != display:
        raise ValueError("Mismatched environment template")
    values = {}
    for name, keys in variables.items():
        if not all(k in props for k in keys):
            continue
        first = props[keys[0]]
        if len(keys) == 1:
            values[name] = first
        elif len(keys) == 2 and _vector(first, 3) and _number(props[keys[1]]):
            # The separate W channel is not a multiplier unless the shader
            # establishes that interpretation. Keep it next to the raw RGB.
            values[name] = [*first, props[keys[1]]]
        elif all(_number(props[k]) for k in keys):
            values[name] = [props[k] for k in keys]
    row = dict(entity=entity, values=values)
    if template == _CORE + "fog":
        _fog_units(row)
        if _fog_digest(props) == "40a2056764a1cf36326ad0eae4454614d463975fa1ea09243451d4b2e9437534":
            row["matching_static_asset"] = "0xb946cd61e63938fd"
    if template == _CORE + "atmosphere":
        _scattering_units(row)
    return row, set(props)


def _direction_error(ue, game):
    if not (_vector(game, 3) and _vector(ue, 3)):
        return None
    x, y, z = game
    a, b = math.hypot(x, y, z), math.hypot(*ue)
    if not (abs(a - 1) < .001 and abs(b - 1) < .001):
        return None
    cosine = (x*ue[0] - y*ue[1] + z*ue[2]) / (a*b)
    return math.degrees(math.acos(max(-1., min(1., cosine))))


def _disc_angle(source, sun_unit, reference_axis, angular_size, evidence, scene=None):
    """Verify milliradians of angular radius against the captured unit sphere."""
    if not _number(angular_size) or not 0 < angular_size < math.pi * 500:
        return None
    try:
        if scene is None:
            scene = json.loads((source / "scene.json").read_bytes())
        if str(scene["build"]) != "25480438":
            return None
        discs = [u for u in scene["units"] if u.get("level") == 0 and u["id"] == sun_unit
                 and u.get("hash") == "0xe6beed40eb8deb78"]
        if len(discs) != 1 or not _vector(discs[0]["pose"], 16):
            return None
        pose = discs[0]["pose"]
        # This sun resource is a one-metre-radius sphere before instance scale.
        radii = [math.hypot(*pose[i:i+3]) for i in (0, 4, 8)]
        distance = math.hypot(*pose[12:15])
        radius = sum(radii) / 3
        if not (0 < radius < distance and max(radii) - min(radii) < radius*.001):
            return None
        axis = [-x/distance for x in pose[12:15]]
        separation = _direction_error(reference_axis, axis)
        if separation is None or separation > 2:
            return None
        measured = math.asin(radius/distance) * 1000
        evidence.update(disc_radius_m=radius, disc_distance_m=distance,
                        disc_angular_radius_mrad=measured, disc_direction_error_degrees=separation)
        if math.isclose(angular_size, measured, rel_tol=.001, abs_tol=.0001):
            return math.degrees(2*angular_size/1000)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
        pass
    return None


def _sun(source, sun, result, scene=None):
    rows = result["components"].get("time_of_day_utility", [])
    origin = sun.get("direction_source")
    from_axes = origin in ("light_source_and_time_of_day", "light_source_and_atmosphere")
    if len(rows) != 1 or not (from_axes or origin == "light_source_and_sun_disc"):
        return
    values = rows[0]["values"]
    evidence = result["sun_evidence"] = dict(entity=rows[0]["entity"], direction_verified=False)
    for key in ("sun_light_direction", "atmosphere_light_direction", "flare_light_direction"):
        if key in values:
            error = _direction_error(sun.get("sun_direction"), values[key])
            evidence[key + "_error_degrees"] = error
            if error is None or (not from_axes and error > 2):
                return
    disc_reference = sun.get("sun_direction")
    if from_axes:
        # The actual light controls shadows, the flare controls the sky disc.
        flare = values.get("flare_light_direction")
        light_error = evidence.get("atmosphere_light_direction_error_degrees")
        if light_error is None or light_error > .001 or flare is None:
            return
        if "sun_unit" in sun:
            disc_error = _direction_error(sun.get("disc_direction"), flare)
            evidence["disc_flare_error_degrees"] = disc_error
            if disc_error is None or disc_error > .001:
                return
        disc_reference = [flare[0], -flare[1], flare[2]]
    if "sun_light_direction" not in values:
        return
    evidence["direction_verified"] = True
    if "sun_unit" in sun:
        diameter = _disc_angle(source, sun["sun_unit"], disc_reference, values.get("sun_angular_size"), evidence, scene)
        if diameter is not None:
            result["sun_angular_diameter_degrees"] = diameter
    solar = sun.get("solar", True)
    atmosphere = values.get("atmosphere_light_color")
    color = values.get("sun_light_color") if solar else atmosphere
    if not _vector(color, 4) or min(color[:3]) < 0 or max(color[:3]) <= 0:
        return
    evidence.update(solar=solar, rgb_key="0xed74c69c" if solar else "0x6e06bf4d", rgb_w=color[3])
    if solar:
        evidence["matches_atmosphere_rgb"] = _vector(atmosphere, 4) and atmosphere[:3] == color[:3]
        if from_axes and not evidence["matches_atmosphere_rgb"]:
            return
        result["sun_color_linear"] = color[:3]
    if not from_axes:
        return
    main = result["main_light"] = dict(direction=sun["sun_direction"], color_linear=color[:3], solar=solar)
    if solar and "sun_unit" in sun:
        if "sun_angular_diameter_degrees" in result:
            main["angular_diameter_degrees"] = result["sun_angular_diameter_degrees"]
            evidence["main_angle_source"] = "verified_solar_disc"
    else:
        # The selected light's size incorporates phase for a reflecting
        # body. No geometric disc check is possible for this effective size.
        radius = values.get("lightsource_angular_size")
        if _number(radius) and 0 < radius < math.pi * 500:
            main["angular_diameter_degrees"] = math.degrees(2*radius/1000)
            evidence["main_angle_source"] = "lightsource_angular_size"


def resolve_environment(source, sun):
    """Decode the CPU snapshot, returning no defaults for missing captures."""
    source = Path(source)
    try:
        snapshot = json.loads((source / "environment.json").read_bytes())
        if (snapshot["version"] != 1 or snapshot["status"] != "ok" or
                snapshot["source"] != "main_world_shading_environment" or
                not isinstance(snapshot["components"], list) or
                not 0 < len(snapshot["components"]) == snapshot["component_count"] <= 512):
            return {}
    except (OSError, KeyError, ValueError, TypeError):
        return {}
    result = dict(source=snapshot["source"], blend_weights_verified=False, final_render_verified=False,
                  absolute_photometry_verified=False, components={}, mappings={}, rejected=0,
                  units=dict(sun_color_linear="linear RGB in renderer units, lux conversion unknown",
                             main_light="UE ray, linear RGB in renderer units, optional angular diameter in degrees",
                             sun_angular_diameter_degrees="degrees, checked against sun geometry",
                             light_directions="game XYZ unit vectors, negate Y for UE",
                             fog_parameters="scale height in m, height offset in m, dimensionless density",
                             atmosphere="beta in 1e-6 per m, mie_height in m, sky_phase_g dimensionless"),
                  shader_evidence=dict(fog=_resource("atmosphere_present"),
                                       atmosphere=_resource("atmospheric_scattering_calculate")),
                  fog_blend="unknown", atmosphere_blend="unknown")
    keys = {}
    for component in snapshot["components"]:
        try:
            short = component["template"].rsplit("/", 1)[-1]
            if short not in _BINDINGS:
                continue
            binding = _BINDINGS[short]
            row, props = _decode(component, binding)
            token = (row["entity"], short)
            keys[token] = props if token not in keys else None
            result["components"].setdefault(short, []).append(row)
            if short not in result["mappings"]:
                display, template, slots = binding
                result["mappings"][short] = dict(
                    template=template, mapping_resource=_resource(template),
                    component_hash=_resource(display)[:10],
                    property_keys={name: [f"0x{k:08x}" for k in keys] for name, keys in slots.items()})
        except (ValueError, AttributeError, KeyError, TypeError, OverflowError):
            result["rejected"] += 1
    _fog_reference(result, keys)
    _grading(result, keys)
    if isinstance(sun, dict):
        _sun(source, sun, result)
    return result


def _generated_controls(result, sky, values):
    """Compose authored controls and timed weather without inventing SDK entity IDs."""
    groups = result["components"]
    weather = sky.get("weather", {})
    optics = weather.get("lighting", {})
    if "global_lighting" in optics:
        groups["global_lighting"] = [dict(entity="computed_weather", values=optics["global_lighting"])]
    assets = sky.get("environment_assets")
    # Earlier sky files have only optical depth, light and fog. They can
    # still go through the shared mapping with their original inputs.
    if not assets:
        result["missing_environment_assets"] = True
        return
    grades = assets["parametric_color_grading"]
    if len(grades) != 3:
        raise ValueError("Expected day, sunset and night grading entities")
    groups["parametric_color_grading"] = grades
    groups["auto_exposure"] = [assets["auto_exposure"]]
    sunset, night = (values.get(k+"_amount") for k in ("sunset", "night"))
    if not all(_number(x) and 0 <= x <= 1 for x in (sunset, night)):
        raise ValueError("Invalid independent phase weights")
    _blend_grades(result, [r["entity"] for r in grades], [r["values"] for r in grades], sunset, night)
    if not optics:
        return
    groups["volumetric_clouds"] = [dict(entity="computed_weather",
                                       values=dict(clouds_enabled=assets["clouds_enabled"]))]
    groups["volumetric_clouds_lighting"] = [dict(entity="computed_weather",
                                                values=optics["volumetric_clouds_lighting"])]
    dynamic = dict(optics["volumetric_clouds_dynamic"], **assets["cloud_offsets"])
    shadows = dict(optics["volumetric_clouds_shadows"], cloud_shadows_enabled=assets["cloud_shadows_enabled"])
    groups["volumetric_clouds_dynamic"] = [dict(entity="computed_clouds", values=dynamic)]
    groups["volumetric_clouds_shadows"] = [dict(entity="computed_clouds", values=shadows)]
    result["cloud_offset_source"] = weather["cloud_offset_source"]
    result["cloud_map_phase"] = weather["cloud_map_phase"]


def resolve_generated_environment(source):
    """Read computed planet parameters without treating them as a CPU capture."""
    path = Path(source) / "sky.json"
    if not path.is_file():
        return {}
    sky = json.loads(path.read_bytes())
    if (not isinstance(sky, dict) or sky.get("version") != 1 or sky.get("source") != "planet_settings"
            or type(sky.get("time_of_day_resolved")) is not bool or not isinstance(sky.get("atmosphere"), dict)):
        raise ValueError("Invalid independent sky metadata")
    row = dict(entity="computed_weather", values={k: v for k, v in sky["atmosphere"].items() if k != "phases"})
    _scattering_units(row)
    if "scattering" not in row:
        raise ValueError("Invalid independent atmosphere coefficients")
    components = dict(atmosphere=[row])
    result = dict(source="planet_settings", absolute_photometry_verified=False,
                  final_render_verified=False, components=components)
    if not sky["time_of_day_resolved"]:
        return result
    values = {k: sky[k] for k in _BINDINGS["time_of_day_utility"][2] if k in sky}
    for key in ("sun_light_direction", "atmosphere_light_direction", "flare_light_direction"):
        axis = values.get(key)
        if not _vector(axis, 3) or abs(math.hypot(*axis)-1) > 1e-5:
            raise ValueError(f"Invalid independent light direction {key}")
    color, selected = values.get("sun_light_color"), values.get("atmosphere_light_color")
    radius = values.get("sun_angular_size")
    if (not _vector(color, 4) or min(color[:3]) < 0
            or not _vector(selected, 4) or min(selected[:3]) < 0 or max(selected[:3]) <= 0
            or not _number(radius) or not 0 < radius < math.pi*500):
        raise ValueError("Invalid independent light color or angular radius")
    components["time_of_day_utility"] = [dict(entity="computed_orbits", values=values)]
    if "light_source_slot" in sky:
        slot = sky["light_source_slot"]
        if slot is not None and (type(slot) is not int or not 1 <= slot <= 9):
            raise ValueError("Invalid independent light slot")
        result["light_source_slot"] = slot
    weather = sky.get("weather", {})
    if weather.get("time_resolved") is True:
        # A scenario supplies one computed contributor. Use a descriptive
        # key so no world entity handle is implied.
        fog = dict(entity="computed_weather", values=weather["fog"])
        _fog_units(fog)
        tint = fog["values"].get("fog_color")
        if (fog["values"].get("fog_enabled") is not True or "height_fog_ue" not in fog
                or (tint is not None and (not _vector(tint, 4) or min(tint[:3]) < 0))):
            raise ValueError("Invalid independent weather fog")
        components["fog"] = [fog]
        components["weather_settings"] = [dict(entity="computed_weather", values=weather["weather_settings"])]
        result["fog_reference_entity"] = fog["entity"]
        # Weather is evaluated before its celestial multiplier changes the
        # sky's day/night blend. Keep that original phase for the fog plane.
        phase_keys = ("scenario_id", "phase_seconds", "step_index", "next_step_index",
                      "transition_amount", "night_amount")
        if all(k in weather for k in phase_keys):
            result["weather_phase"] = {k: weather[k] for k in phase_keys}
    _generated_controls(result, sky, values)
    return result


def resolve_lighting(source, scene):
    """Verify computed or captured axes against their own light and celestial units."""
    if scene.get("source") == "independent_generation":
        environment = resolve_generated_environment(source)
        rows = environment.get("components", {}).get("time_of_day_utility", [])
        if not rows:
            return dict(direction_source="preview", photometry_captured=False), environment
        sun = resolve_sun(scene, rows[0]["values"])
        if (sun["direction_source"] not in ("light_source_and_time_of_day", "light_source_and_atmosphere")
                or ("light_source_slot" in environment and
                    (environment["light_source_slot"] == 9) != sun.get("solar", True))):
            raise ValueError("Independent light and solar disc disagree with the computed sky")
        _sun(Path(source), sun, environment, scene)
        if "main_light" not in environment:
            raise ValueError("Independent light does not match the computed sky")
        sun["direction_source"] = "computed_planetary_orbits"
        return sun, environment
    environment = resolve_environment(source, None)
    rows = environment.get("components", {}).get("time_of_day_utility", [])
    values = rows[0]["values"] if len(rows) == 1 else None
    sun = resolve_sun(scene, values)
    if environment:
        _sun(Path(source), sun, environment)
    return sun, environment
