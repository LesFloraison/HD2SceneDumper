// Platform kit PS 0x7cf2e6ec. Retain the near projection at all distances.
// The global weather pass and per-instance wetness are unavailable here.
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
return saturate(tint - .05*value);
)SHADER")
