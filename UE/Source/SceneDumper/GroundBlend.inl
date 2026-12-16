// Shared by ground, rock and SpeedTree materials. Group 0 bypasses the LUT.
static bool GradeTerms(const TArray<TSharedPtr<FJsonValue>>& Grades, const TCHAR* Base, FString* Terms)
{
    for (int32 g=0;g<Grades.Num();++g)
    {
        const TArray<TSharedPtr<FJsonValue>>* Matrix;
        if (!Grades[g]->TryGetArray(Matrix)) return false;
        if (Matrix->IsEmpty()) { Terms[g]=Base; continue; }
        if (Matrix->Num()!=4) return false;
        FString Coefficients;
        for (const auto& Vector : *Matrix)
        {
            const TArray<TSharedPtr<FJsonValue>>* Components;
            if (!Vector->TryGetArray(Components) || Components->Num()!=3) return false;
            for (const auto& Component : *Components)
            {
                double Value;
                if (!Component->TryGetNumber(Value) || !FMath::IsFinite(Value) || FMath::Abs(Value)>128.)
                    return false;
                if (!Coefficients.IsEmpty()) Coefficients += TEXT(",");
                Coefficients += FString::Printf(TEXT("%.9f"),Value);
            }
        }
        Terms[g] = FString::Printf(TEXT("saturate(mul(float4(%s,1),float4x3(%s)))"),Base,*Coefficients);
    }
    return true;
}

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
    FJson Snow;
    for (const auto& Entry : Data->GetArrayField(TEXT("layers")))
    {
        const FJson* Params;
        if (Entry->AsObject()->TryGetObjectField(TEXT("snow"),Params))
        {
            Snow = *Params;
            break;
        }
    }
    if (Snow) Output(TEXT("GroundSpec"),CMOT_Float1);
    Expr->RebuildOutputs();
    WeatherControls(M,Expr);
    Input(TEXT("GroundGrid"),Node<UMaterialExpressionTextureCoordinate>(M,-1050,-490));
    if (Snow)
    {
        auto* Glints = Node<UMaterialExpressionTextureObject>(M,-1070,-1250);
        Glints->SamplerType = SAMPLERTYPE_Masks;
        Glints->Texture = Texture(Snow->GetStringField(TEXT("glints")),Glints->SamplerType);
        if (!Glints->Texture) return false;
        Input(TEXT("GroundGlints"),Glints);
        auto Constant = [&](const TCHAR* Name, const FLinearColor& Color, int Y)
        {
            auto* V = Node<UMaterialExpressionConstant3Vector>(M,-1030,Y);
            V->Constant = Color;
            Input(Name,V);
        };
        Constant(TEXT("GroundFuzz"),LinearRGB(Snow,TEXT("snow_fuzz_color")),-990);
        Constant(TEXT("GroundSnowBase"),LinearRGB(Snow,TEXT("snow_base_color")),-1420);
        Constant(TEXT("GroundGlintParams"),FLinearColor(Snow->GetNumberField(TEXT("snow_glint_size")),
            Snow->GetNumberField(TEXT("snow_glint_amount")),Snow->GetNumberField(TEXT("snow_glint_intensity"))),-820);
        Constant(TEXT("GroundSurface"),FLinearColor(Snow->GetNumberField(TEXT("snow_roughness")),
            Snow->GetNumberField(TEXT("snow_glint_roughness")),Snow->GetNumberField(TEXT("snow_specular"))),-650);
    }
    TMap<FString,UMaterialExpressionTextureSample*> Weights;
    FString Candidates, Cases, GradeCases, SurfaceCases, Dynamic, IceSamples;
    // Inputs with the same file and semantic share one resource and HLSL
    // wrap sampler. In particular, every road can share one mask and cover.
    TMap<FString,FString> SurfaceInputs;
    auto SurfaceMap = [&](const FString& Path, EMaterialSamplerType Type, bool bClamp=false)
    {
        const FString Key = FString::Printf(TEXT("%d_%d_%s"),int(Type),int(bClamp),*Path);
        if (const auto* Existing = SurfaceInputs.Find(Key)) return *Existing;
        const int32 Index = SurfaceInputs.Num();
        const FString Name = FString::Printf(TEXT("TerrainWX%d"),Index);
        auto* Object = Node<UMaterialExpressionTextureObject>(M,-2190,Index*260);
        Object->SamplerType = Type;
        Object->Texture = Texture(Path,Type,bClamp);
        if (!Object->Texture) return FString();
        Input(Name,Object);
        SurfaceInputs.Add(Key,Name);
        return Name;
    };
    double Wetness=0.;
    Data->TryGetNumberField(TEXT("material_wetness"),Wetness);
    if (!FMath::IsFinite(Wetness) || Wetness<0 || Wetness>1) return false;
    Dynamic = FString::Printf(TEXT("float wetness=%.9f;\n"),Wetness);
    const FJson* Masks;
    if (Data->TryGetObjectField(TEXT("weather_masks"),Masks))
    {
        const FJson* Field;
        if ((*Masks)->TryGetObjectField(TEXT("zone"),Field))
        {
            const FString Tex = SurfaceMap((*Field)->GetStringField(TEXT("path")),SAMPLERTYPE_LinearColor,true);
            if (Tex.IsEmpty()) return false;
            Dynamic += FString::Printf(TEXT("weatherZone = Texture2DSampleLevel(%s,%sSampler,GroundGrid/dims,0).g;\n"),
                *Tex,*Tex);
        }
        auto DynamicMap = [&](const TCHAR* FieldName, const TCHAR* Target)
        {
            if (!(*Masks)->TryGetObjectField(FieldName,Field)) return true;
            const FString Tex = SurfaceMap((*Field)->GetStringField(TEXT("path")),SAMPLERTYPE_LinearColor,true);
            const auto& Center = (*Field)->GetArrayField(TEXT("center_xy_m"));
            const double Span = (*Field)->GetNumberField(TEXT("world_extent_m"));
            if (Tex.IsEmpty() || Center.Num()!=2 || !FMath::IsFinite(Span) || Span<.01 || Span>2048 ||
                !FMath::IsFinite(Center[0]->AsNumber()) || !FMath::IsFinite(Center[1]->AsNumber())) return false;
            Dynamic += FString::Printf(TEXT("{float2 q=(weatherXY-float2(%.8f,%.8f))*float2(1,-1)/%.8f+.5;"
                "if(all(q>=0)&&all(q<=1)) { %s = Texture2DSampleLevel(%s,%sSampler,q,0).r;"),
                Center[0]->AsNumber(),Center[1]->AsNumber(),Span,Target,*Tex,*Tex);
            if (FCString::Strcmp(Target,TEXT("trample"))==0)
            {
                Dynamic += FString::Printf(TEXT("float2 d=float2(.03125/%.8f,0);"
                    "trampleEdges=float4(Texture2DSampleLevel(%s,%sSampler,q-d.xy,0).r,"
                    "Texture2DSampleLevel(%s,%sSampler,q+d.xy,0).r,"
                    "Texture2DSampleLevel(%s,%sSampler,q-d.yx,0).r,"
                    "Texture2DSampleLevel(%s,%sSampler,q+d.yx,0).r);"),Span,*Tex,*Tex,*Tex,*Tex,*Tex,*Tex,*Tex,*Tex);
            }
            Dynamic += TEXT("}}\n");
            return true;
        };
        if (!DynamicMap(TEXT("terrain_trample"),TEXT("trample")) ||
            !DynamicMap(TEXT("wetness"),TEXT("wetness")) || !DynamicMap(TEXT("puddles"),TEXT("puddles")) ||
            !DynamicMap(TEXT("snow_melt"),TEXT("melt"))) return false;
    }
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
        const bool bIce = Mode==4 && (Id==10 || Id==11);
        if (Id<1 || Id>31 || Mode<0 || (!bIce && Mode>(Snow ? 3 : 1)) || Channel<0 || Channel>3)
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
        const auto* N = Map(TEXT("nar"));
        if (!C || !N) return false;
        if (bIce)
        {
            // Preserve the original linear preview for baked ice. No inferred
            // displacement, grading, or snow mask enters the height prepass.
            if (Layer->GetNumberField(TEXT("tiling"))!=.25) return false;
            IceSamples += FString::Printf(TEXT(
                "{ float w=GroundW%d; float2 q=GroundGrid*(512./dims);"
                "iceWeight+=w; iceRGB+=w*GroundArray%d.Sample(View.MaterialTextureBilinearWrapedSampler,float3(q,%d)).rgb;"
                "iceNAR+=w*GroundArray%d.Sample(View.MaterialTextureBilinearWrapedSampler,float3(q,%d)); }\n"),
                Id,C->Group,C->Index,N->Group,N->Index);
            Row += 290;
            continue;
        }
        const auto* D = Map(TEXT("displacement"));
        const double Sharpen = Layer->GetNumberField(TEXT("bomb_sharpen"));
        if (!D || !FMath::IsFinite(Sharpen)) return false;
        Candidates += FString::Printf(TEXT("Consider(GroundW%d, %du);\n"),Id,Id);
        Cases += FString::Printf(TEXT("case %du: Fetch(GroundArray%d,%d,GroundArray%d,%d,GroundArray%d,%d,%d,%.9f); break;\n"),
            Id,C->Group,C->Index,D->Group,D->Index,N->Group,N->Index,Mode,Sharpen);
        const TArray<TSharedPtr<FJsonValue>>* Grades;
        if (Layer->TryGetArrayField(TEXT("color_grade"),Grades))
        {
            FString Terms[3];
            if (Grades->Num()!=3 || Mode>1 || !GradeTerms(*Grades,TEXT("ca.rgb"),Terms)) return false;
            GradeCases += FString::Printf(TEXT("case %du: ca.rgb=lerp(lerp(%s,%s,gradeMask.x),%s,gradeMask.y); break;\n"),
                Id,*Terms[0],*Terms[1],*Terms[2]);
        }
        const FJson* Cover;
        const TArray<TSharedPtr<FJsonValue>>* Depth;
        const bool bDepth = Layer->TryGetArrayField(TEXT("trample_range"),Depth);
        const bool bCover = Layer->TryGetObjectField(TEXT("weather_cover"),Cover);
        if (bDepth || bCover)
        {
            SurfaceCases += FString::Printf(TEXT("case %du: {\n"),Id);
            if (bDepth)
            {
                if (Depth->Num()!=2 || !FMath::IsFinite((*Depth)[0]->AsNumber()) ||
                    !FMath::IsFinite((*Depth)[1]->AsNumber())) return false;
                SurfaceCases += FString::Printf(TEXT("depthRange=float2(%.9f,%.9f);\n"),
                    (*Depth)[0]->AsNumber(),(*Depth)[1]->AsNumber());
            }
            if (bCover)
            {
                const FJson& W = *Cover;
                auto Number = [&](const TCHAR* Key) { return W->GetNumberField(Key); };
                const FString MaskTex = SurfaceMap(W->GetStringField(TEXT("mask")),SAMPLERTYPE_Masks);
                if (MaskTex.IsEmpty()) return false;
                SurfaceCases += FString::Printf(TEXT(
                    "hasCover=true; maskData=float4(%.9f,%.9f,%.9f,%.9f);"
                    "coverAmounts=float3(%.9f,%.9f,%.9f); hardness=float3(%.9f,%.9f,%.9f);"
                    "pattern=%s.SampleLevel(View.MaterialTextureBilinearWrapedSampler,weatherXY*%.9f,0).r;\n"),
                    Number(TEXT("snow_amount")),Number(TEXT("snow_per_zone_disabling")),
                    Number(TEXT("snow_normal_mask")),Number(TEXT("snow_mask_depth")),
                    Number(TEXT("snow_mask")),Number(TEXT("snow_from_top")),Number(TEXT("snow_from_bottom")),
                    Number(TEXT("snow_mask_hardness")),Number(TEXT("snow_hardness_top")),
                    Number(TEXT("snow_hardness_bottom")),*MaskTex,Number(TEXT("snow_mask_tile"))*.01);
                if (W->HasField(TEXT("pnrb")))
                {
                    if (!Snow) return false;
                    const FString Tex = SurfaceMap(W->GetStringField(TEXT("pnrb")),SAMPLERTYPE_Masks);
                    if (Tex.IsEmpty()) return false;
                    SurfaceCases += FString::Printf(TEXT("snowCover=true;"
                        "coverA=%s.SampleGrad(View.MaterialTextureBilinearWrapedSampler,ua,gx,gy);"
                        "coverB=%s.SampleGrad(View.MaterialTextureBilinearWrapedSampler,ub,gx,gy);\n"),*Tex,*Tex);
                }
                else
                {
                    const FString Color = SurfaceMap(W->GetStringField(TEXT("albedo")),SAMPLERTYPE_Color);
                    const FString Normal = SurfaceMap(W->GetStringField(TEXT("normal")),SAMPLERTYPE_Masks);
                    if (Color.IsEmpty() || Normal.IsEmpty()) return false;
                    SurfaceCases += FString::Printf(TEXT("float factor=%.9f/.1875;"
                        "coverRGB=%s.SampleGrad(View.MaterialTextureBilinearWrapedSampler,uv*factor,gx*factor,gy*factor).rgb;"
                        "coverA=%s.SampleGrad(View.MaterialTextureBilinearWrapedSampler,uv*factor,gx*factor,gy*factor);\n"),
                        Number(TEXT("tile")),*Color,*Normal);
                    if (W->TryGetArrayField(TEXT("color_grade"),Grades))
                    {
                        FString Term;
                        if (Grades->Num()!=1 || !GradeTerms(*Grades,TEXT("coverRGB"),&Term)) return false;
                        SurfaceCases += FString::Printf(TEXT("coverRGB=%s;\n"),*Term);
                    }
                }
            }
            SurfaceCases += TEXT("break; }\n");
        }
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
float2 weatherXY = uv/.1875;
float weatherZone=0, trample=-1, puddles=0, melt=0, debugCover=0;
float4 trampleEdges=0;
HD2_DYNAMIC_MASKS
weatherZone *= saturate(WXZone);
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
#ifdef HD2_SNOW
// 0x96eb0557e68fabdc PS +18512 and 0x856baaff700e93ce PS +18664.
// Snow tiling is independent of the unrotated displacement prepass.
float3 sparkle = Texture2DSample(GroundGlints,GroundGlintsSampler,uv*(GroundGlintParams.x/.1875)).rgb*2-1;
float3 micro = normalize(float3(sparkle.xy,.15*sqrt(abs(1-dot(sparkle.xy,sparkle.xy)))));
float alignment = abs(dot(micro,ResolvedView.ViewForward*float3(1,-1,1)));
float threshold = max(.0001,1-GroundGlintParams.y);
float shine = saturate((pow(alignment,96)-threshold)/threshold);
float3 toEye = mul(Parameters.TangentToWorld,Parameters.CameraVector);
GroundSpec = .5;
#endif
// A shared wrap sampler keeps all terrain layers under the sampler limit.
// Gradients come from unrotated world UV, including across hash boundaries.
#define GroundSample(tex,idx,coord) tex.SampleGrad(View.MaterialTextureBilinearWrapedSampler, float3(coord,idx), gx, gy)
#define Fetch(C,ci,D,di,N,ni,mode,sharp) { \
    rotated = mode==1 || mode==2; isSnow=mode>=2; strength=sharp; \
    float scale = mode==2 ? .75 : (mode==3 ? .2/.1875 : 1); \
    float2 coord = (rotated?ua:uv)*scale; \
    ca=GroundSample(C,ci,coord); na=GroundSample(N,ni,coord); \
    da=GroundSample(D,di,mode==1?ua:uv); \
    if (rotated) { cb=GroundSample(C,ci,ub*scale); nb=GroundSample(N,ni,ub*scale); } \
    if (mode==1) db=GroundSample(D,di,ub); }
[loop] for (int s=0;s<3;s++)
{
    uint id = ids[s];
    if (id==0u) continue;
    bool rotated = false;
    bool isSnow = false;
    float strength = 0;
    float4 ca = 0, cb = 0, na = 0, nb = 0;
    float4 da = .5, db = .5;
    switch(id)
    {
        HD2_CASES
        default: break;
    }
)SHADER")
    TEXT(R"SHADER(
    float ha = da.r, hb = db.r, h = ha, surfaceHeight=ha;
    float2 gradeMask = da.ba;
    na.xy = 2*na.xy - 1;
    if (rotated)
    {
        // Displacement and albedo rotate alike but have separate blend masks.
        if (!isSnow) h = lerp(ha,hb,saturate(4*(ha-hb+3*t-1)));
        float2 masks = saturate((float2(ca.a,cb.a)-.5)*strength+.5);
        float f = saturate(4*(masks.x-masks.y+3*t-1));
        ca = lerp(ca,cb,f);
        surfaceHeight = lerp(ha,hb,f);
        gradeMask = lerp(da.ba,db.ba,f);
        na.xy = mul(ma,na.xy);
        nb.xy = mul(mb,2*nb.xy-1);
        na = lerp(na,nb,f);
    }
    // 0xfb8c5ec0882a9c43 PS +50344. Apply the three matrices to the
    // same linear sample, then blend secondary with B and detail with A.
    HD2_GRADES
    if (id==31u) h = .5;
    float alpha = saturate(.5 + 5*(h - baseHeight + 2*curve[s] - 2));
    baseHeight = lerp(baseHeight,h,alpha);
    // imp_map stores two truncated 8-bit alpha values. The first pass is opaque.
    alpha = s==0 ? 1 : floor(alpha*255)/255;
    float3 n = float3(na.xy, sqrt(abs(1-dot(na.xy,na.xy))));
    bool hasCover=false, snowCover=false;
    float4 maskData=0, coverA=0, coverB=0;
    float3 coverAmounts=0, hardness=0, coverRGB=0;
    float pattern=0, coverage=0, snowFraction=0;
    float2 depthRange=-1;
    HD2_SURFACE_CASES
    if (trample>=0 && depthRange.x>=0)
    {
        // Only measured, registered data can activate the footprint term.
        float level=saturate(trample/max(.0001,saturate(depthRange.y+.05)));
        float4 heights=clamp(trampleEdges,depthRange.x,depthRange.y);
        heights=lerp(heights,1-heights,saturate(2*level-1));
        float3 edge=normalize(float3((heights.xz-heights.yw)*float2(8,-8),1));
        float2 xy=n.xy*(.5+.5*level);
        float3 baseN=float3(-xy,sqrt(abs(1-dot(xy,xy))));
        edge.z+=1;
        n=normalize(edge*dot(edge,baseN)-baseN*edge.z);
    }
    if (hasCover)
    {
        // 87c0fa70 / f3c45246 / 0d646381 PS 3: G in generated_zone_material_input,
        // R in snow_mask_texture, and R of the rotated displacement layer.
        // The environment coverage gate used on platforms is absent here.
        float deficit=1-maskData.x;
        float zoneLoss=(1-weatherZone)*(1-maskData.y);
        float normalLoss=saturate((1-saturate(n.z))*maskData.z);
        float3 starts=float3(pattern-maskData.w*surfaceHeight,surfaceHeight,1-surfaceHeight)
                      +coverAmounts-1-deficit-zoneLoss-normalLoss;
        float3 amountsWX=saturate(starts/max(.00001,1-hardness));
        amountsWX=amountsWX*amountsWX*(3-2*amountsWX);
        coverage=saturate(max(amountsWX.x,amountsWX.y+amountsWX.z))*saturate(WXCover);
        if (!snowCover)
        {
            float2 q=coverA.xy*2-1;
            float3 coverN=float3(q,sqrt(saturate(1-dot(q,q))));
            n=normalize(lerp(n,coverN,coverage));
            ca.rgb=lerp(ca.rgb,coverRGB,coverage);
            na.z=lerp(na.z,1,coverage);
            na.w=lerp(na.w,saturate((coverA.w-.045)/.955),coverage);
        }
    }
#ifdef HD2_SNOW
    if (snowCover)
    {
        // 0d646381 PS 3 selects two independently rotated PNRB samples.
        float f=saturate(4*(coverA.a-coverB.a+3*t-1));
        float2 q=lerp(mul(ma,2*coverA.rg-1),mul(mb,2*coverB.rg-1),f);
        float3 snowN=normalize(float3(q,sqrt(abs(1-dot(q,q)))));
        coverage*=1-melt;
        snowFraction=coverage;
        n=normalize(lerp(n,snowN,coverage));
        float3 snowRGB=saturate(GroundSnowBase*lerp(coverA.b,coverB.b,f)+shine*GroundGlintParams.z);
        ca.rgb=lerp(ca.rgb,snowRGB,coverage);
        ca.rgb=lerp(ca.rgb,saturate(coverage*GroundFuzz),coverage*(1-saturate(dot(n,toEye))));
        na.z=lerp(na.z,1,coverage);
        na.w=lerp(na.w,max(.2,saturate(GroundSurface.x+sparkle.z*GroundSurface.y-shine)),coverage);
    }
    if (isSnow)
    {
        float3 direct = saturate(ca.rgb + shine*GroundGlintParams.z);
        ca.rgb = lerp(GroundFuzz,direct,saturate(dot(n,toEye)));
        na.w = max(.2,saturate(GroundSurface.x + sparkle.z*GroundSurface.y - shine));
        snowFraction=coverage=1;
    }
    GroundSpec = lerp(GroundSpec,lerp(.5,saturate(GroundSurface.z),snowFraction),alpha);
#endif
    debugCover=lerp(debugCover,coverage,alpha);
    color = lerp(color,ca.rgb,alpha);
    normal = lerp(normal,n,alpha);
    surface = lerp(surface,na.zw,alpha);
}
#undef Fetch
#undef GroundSample
GroundAO = surface.x;
GroundRough = .045 + .955*saturate(surface.y);
#ifdef HD2_ICE_PREVIEW
float iceWeight=0;
float3 iceRGB=0;
float4 iceNAR=0;
HD2_ICE_SAMPLES
float baseWeight=saturate(1-iceWeight);
color=baseWeight*color+iceRGB;
normal.xy=baseWeight*normal.xy+2*iceNAR.xy-iceWeight;
normal.z=lerp(normal.z,sqrt(saturate(1-dot(normal.xy,normal.xy))),saturate(iceWeight));
GroundAO=baseWeight*GroundAO+iceNAR.z;
GroundRough=baseWeight*GroundRough+iceNAR.w;
debugCover*=baseWeight;
#ifdef HD2_SNOW
GroundSpec=lerp(.5,GroundSpec,baseWeight);
#endif
#endif
// The source stores wetness for deferred lighting. In UE approximate its
// specular response only where a measured input is available.
GroundRough=lerp(GroundRough,min(GroundRough,.20),saturate(wetness));
GroundRough=lerp(GroundRough,.045,saturate(puddles));
GroundNormal = normalize(lerp(normal,float3(0,0,1),saturate(puddles)));
#undef HD2_SNOW
if (WXDebug>.5) return WXDebug<1.5 ? debugCover.xxx : float3(0,0,0);
return color;
)SHADER");
    if (Snow) Expr->Code = FString(TEXT("#define HD2_SNOW 1\n")) + Expr->Code;
    if (!IceSamples.IsEmpty()) Expr->Code = FString(TEXT("#define HD2_ICE_PREVIEW 1\n")) + Expr->Code;
    Expr->Code.ReplaceInline(TEXT("HD2_ICE_SAMPLES"),*IceSamples);
    const FString GridSize = FString::Printf(TEXT("float2(%d,%d)"),
        Data->GetIntegerField(TEXT("width"))-1,Data->GetIntegerField(TEXT("height"))-1);
    Expr->Code.ReplaceInline(TEXT("HD2_GRID_DIMS"),*GridSize);
    if (!SurfaceCases.IsEmpty()) SurfaceCases = TEXT("switch(id){\n") + SurfaceCases + TEXT("default:break;}");
    Expr->Code.ReplaceInline(TEXT("HD2_SURFACE_CASES"),*SurfaceCases);
    Expr->Code.ReplaceInline(TEXT("HD2_DYNAMIC_MASKS"),*Dynamic);
    Expr->Code.ReplaceInline(TEXT("HD2_CANDIDATES"),*Candidates);
    Expr->Code.ReplaceInline(TEXT("HD2_CASES"),*Cases);
    if (!GradeCases.IsEmpty()) GradeCases = TEXT("switch(id){\n") + GradeCases + TEXT("default:break;}");
    Expr->Code.ReplaceInline(TEXT("HD2_GRADES"),*GradeCases);
    auto* Ed = M->GetEditorOnlyData();
    Ed->BaseColor.Connect(0,Expr);
    Ed->Normal.Connect(1,Expr);
    Ed->AmbientOcclusion.Connect(2,Expr);
    Ed->Roughness.Connect(3,Expr);
    if (Snow) Ed->Specular.Connect(4,Expr);
    return true;
}
