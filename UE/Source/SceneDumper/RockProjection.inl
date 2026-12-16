// Material custom node. Three texture layers per projection, sampled in local
// metres. The separate texture objects keep wrap and mip generation per slice.
TEXT(R"SHADER(
float3 P = float3(RockUV1, RockUV2.x);
float3 V = normalize(float3(RockUV2.y, RockUV3));
float3 dx = ddx(P), dy = ddy(P);
float2 ux = ddx(RockUV0), uy = ddy(RockUV0);
float s = (ux.x*uy.y-ux.y*uy.x) < 0 ? -1 : 1;
float3 T = s*((dx-dot(V,dx)*V)*uy.y-(dy-dot(V,dy)*V)*ux.y);
if (dot(T,T)<1e-20) T = cross(V, abs(V.z)<.9 ? float3(0,0,1) : float3(0,1,0));
T = normalize(T);
float3 B = cross(V,T)*s*(dot(dy,cross(V,dx))<0 ? -1 : 1);
float2 baseXY = RockBase.rg*float2(2,-2)+float2(-1,1);
float2 baseSq = baseXY*baseXY;
baseXY *= rsqrt(max(1-baseSq.x-baseSq.y, max(baseSq.x,baseSq.y)*.000061));
float3 G = (baseXY.x*T+baseXY.y*B)*RockStrength.x;
float3 N = normalize(lerp(normalize(V+G),V,RockBlend.y));
#if HD2_ROCK_COVER
float3 q = abs(N);
float3 weights = q.x>q.y && q.x>q.z ? float3(1,0,0) :
    (q.y>=q.x && q.y>q.z ? float3(0,1,0) : float3(0,0,1));
#else
float3 q = pow(abs(N),1+abs(RockBlend.x));
float3 weights = saturate(1.2*q/max(1e-10,q.x+q.y+q.z)-.1);
#endif
float2 m = RockMask.rg;
float2 f = 2*m*(2*m*m-3*m+2);
float3 albedo = 0;
float4 surface = 0;
float3 slope = 0;
[unroll] for(int axis=0; axis<3; ++axis)
{
    float2 uv = axis==0 ? P.zy : (axis==1 ? P.zx : P.xy);
    float4 c0 = Texture2DSample(RockA0,RockA0Sampler,uv*RockScale.x);
    float4 d0 = Texture2DSample(RockD0,RockD0Sampler,uv*RockScale.x);
#if HD2_VISTA_PASS
    // The distant terrain uses the first slice with the primary tiling.
    albedo += weights[axis]*c0.rgb;
    float4 data = d0;
#else
    float4 c1 = Texture2DSample(RockA1,RockA1Sampler,uv*RockScale.y);
    float4 c2 = Texture2DSample(RockA2,RockA2Sampler,uv*RockScale.z);
    float4 d1 = Texture2DSample(RockD1,RockD1Sampler,uv*RockScale.y);
    float4 d2 = Texture2DSample(RockD2,RockD2Sampler,uv*RockScale.z);
    float2 blend = saturate(.5 + 1.5*(float2(c1.a-c0.a,c2.a-lerp(c0.a,c1.a,m.r))+2*f-2));
    albedo += weights[axis]*lerp(lerp(c0.rgb,c1.rgb,blend.x),c2.rgb,blend.y);
    float4 data = lerp(lerp(d0,d1,blend.x),d2,blend.y);
#endif
    surface += weights[axis]*data;
    float2 xy = data.rg*float2(2,-2)+float2(-1,1);
    float2 sq = xy*xy;
    xy *= weights[axis]*rsqrt(max(1-sq.x-sq.y, max(sq.x,sq.y)*.000061));
    slope += axis==0 ? float3(0,xy.y,xy.x) : (axis==1 ? float3(xy.y,0,xy.x) : float3(xy,0));
}
float3 normalDelta = (slope-dot(slope,N)*N)*RockStrength.y;
albedo = saturate(albedo*RockBlend.z);
#if HD2_VISTA_PASS
float2 groundUV = RockUV0 * VistaGroundParams.x;
float2 detailUV = RockUV0 * VistaDetailParams.x;
float3 ground = Texture2DSample(VistaGround, VistaGroundSampler, groundUV).rgb;
float3 detail = Texture2DSample(VistaDetail, VistaDetailSampler, detailUV).rgb;
float4 gNAR = Texture2DSample(VistaGroundNAR, VistaGroundNARSampler, groundUV);
float4 dNAR = Texture2DSample(VistaDetailNAR, VistaDetailNARSampler, detailUV);
albedo = lerp(albedo,saturate(ground*VistaGroundParams.y),m.r);
albedo = lerp(albedo,saturate(detail*VistaDetailParams.y),m.g);
albedo *= 1+VistaOverlay.x*(2*RockMask.b-1);
surface = lerp(lerp(surface,gNAR,m.r),dNAR,m.g);
float4 xy2 = float4(gNAR.xy,dNAR.xy)*float4(2,-2,2,-2)+float4(-1,1,-1,1);
float4 sq2 = xy2*xy2;
float2 invZ = rsqrt(max(1-sq2.xz-sq2.yw,max(sq2.xz,sq2.yw)*.000061));
normalDelta = lerp(normalDelta,(xy2.x*T + xy2.y*B)*invZ.x*VistaGroundParams.z, m.r);
normalDelta = lerp(normalDelta,(xy2.z*T + xy2.w*B)*invZ.y*VistaDetailParams.z, m.g);
#endif
float3 n = normalize(V+G+normalDelta);
RockNormal = float3(dot(n,T),dot(n,B),dot(n,V));
RockAO = saturate(lerp(1,RockBase.b,RockStrength.z)*lerp(1,surface.b,RockDetailAO.x));
RockRough = .045+.955*saturate(surface.a);
#if HD2_ROCK_COVER
// Arctic PS 0x540d8d39 and 0xbddb43a2. Work in world metres so that
// rotation of each instance affects its snow.
float3 flipY = float3(1,-1,1);
float3 pos = CoverPosition * (.01*flipY);
float3 geom = normalize(Parameters.TangentToWorld[2]) * flipY;
float3 detailN = normalize(mul(RockNormal,Parameters.TangentToWorld)) * flipY;
float c = saturate(CoverLocal.x);
#if HD2_ROCK_ZONE
// Estimated from the captured zone mixture and each zone's snow weight.
float2 zoneUV = CoverPosition.xy/204800 + .5;
c = saturate(c + CoverZoneMult*Texture2DSampleLevel(CoverZone,CoverZoneSampler,zoneUV,1).g);
#endif
float extraSnow = 0;
#if HD2_ROCK_DIRT
float fineDirt = smoothstep(0,max(.0001,1-DirtDetail.y),DirtDetail.x-surface.b);
float cavity = saturate(1-RockBase.b-pow(max(0,surface.b*.5),4));
float baseDirt = smoothstep(0,max(.0001,1-DirtAO.y),cavity-(1-DirtAO.x));
float dirt = saturate(max(max(fineDirt,baseDirt),RockBase.a*DirtDetail.z));
albedo = lerp(albedo,pow(abs(DirtTint),2.2),max(dirt,.001));
RockRough = lerp(RockRough,.045+.955*DirtFinish.x,saturate(dirt*DirtFinish.y));
extraSnow = dirt*DirtAO.z;
#endif
#endif
HD2_ROCK_GRADE
#if HD2_ROCK_COVER
float up = (clamp(geom.z,-.05,1)+.05)/1.05;
float smoothWeight = saturate(((up+pow(c,.7)-1)*2.5-.1)/1.1);
smoothWeight = saturate(smoothWeight+extraSnow);
float3 sn = normalize(lerp(detailN,geom,saturate(smoothWeight*CoverSurface.y)));
float slopeWeight = saturate(((clamp(sn.z,-.125,1)+.125)/1.125+c*c-1)*2.5/(c*c+.001));
float occlusionWeight = saturate((1-RockAO)*CoverLocal.y*saturate(sn.z)-CoverLocal.z);
float amount = saturate(slopeWeight + occlusionWeight + extraSnow);
float3 w = abs(sn);
bool useX = w.x > w.y && w.x > w.z;
bool useY = w.y >= w.x && w.y > w.z;
float2 plane = useX ? pos.yz : (useY ? pos.xz : pos.xy);
float4 pnrb = Texture2DSample(CoverPNRB,CoverPNRBSampler,plane*CoverSurface.x);
float2 d = pnrb.rg*2-1;
float2 snowSlope = -d*rsqrt(max(1-dot(d,d),max(d.x*d.x,d.y*d.y)/16384.0));
float3 grad = useX ? float3(0,snowSlope) : (useY ? float3(snowSlope.x,0,snowSlope.y) : float3(snowSlope,0));
grad -= dot(grad,sn)*sn;
float3 finalN = normalize(lerp(sn,normalize(sn+grad),amount*amount))*flipY;
RockNormal = normalize(mul(Parameters.TangentToWorld,finalN));
float3 glitter = Texture2DSample(CoverGlints,CoverGlintsSampler,plane*CoverGlitter.x).rgb*2-1;
float3 micro = float3(glitter.xy,sqrt(abs(1-dot(glitter.xy,glitter.xy))));
float shine = saturate(dot(micro,ResolvedView.ViewForward*flipY)/max(.0001,1-CoverGlitter.y)-1);
RockRough = lerp(RockRough,.045+.955*saturate(CoverSurface.z+glitter.z*CoverGlitter.z-shine),amount);
RockSpec = lerp(.5,saturate(pnrb.a*CoverSpec),amount);
RockAO += .5*(1-RockAO)*amount;
albedo = lerp(albedo,pow(max(CoverBase,.000001),1+pnrb.b),amount);
albedo = lerp(albedo,saturate(amount*CoverFuzz),amount*(1-saturate(dot(finalN,Parameters.CameraVector))));
#endif
return albedo;
)SHADER")
