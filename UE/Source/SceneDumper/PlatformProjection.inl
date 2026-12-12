// Platform kit PS 0x7cf2e6ec. Retain the near projection at all distances.
// Static coverage only. Per-instance wetness and dirt are unavailable.
TEXT(R"SHADER(
#if HD2_PLATFORM_SIDE
float3 baseTint = float3(.1608, .1451, .1255);
float3 secondaryTint = float3(.2392, .2196, .2157);
float3 tertiaryTint = float3(.0784, .0784, .0784);
float roughScale = .25;
#else
float3 baseTint = float3(.10980392, .101960786, .09019608);
float3 secondaryTint = float3(.21176471, .19215687, .1882353);
float3 tertiaryTint = float3(0, 0, 0);
float roughScale = .5;
#endif
// Convert UE cm to source metres, then project along X, -Y and -Z.
float3 P = PlatformPosition * float3(.01, .01, -.01);
float3 N = Parameters.TangentToWorld[2] * float3(1,-1,1);
// Rescale before raising to power 128 to avoid underflow on sloping faces.
float3 w = abs(N);
w /= max(max(w.x, w.y), max(w.z, .00001));
[unroll] for (int i = 0; i < 7; ++i) w *= w;
w /= max(w.x + w.y + w.z, .00001);

float4 pattern = 0;
float4 surface = 0;
float3 normalWS = float3(2*N.xy,N.z);
[unroll] for (int axis = 0; axis < 3; ++axis)
{
    float2 uv = axis == 0 ? P.yz : (axis == 1 ? P.xz : P.xy);
    float4 pat = Texture2DSample(PlatformPattern, PlatformPatternSampler, uv * .25);
    float4 surf = Texture2DSample(PlatformSurface, PlatformSurfaceSampler, uv * .125);
    pattern += pat * w[axis];
    surface += surf * w[axis];
    // The source adds both XY baselines, but only the pattern contributes
    // a vertical perturbation on walls. X projection reverses its U slope.
    float2 d = (pat.rg + surf.rg - 1) * 2;
    float z = 2*pat.g - 1;
    normalWS += w[axis] * (axis == 0 ? float3(0,-d.x,z) :
                          (axis == 1 ? float3(d.x,0,z) : float3(d.xy,0)));
}
PlatformNormal = normalize(mul(Parameters.TangentToWorld, normalWS * float3(1,-1,1)));
PlatformAO = saturate(pattern.b);
float value = 2*pattern.a - 1;
PlatformRough = .045 + .955 * saturate(.75 + roughScale*(value + 2*surface.a - 1));
float blend = 2*surface.b - 1;
float3 tint = lerp(baseTint, secondaryTint, saturate(blend));
tint = lerp(tint, tertiaryTint, saturate(-blend));
float3 albedo = saturate(tint - .05*value);
#if HD2_PLATFORM_COVER
float2 coverUV = P.xy * float2(1,-1) * CoverLocal.z;
float4 snow = Texture2DSample(CoverAlbedo,CoverAlbedoSampler,coverUV);
float4 nar = Texture2DSample(CoverNAR,CoverNARSampler,coverUV);
float3 ns = normalize(normalWS);
float up = saturate((clamp(ns.z,-.5,1)+.5)/1.5 - (1-CoverLocal.x) - .25*(1-snow.a));
float amount = saturate(saturate(up*2*CoverLocal.y*snow.a - (1-CoverGlobal.x))*CoverGlobal.y);
float2 delta = nar.xy*2-1;
float3 fine = float3(delta,sqrt(saturate(1-dot(delta,delta))));
ns = normalize(lerp(ns,fine,saturate(amount*CoverGlobal.z)));
PlatformNormal = normalize(mul(Parameters.TangentToWorld, ns*float3(1,-1,1)));
PlatformRough = lerp(PlatformRough,.045+.955*nar.a,amount);
albedo = lerp(albedo,snow.rgb,amount);
#endif
return albedo;
)SHADER")
