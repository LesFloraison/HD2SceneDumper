// Member of FBuilder. Keep weight textures as normal UE samples, so their source
// bytes and per-layer channels can still be audited independently of the shader.
bool GroundBlend(UMaterial* M, const FJson& Data, UMaterialExpression* WeightUV, const FGroundArrays& Arrays)
{
    auto* Expr = Node<UMaterialExpressionCustom>(M,-440,0);
    Expr->Description = TEXT("Terrain projector height blend");
    Expr->OutputType = CMOT_Float3;
    Expr->Inputs.Reset();
    auto Input = [&](const FString& Name, UMaterialExpression* Value, int32 Index=0)
    {
        auto& In = Expr->Inputs.AddDefaulted_GetRef();
        In.InputName = *Name;
        In.Input.Connect(Index,Value);
    };
    auto Output = [&](const TCHAR* Name, ECustomMaterialOutputType Type)
    {
        auto& Out = Expr->AdditionalOutputs.AddDefaulted_GetRef();
        Out.OutputName = Name;
        Out.OutputType = Type;
    };
    Output(TEXT("GroundNormal"),CMOT_Float3);
    Output(TEXT("GroundAO"),CMOT_Float1);
    Output(TEXT("GroundRough"),CMOT_Float1);
    Expr->RebuildOutputs();
    Input(TEXT("GroundGrid"),Node<UMaterialExpressionTextureCoordinate>(M,-1050,-490));
    TMap<FString,UMaterialExpressionTextureSample*> Weights;
    FString Candidates, Cases;
    int32 Row = 0;
    for (int32 i=0;i<Arrays.Textures.Num();++i)
    {
        auto* T = Node<UMaterialExpressionTextureObject>(M,-1020,i*290);
        T->Texture = Arrays.Textures[i];
        T->SamplerType = T->Texture->SRGB ? SAMPLERTYPE_Color : SAMPLERTYPE_Masks;
        Input(FGroundArrays::Name(i),T);
    }
    for (const auto& Entry : Data->GetArrayField(TEXT("layers")))
    {
        const auto& Layer = Entry->AsObject();
        const int32 Id = Layer->GetIntegerField(TEXT("slot"));
        const int32 Mode = Layer->GetIntegerField(TEXT("blend_mode"));
        const int32 Channel = Layer->GetIntegerField(TEXT("channel"));
        const double Sharpen = Layer->GetNumberField(TEXT("bomb_sharpen"));
        if (Id<1 || Id>31 || Mode<0 || Mode>1 || Channel<0 || Channel>3 || !FMath::IsFinite(Sharpen))
            return false;
        const FString Weight = Layer->GetStringField(TEXT("weight"));
        auto*& Mask = Weights.FindOrAdd(Weight);
        if (!Mask)
        {
            Mask = Sample(M,Weight,SAMPLERTYPE_LinearColor,-1690,Row,true);
            if (!Mask) return false;
            Mask->Coordinates.Connect(0,WeightUV);
        }
        Input(FString::Printf(TEXT("GroundW%d"),Id),Mask,Channel+1);
        auto Map = [&](const TCHAR* Field) {
            return Arrays.Slices.Find(FGroundArrays::Key(Field,Layer->GetStringField(Field)));
        };
        const auto* C = Map(TEXT("albedo"));
        const auto* D = Map(TEXT("displacement"));
        const auto* N = Map(TEXT("nar"));
        if (!C || !D || !N) return false;
        Candidates += FString::Printf(TEXT("Consider(GroundW%d, %du);\n"),Id,Id);
        Cases += FString::Printf(TEXT("case %du: Fetch(GroundArray%d,%d,GroundArray%d,%d,GroundArray%d,%d,%d,%.9f); break;\n"),
            Id,C->Group,C->Index,D->Group,D->Index,N->Group,N->Index,Mode,Sharpen);
        Row += 290;
    }
    Expr->Code = TEXT(R"SHADER(
// 25480438. Prepass 0x972691f0d6cab16b PS +353880. The layer maps already
// aggregate the three raw slots per texel and interpolate contributions by ID.
uint3 ids = 0;
float3 amounts = 0;
// SM5 rejects dynamic vector-component writes.
#define Consider(w,id) { if(amounts.z<=min(amounts.x,amounts.y)) { if(w>amounts.z){ amounts.z=w; ids.z=id; } } else if(amounts.y<=amounts.x) { if(w>amounts.y){ amounts.y=w; ids.y=id; } } else if(w>amounts.x) { amounts.x=w; ids.x=id; } }
HD2_CANDIDATES
#undef Consider
amounts /= max(1e-8, amounts.x + amounts.y + amounts.z);
[unroll] for (int k=0;k<3;k++) if (amounts[k]<.001) { amounts[k]=0; ids[k]=0; }
// Ascending slot ID is the order of the three compositing passes.
if (ids.y > ids.z) { ids.yz=ids.zy; amounts.yz=amounts.zy; }
if (ids.x > ids.z) { ids.xz=ids.zx; amounts.xz=amounts.zx; }
if (ids.x > ids.y) { ids.xy=ids.yx; amounts.xy=amounts.yx; }
float remainder = 1-amounts.z;
float3 p = float3(remainder-amounts.y < .0001 ? 0 : amounts.x/(remainder-amounts.y),
                  remainder < .0001 ? 0 : amounts.y/remainder, amounts.z);
float3 curve = 2*p*(2*p*p - 3*p + 2);

// Use the centred world origin before hashing. A whole-tile translation
// preserves unrotated repeats but changes every pseudo-random selection.
float2 dims = HD2_GRID_DIMS;
float2 uv = (GroundGrid - .5*dims) * (float2(384,-384)/dims);
float2 gx = ddx(uv), gy = ddy(uv);
uint2 cell = asuint(int2(floor(uv)));
uint origin = cell.x * 0x27d4eb2du + cell.y * 0x165667b1u;
uint4 hash = origin + uint4(0u,0x27d4eb2du,0x165667b1u,0x3e2b52deu);
hash = ((hash ^ (hash >> 15u)) * ((hash >> 27u) | 1u)) & 0xffffffu;
float4 noise = float4(hash) * (1./16777216.);
float2 fracUV = frac(uv);
float2 pairNoise = lerp(noise.xz, noise.yw, fracUV.x);
float selection = 8 + 8*lerp(pairNoise.x, pairNoise.y, fracUV.y);
float t = frac(selection);
// Rows 0 and 1 are (a,b) and (-b,a). Same immediate constant buffer in
// the prepass and 0xfb8c5ec0882a9c43 PS +50344 and +110632.
static const float2 row0[16] = {
    float2(-.0956032202,-.995419502), float2(-.739123464, .673569977),
    float2(-.961537361,-.274674207), float2( .428477854,-.903552294),
    float2( .518034160, .855359912), float2( .973576963,-.228359029),
    float2(-.684551716,-.728964329), float2(-.231257543, .972892582),
    float2(-.966545343, .256495863), float2( .761034012, .648711979),
    float2( .790678442,-.612231612), float2(-.382427990, .923985302),
    float2(-.417038560,-.908888817), float2(-.996590674,-.0825048611),
    float2( .279817611,-.960053205), float2( .814662874, .579934835)
};
float2 a = row0[uint(selection)&15u], b = row0[(uint(selection)+1u)&15u];
float2x2 ma = float2x2(a.x,a.y,-a.y,a.x), mb = float2x2(b.x,b.y,-b.y,b.x);
float2 ua = mul(ma,uv), ub = mul(mb,uv);
float baseHeight = .5;
float3 color = 0;
float3 normal = float3(0,0,1);
float2 surface = float2(1,.75);
// A shared wrap sampler keeps all terrain layers under the sampler limit.
// Gradients come from unrotated world UV, including across hash boundaries.
#define GroundSample(tex,idx,coord) tex.SampleGrad(View.MaterialTextureBilinearWrapedSampler, float3(coord,idx), gx, gy)
#define Fetch(C,ci,D,di,N,ni,mode,sharp) { rotated = mode!=0; strength=sharp; ca=GroundSample(C,ci,rotated?ua:uv); na=GroundSample(N,ni,rotated?ua:uv); ha=GroundSample(D,di,rotated?ua:uv).r; if (rotated) { cb=GroundSample(C,ci,ub); nb=GroundSample(N,ni,ub); hb=GroundSample(D,di,ub).r; } }
[loop] for (int s=0;s<3;s++)
{
    uint id = ids[s];
    if (id==0u) continue;
    bool rotated = false;
    float strength = 0;
    float4 ca = 0, cb = 0, na = 0, nb = 0;
    float ha = .5, hb = .5;
    switch(id)
    {
        HD2_CASES
        default: break;
    }
    float h = ha;
    na.xy = 2*na.xy - 1;
    if (rotated)
    {
        // Displacement and albedo rotate alike but have separate blend masks.
        h = lerp(ha,hb,saturate(4*(ha-hb+3*t-1)));
        float2 masks = saturate((float2(ca.a,cb.a)-.5)*strength+.5);
        float f = saturate(4*(masks.x-masks.y+3*t-1));
        ca = lerp(ca,cb,f);
        na.xy = mul(ma,na.xy);
        nb.xy = mul(mb,2*nb.xy-1);
        na = lerp(na,nb,f);
    }
    if (id==31u) h = .5;
    float alpha = saturate(.5 + 5*(h - baseHeight + 2*curve[s] - 2));
    baseHeight = lerp(baseHeight,h,alpha);
    // imp_map stores two truncated 8-bit alpha values. The first pass is opaque.
    alpha = s==0 ? 1 : floor(alpha*255)/255;
    color = lerp(color,ca.rgb,alpha);
    float3 n = float3(na.xy, sqrt(abs(1-dot(na.xy,na.xy))));
    normal = lerp(normal,n,alpha);
    surface = lerp(surface,na.zw,alpha);
}
#undef Fetch
#undef GroundSample
GroundAO = surface.x;
GroundRough = .045 + .955*saturate(surface.y);
GroundNormal = normalize(normal);
return color;
)SHADER");
    const FString GridSize = FString::Printf(TEXT("float2(%d,%d)"),
        Data->GetIntegerField(TEXT("width"))-1,Data->GetIntegerField(TEXT("height"))-1);
    Expr->Code.ReplaceInline(TEXT("HD2_GRID_DIMS"),*GridSize);
    Expr->Code.ReplaceInline(TEXT("HD2_CANDIDATES"),*Candidates);
    Expr->Code.ReplaceInline(TEXT("HD2_CASES"),*Cases);
    auto* Ed = M->GetEditorOnlyData();
    Ed->BaseColor.Connect(0,Expr);
    Ed->Normal.Connect(1,Expr);
    Ed->AmbientOcclusion.Connect(2,Expr);
    Ed->Roughness.Connect(3,Expr);
    return true;
}
