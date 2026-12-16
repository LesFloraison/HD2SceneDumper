// Auxiliary outputs keep the original ORM and normal wires for disabled layers.
TEXT(R"SHADER(
float3 result = WXBase;
WXNormal = WXBaseN;
WXOcclusion = WXBaseAO;
WXRough = WXBaseR;
float3 sourceN = normalize(mul(WXBaseN,Parameters.TangentToWorld))*float3(1,-1,1);
float3 sourceP = WXWorld*float3(.01,-.01,.01);
float heightM = WXLocal.z*.01;
float dirt = 0, amount = 0;
#if HD2_WX_BARK
// 6a87761102399672 PS 3. Wrap is a remap of the shaded Z slope.
// Unlike the triplanar shader this uses UV0, and grades the mixed RGB.
float heightFade = pow(saturate(heightM/max(.001,WXFade.x)),max(.001,WXFade.y));
float influence = 1 - WXFade.z*heightFade;
float facing = pow(saturate((sourceN.z+WXWrap.y)/(1+WXWrap.y)),max(.001,WXWrap.z));
amount = saturate((facing-.4*(1.5-WXWrap.x*influence))*4*WXWrap.x*influence)*saturate(WXCover);
float2 uv = WXBarkUV*WXDetail.x;
float4 nar = Texture2DSample(WXNAR,WXNARSampler,uv);
float3 moss = Texture2DSample(WXColorMap,WXColorMapSampler,uv).rgb;
float3 wxColor = lerp(result,moss,amount);
result = lerp(wxColor,HD2_WX_GRADE,amount);
float2 xy = (nar.xy*2-1)*float2(-1,1)*amount*saturate(WXDetail.z);
float3 detailN = float3(xy,sqrt(saturate(1-dot(xy,xy))));
float3 t = WXBaseN + float3(0,0,1);
float3 u = detailN*float3(-1,-1,1);
float3 combined = t*dot(t,u)-u*t.z;
combined *= rsqrt(max(1e-8,dot(combined,combined)));
WXNormal = normalize(lerp(combined,detailN,saturate(.8*WXDetail.y*amount)));
WXRough = lerp(WXRough,nar.a,amount);
WXOcclusion = lerp(min(WXOcclusion,lerp(1,nar.b,amount)),nar.b,saturate(.5*WXDetail.y*amount));
#endif
#if HD2_WX_DIRT
// 98f5b0b542f2f356 PS 81. Mask R distributes the stain, G breaks up
// its local-height gradient, B changes roughness even outside the stain.
float3 weights = max(.001,pow(abs(sourceN),16));
weights /= dot(weights,float3(1,1,1));
float3 mask = Texture2DSample(WXMask,WXMaskSampler,(sourceP.yz+.3333)*WXGradient.z).rgb*weights.x;
mask += Texture2DSample(WXMask,WXMaskSampler,sourceP.xz*WXGradient.z).rgb*weights.y;
mask += Texture2DSample(WXMask,WXMaskSampler,sourceP.xy*WXGradient.z).rgb*weights.z;
float rangeM = WXGradient.y-WXGradient.x;
float gradient = abs(rangeM)>.00001 ? 1-saturate((heightM-WXGradient.x)/rangeM) : 0;
float aoDirt = saturate((1-WXBaseAO)*4-(1-WXFactors.y))*saturate(WXFactors.y*16);
dirt = saturate(max(0,gradient-mask.g)*WXFactors.x+aoDirt);
dirt = saturate(saturate(max(0,dirt-mask.r*.05)*mask.r-(1-WXStrength.x))*WXStrength.y);
float detail = pow(saturate(.5+.5*sin((WXBaseR-.8)*15.707964)),.75+.6*WXBaseAO);
float dm = WXFactors.z, dm2 = dm*dm;
float facingDirt = saturate(1+(sourceN.z-1)*(1-.5*dm2*dm2))*(1-dm2);
detail = pow(abs(dirt*lerp(detail,1,facingDirt)),1+2*dm)*(1-.5*dm2);
dirt = saturate(lerp(dirt,detail,WXStrength.z))*saturate(WXDirt);
result = lerp(result,WXStain,dirt);
WXRough = lerp(WXRough+(2*mask.b-1)*WXFinish.x*saturate(WXDirt),saturate(2*WXFinish.y),dirt);
#endif
#if HD2_WX_COVER
float2 uv = sourceP.xy*WXSurface.z;
float4 coat = Texture2DSample(WXColorMap,WXColorMapSampler,uv);
float4 nar = Texture2DSample(WXNAR,WXNARSampler,uv);
float3 wxColor = coat.rgb;
float up = saturate((clamp(sourceN.z,-.5,1)+.5)/1.5-(1-WXSurface.x)-.25*(1-coat.a));
amount = saturate(saturate(up*2*WXSurface.y*coat.a-(1-WXEnvironment.x))*WXEnvironment.y)*saturate(WXCover);
result = lerp(result,HD2_WX_GRADE,amount);
float2 delta = nar.xy*2-1;
float3 fine = float3(delta,sqrt(saturate(1-dot(delta,delta))));
float3 ns = normalize(lerp(sourceN,fine,saturate(amount*WXEnvironment.z)));
WXNormal = normalize(mul(Parameters.TangentToWorld,ns*float3(1,-1,1)));
WXRough = lerp(WXRough,nar.a,amount);
#endif
// UE has no deferred HD2 wetness channel. Approximate the captured
// uniform wet response separately from the unknown per-pixel water state.
WXRough = lerp(saturate(WXRough),min(saturate(WXRough),.12),saturate(WXWet));
if (WXDebug > .5) return WXDebug < 1.5 ? amount.xxx : dirt.xxx;
return saturate(result);
)SHADER")
