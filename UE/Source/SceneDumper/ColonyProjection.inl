// Static terms from colonies trim material 0xf2bf294bd4631250 (PS 0x51d7439b).
// The matching source parameters are checked before enabling this material.
TEXT(R"SHADER(
// Each UV tile along V selects a different material. Vertex color is unused.
int slot = (int)clamp(4.0 - floor(ColonyUV.y), 0.0, 7.0);
// Constant-column trim and props. For base kits without a verified per-
// instance selector, average in linear space. Five rows are column-invariant.
#if HD2_COLUMN_MEAN
float3 tint = 0;
[loop] for (int k=0;k<32;k++)
    tint += Texture2DSampleLevel(ColonyLUT, ColonyLUTSampler,
                                float2((k+.5)/32., (slot+.5)/8.), 0).rgb / 32.;
#else
float3 tint = Texture2DSampleLevel(ColonyLUT, ColonyLUTSampler,
                                  float2(.5, (slot + .5) / 8.0), 0).rgb;
#endif
float4 nac = Texture2DSample(ColonyNAC, ColonyNACSampler, ColonyUV);
// Per-slot constants in the same order as the source material.
// Base roughness, metallic, tile multiplier, one-based surface layer.
#if HD2_COLONY_VARIANT
HD2_COLONY_TABLES
#else
static const float4 props[8] = {
    float4(.50,0,1,2), float4(.50,0,1,2), float4(.52,0,.5,2), float4(.38,0,1.754,2),
    float4(.37,0,1.25,2), float4(.29,0,2.75,0), float4(.36,1,2,2), float4(.26,0,2,0)
};
// Surface normal, value and roughness strengths.
static const float3 response[8] = {
    float3(.25,.1,.35), float3(.25,.1,.35), float3(1,.2,.15), float3(.25,.1,.1),
    float3(.25,.025,.01), float3(0,.05,0), float3(.5,0,.15), float3(1,0,0)
};
static const float3 wear[8] = {
    float3(.25,-.5,.5), float3(.5,-.5,1), float3(.5,-1,1), float3(-1,-1,.5),
    float3(-.75,-1,1), float3(1,-1,1), float3(.5,0,1), float3(.5,0,0)
};
static const float4 buildUp[8] = {
    float4(.1,-.1,0,.25), float4(.1,-.1,0,.25), float4(-.25,0,.25,-.25), float4(.08,.0574,.1115,.215),
    float4(0,.0109,.055,.16), float4(0,.045,0,.075), float4(0,0,.25,-.25), float4(.2,0,0,.15)
};
#endif
float4 p = props[slot];
float3 s = response[slot];
float3 w = wear[slot];
float4 b = buildUp[slot];

// VS 0x5b377870 passes world metres, with the source Y convention.
float3 P = ColonyPosition * float3(.01,-.01,.01);
float3 N = Parameters.TangentToWorld[2] * float3(1,-1,1);
float3 a = abs(N);
int axis = a.x > a.y ? (a.x > a.z ? 0 : 2) : (a.y > a.z ? 1 : 2);
float2 uv = (axis == 0 ? P.yz : (axis == 1 ? P.xz : P.xy)) * p.z;
#if HD2_CITY_TILES
const float2 periods = float2(8.0,8.0);
#else
const float2 periods = float2(4.0,2.0);
#endif
float4 detail = 2 * Texture2DSample(ColonyDetail, ColonyDetailSampler, uv / periods.x) - 1;
float4 surf = 2 * Texture2DSample(ColonySurface, ColonySurfaceSampler, uv / periods.y) - 1;
#if HD2_COLONY_VARIANT
float4 firstSurface = 2 * Texture2DSample(ColonyFirst, ColonyFirstSampler, uv / periods.y) - 1;
if (p.w == 1) surf = firstSurface;
#endif
if (p.w == 0) surf = 0;

// Project the surface perturbation into the tangent frame, then combine it
// with trim normal XY. The X-axis projection inverts the first component.
float3 delta = axis == 0 ? float3(0,-surf.x,surf.y) :
              (axis == 1 ? float3(surf.x,0,surf.y) : float3(surf.xy,0));
float3 projected = mul(Parameters.TangentToWorld, (N + delta) * float3(1,-1,1));
float2 xy = nac.rg * 2 - 1;
ColonyNormal = normalize(float3(xy + projected.xy * s.x,
                                sqrt(abs(1 - dot(xy,xy))) * projected.z));
ColonyAO = saturate(nac.b);
ColonyRough = saturate(p.x + dot(b,detail) + surf.a * s.z);
ColonyMetal = p.y;

float3 attenuation = 1 - detail.rga * b.rga * w.x;
float cavity = saturate(1 - 2*nac.a);
float edge = saturate(2*nac.a - 1);
float scale = .75 * attenuation.x * attenuation.y * attenuation.x * attenuation.z;
scale *= (1 + w.y*cavity) * (1 + w.z*edge);
return saturate(tint * scale + surf.b * s.y);
)SHADER")
