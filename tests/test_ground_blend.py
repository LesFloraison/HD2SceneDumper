import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
import ground_blend as gb


class GroundBlendTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "displacement.png"
        self.file.write_bytes(b"encoded texture")
        self.cfg = {"game": self.root, "filediver": self.root / "filediver.exe"}
        self.layers = [dict(slot=k, tiling=.1875, tiling_verified=True, flip_v=True,
                            nar_roughness=True, albedo="a.png", nar="n.png") for k in (1, 12)]
        self.report = dict(build="25480438", terrain_materials={
            str(k): dict(verified=True, shading=dict(uv_mapping_technique=int(k==12),
                                                     displacement="0x0000000000000001",
                                                     bomb_sharpen=10 if k == 12 else 0))
            for k in (1,12)
        })

    def prepare(self, images):
        with patch.object(gb,"__file__",str(self.root/"gb.py")), \
                patch.object(gb,"_cache_version",return_value="test"), \
                patch.object(gb,"_textures",return_value=images) as textures:
            gb.prepare_blend(self.layers,self.cfg,self.root,self.report)
            return textures

    def test_all_layers_enabled_with_deduplicated_textures(self):
        self.prepare({"0x0000000000000001":str(self.file)}).assert_called_once()
        self.assertEqual([row["blend_mode"] for row in self.layers],[0,1])
        self.assertEqual(self.layers[1]["bomb_sharpen"],10)
        digest = hashlib.sha256(self.file.read_bytes()).hexdigest()[:32]
        for row in self.layers:
            self.assertEqual(Path(row["displacement"]), self.root / (digest+".png"))
            self.assertEqual(Path(row["displacement"]).read_bytes(), self.file.read_bytes())
        self.assertEqual(self.report["terrain_blend"]["rotated_layers"], [12])
        self.assertFalse(self.report["terrain_blend"]["live_gpu_array_verified"])

    def test_incomplete_set_preserves_all_original_layers(self):
        copy = [dict(row) for row in self.layers]
        self.prepare({}).assert_called_once()
        self.assertFalse(self.report["terrain_blend"]["enabled"])
        self.assertEqual(copy, self.layers)
        self.report["terrain_materials"]["12"]["shading"]["uv_mapping_technique"] = 2
        self.prepare({}).assert_not_called()
        self.assertFalse(self.report["terrain_blend"]["enabled"])
        self.assertEqual(copy, self.layers)

    def test_baked_ice_keeps_linear_sampling_without_disabling_height_and_snow(self):
        for slot, material in ((10, "0xd6ad8e24071f1bb7"), (11, "0x8e2d63f90c83716b")):
            self.layers.append(dict(slot=slot, tiling=.25, albedo="ice.png", nar="nar.png"))
            self.report["terrain_materials"][str(slot)] = dict(
                material=material, projector="arctic_planet_specific_projector", projector_slot=slot,
                indexing="projector_slot", minimap=True, verified=False, evidence="loaded",
                shading=dict(uv_mapping_technique=0, displacement="0xf4ef9bef746c4944"))
        self.layers.append(dict(self.layers[0], slot=9, tiling=.140625))
        self.report["terrain_materials"]["9"] = dict(
            verified=True, material="0xad5816e7fe1deae3",
            shading=dict(uv_mapping_technique=0, displacement="0x5b2322082cc68f96"),
            snow=dict(rotated=True, shader={"snow_roughness": .8}, glints=str(self.file)))
        original = [dict(x) for x in self.layers]
        fetch = self.prepare({"0x0000000000000001": str(self.file)})
        info = self.report["terrain_blend"]
        self.assertTrue(info["enabled"])
        self.assertEqual(info["linear_minimap_layers"], [10, 11])
        self.assertEqual(info["snow_layers"], [9])
        self.assertNotIn("0xf4ef9bef746c4944", fetch.call_args.args[0])
        self.assertEqual([l["blend_mode"] for l in self.layers], [0, 1, 4, 4, 2])
        for item in self.layers[2:4]:
            self.assertNotIn("displacement", item)
            self.assertNotIn("snow", item)
        self.layers = original
        self.report["terrain_materials"]["11"]["material"] = "unknown"
        self.prepare({}).assert_not_called()
        self.assertFalse(self.report["terrain_blend"]["enabled"])

    def test_missing_disturbed_height_does_not_drop_other_displacements(self):
        self.layers.append(dict(self.layers[0], slot=9, tiling=.140625))
        snow = dict(rotated=True, shader={"snow_roughness": .8}, glints=str(self.file))
        shader = dict(uv_mapping_technique=0, displacement="0x5b2322082cc68f96")
        mat = self.report["terrain_materials"]["9"] = dict(
            verified=True, shading=shader, material="0xad5816e7fe1deae3", snow=snow)
        self.prepare({"0x0000000000000001": str(self.file)})
        info = self.report["terrain_blend"]
        self.assertTrue(info["enabled"])
        self.assertEqual(info["neutral_height_layers"], [9])
        self.assertEqual(self.layers[2]["blend_mode"], 2)
        with Image.open(self.layers[2]["displacement"]) as im:
            self.assertEqual(im.getextrema()[0], (128, 128))
        self.assertEqual(Path(self.layers[0]["displacement"]).read_bytes(), self.file.read_bytes())
        mat["material"] = "other"
        self.prepare({"0x0000000000000001": str(self.file)})
        self.assertFalse(self.report["terrain_blend"]["enabled"])

    def test_arrays_preserve_semantics_resolution_and_order(self):
        a, b, c = [str(self.root / (s + ".png")) for s in "abc"]
        for file, size in [(a, 8), (b, 8), (c, 16)]:
            Image.new("RGBA", (size, size)).save(file)
        terrain = dict(layers=[dict(weight="1", albedo=a, nar=b, displacement=c),
                               dict(weight="1", albedo=b, nar=c, displacement=c),
                               dict(weight="2", albedo=b)])
        report = {}
        gb.plan_arrays(terrain, report)
        self.assertEqual([x["files"] for x in terrain["arrays"]], [[a, b], [b], [c], [c]])
        self.assertEqual([x["width"] for x in terrain["arrays"]], [8, 8, 16, 16])
        self.assertEqual(report["terrain_arrays"]["resources"], 6)
        self.assertEqual(report["terrain_arrays"]["slices"], 5)

    def test_shader_compiles_in_both_windows_profiles(self):
        """Use the actual template without starting Unreal or requiring a GPU."""
        kits = Path(os.environ.get("ProgramFiles(x86)", "")) / "Windows Kits" / "10" / "bin"
        sdk = next((p / "x64" for p in sorted(kits.glob("10.*"), reverse=True)
                    if all((p / "x64" / exe).is_file() for exe in ("fxc.exe", "dxc.exe"))), None)
        if not sdk:
            self.skipTest("No Windows SDK with both shader compilers")
        source = Path(gb.__file__).resolve().parent / "UE/Source/SceneDumper/GroundBlend.inl"
        content = source.read_text(encoding="utf-8")
        template = "".join(chunk.split(')SHADER"')[0] for chunk in content.split('TEXT(R"SHADER(')[1:])
        template = template.replace("View.MaterialTextureBilinearWrapedSampler", "SharedWrap")
        template = template.replace("HD2_GRID_DIMS", "float2(4095,4095)")

        def line(name):
            return re.search(name + r' \+= FString::Printf\(TEXT\("([^"]+)"\)', content)[1].replace("\\n", "\n")

        arctic = [1,3,4,5,6,7,9,12,13,16,18,19,20]
        layouts = [[1], [1,2,3,4,5,6,7,9,10,11,12,13,14,15,22,23,24], arctic, list(range(1,32))]
        for slots, graded in [(s, False) for s in layouts] + [(s, True) for s in layouts]:
            inputs = """Texture2DArray GroundArray0, GroundArray1, GroundArray2, GroundArray3;
float WXZone, WXCover, WXDebug;
Texture2D TerrainWX0, TerrainWX1, TerrainWX2, TerrainWX3;
SamplerState TerrainWX0Sampler;
#define Texture2DSampleLevel(T,S,Q,M) T.SampleLevel(S,Q,M)
"""
            modes = {}
            if slots == arctic:
                modes = {9: 2, 12: 2, 13: 3, 16: 2}
                inputs += """
#define HD2_SNOW 1
#define Texture2DSample(T,S,uv) T.Sample(S,uv)
Texture2D GroundGlints;
SamplerState GroundGlintsSampler;
float3 GroundGlintParams, GroundSurface, GroundFuzz, GroundSnowBase;
struct ViewData { float3 ViewForward; };
struct PixelData { float3x3 TangentToWorld; float3 CameraVector; };
ViewData ResolvedView;
PixelData Parameters;
"""
            inputs += "".join(f"float GroundW{i};\n" for i in slots)
            candidates = "".join(line("Candidates") % (i,i) for i in slots)
            cases = "".join(line("Cases") % (i,0,j,1,j,2 if j else 3,max(0,j-1),
                                             modes.get(i,int(i!=31)),10 if i==12 else 0) for j,i in enumerate(slots))
            body = template.replace("HD2_CANDIDATES", candidates).replace("HD2_CASES", cases)
            grades = ""
            if graded:
                term = re.search(r'Terms\[g\] = FString::Printf\(TEXT\("([^"]+)"\)', content)[1]
                grades = "switch(id){\n"
                for i in slots:
                    if i in modes:
                        continue
                    transform = term % ("ca.rgb", f"{i/32},.1,-.1,0,1,0,0,.5,.7,.02,.03,.04")
                    grades += line("GradeCases") % (i, transform, "ca.rgb", transform)
                grades += "default:break;}"
            body = body.replace("HD2_GRADES", grades)
            def surface_line(start):
                # Use the C++ format strings, including adjacent literals.
                pattern = r'FString::Printf\(TEXT\(\s*((?:"[^"]+"\s*)+)\)'
                for row in re.findall(pattern, content):
                    text = "".join(re.findall(r'"([^"]+)"', row))
                    if text.startswith(start):
                        return text.replace("\\n", "\n").replace("View.MaterialTextureBilinearWrapedSampler", "SharedWrap")
                raise AssertionError(start)

            dynamic = "float wetness=0;"
            if slots == arctic:
                inputs += "#define HD2_ICE_PREVIEW 1\nfloat GroundW10, GroundW11;\n"
                samples = "".join(surface_line("{ float w=GroundW") % (i, 0, i, 1, i) for i in (10, 11))
                body = body.replace("HD2_ICE_SAMPLES", samples)
            cover = ""
            if 19 in slots:
                dynamic += surface_line("weatherZone =") % ("TerrainWX0", "TerrainWX0")
                dynamic += surface_line("{float2 q=") % (1, 2, 128, "trample", "TerrainWX0", "TerrainWX0")
                dynamic += surface_line("float2 d=float2(") % ((128,) + ("TerrainWX0",)*8) + "}}"
                params = surface_line("hasCover=") % (1, 0, .5, .2, .7, .6, .8, .2, .2, .3, "TerrainWX1", .04)
                cover = "switch(id){case 19u: {" + params
                cover += surface_line("float factor=") % (.25, "TerrainWX2", "TerrainWX3")
                cover += "depthRange=float2(.2,.7);break;}"
                if slots == arctic:
                    cover += "case 20u: {" + params
                    cover += surface_line("snowCover=true;") % ("TerrainWX3", "TerrainWX3")
                    cover += "break;}"
                cover += "default:break;}"
            body = body.replace("HD2_DYNAMIC_MASKS", dynamic).replace("HD2_SURFACE_CASES", cover)
            shader = self.root / "ground.hlsl"
            shader.write_text(inputs + """
SamplerState SharedWrap;
float3 ground(float2 GroundGrid, inout float3 GroundNormal, inout float GroundAO, inout float GroundRough) {
    float GroundSpec = 0;
""" + body + """
}
float4 main(float2 uv : TEXCOORD0) : SV_Target {
    float3 n=0;
    float a=0, r=0;
    float3 c=ground(uv,n,a,r);
    return float4(c*a+n,r);
}
""", encoding="utf-8")
            for name, args in (("fxc.exe", ["/T","ps_5_0"]), ("dxc.exe", ["-T","ps_6_6","-HV","2021"])):
                with self.subTest(slots=len(slots), graded=graded, shader_compiler=name):
                    cp = subprocess.run([str(sdk / name), *args, "-E", "main", "-Fo",
                                         str(shader.with_suffix(".bin")), str(shader)],
                                        capture_output=True, timeout=30)
                    self.assertEqual(cp.returncode, 0, cp.stderr.decode(errors="replace"))
