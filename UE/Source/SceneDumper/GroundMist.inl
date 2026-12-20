// Linear HDR before DOF. Preserve the lighting height grid (t6) and optional
// fog volumes (t4/t5) inside the editor project, including after moving it.
struct FMistMap
{
    FString Name;
    int32 W, H;
    bool bHeight;
    TArray64<uint8> Bytes;

    bool Read(const FJson& Data, const TCHAR* Field, const TCHAR* TextureName, bool IsHeight=false)
    {
        Name = TextureName;
        bHeight = IsHeight;
        W = Data->GetIntegerField(TEXT("width"));
        H = Data->GetIntegerField(TEXT("height"));
        if (W<2 || W>8192 || H<2 || H>8192 ||
            !FFileHelper::LoadFileToArray(Bytes,*Data->GetStringField(Field)) ||
            Bytes.Num()!=W*H*(bHeight ? 2 : 4)) return false;
        // Prepared RGBA8 -> Unreal's BGRA8 source layout.
        if (!bHeight)
            for (int64 i=0;i<Bytes.Num();i+=4) Swap(Bytes[i],Bytes[i+2]);
        return true;
    }

    ETextureSourceFormat Format() const { return bHeight ? TSF_G16 : TSF_BGRA8; }
    TextureCompressionSettings Compression() const { return bHeight ? TC_Grayscale : TC_VectorDisplacementmap; }

    bool Check(const FString& Folder, UMaterialExpression* Value) const
    {
        const auto* Map = Cast<UMaterialExpressionTextureObject>(Value);
        auto* Tex = Map ? Cast<UTexture2D>(Map->Texture) : nullptr;
        TArray64<uint8> Actual;
        return Tex && Tex->GetPackage()->GetName()==(Folder/TEXT("Textures")/Name) &&
            !Tex->SRGB && Tex->Source.GetFormat()==Format() && Tex->CompressionSettings==Compression() &&
            Tex->Source.GetSizeX()==W && Tex->Source.GetSizeY()==H &&
            Tex->Source.GetMipData(Actual,0) && Actual==Bytes;
    }

    UMaterialExpression* Create(UMaterial* Material, const FString& Folder, int Y) const
    {
        auto* Texture = NewAsset<UTexture2D>(Folder/TEXT("Textures"),Name);
        Texture->Source.Init(W,H,1,1,Format(),Bytes.GetData());
        Texture->CompressionSettings = Compression();
        Texture->SRGB = false;
        Texture->MipGenSettings = TMGS_NoMipmaps;
        Texture->AddressX = Texture->AddressY = TA_Clamp;
        Texture->Filter = TF_Bilinear;
        Texture->NeverStream = true;
        Texture->PostEditChange();
        if (!Save(Texture)) return nullptr;
        auto* Map = Node<UMaterialExpressionTextureObject>(Material,-910,Y);
        Map->Texture = Texture;
        Map->SamplerType = bHeight ? SAMPLERTYPE_LinearGrayscale : SAMPLERTYPE_LinearColor;
        return Map;
    }
};

static bool GroundMist(UWorld* World, const FJson& Data, bool bVerify)
{
    const FJson *Fog, *Ground, *Profile, *Zone;
    if (!Data->TryGetObjectField(TEXT("fog"),Fog) ||
        !(*Fog)->TryGetObjectField(TEXT("ground_mist"),Profile)) return true;
    TActorIterator<APostProcessVolume> Volume(World);
    if (!Volume || !Data->TryGetObjectField(TEXT("terrain"),Ground)) return false;
    FMistMap Heights, Colors, Params;
    if (!Heights.Read(*Ground,TEXT("height_file"),TEXT("T_MissionFogHeights"),true)) return false;
    const bool bZone = (*Profile)->TryGetObjectField(TEXT("volume"),Zone);
    if (bZone && (!Colors.Read(*Zone,TEXT("color_file"),TEXT("T_MissionFogColors")) ||
                  !Params.Read(*Zone,TEXT("parameters_file"),TEXT("T_MissionFogParameters")))) return false;
    const FString Folder = Data->GetStringField(TEXT("folder"));
    const FString MaterialName = TEXT("M_MissionGroundMist");
    const FLinearColor Response((*Profile)->GetNumberField(TEXT("height_m")),
        (*Profile)->GetNumberField(TEXT("curve")), (*Profile)->GetNumberField(TEXT("density_per_m")));
    const FLinearColor Radiance = LinearRGB(*Profile,TEXT("radiance"));
    const FLinearColor Sampling(1.f/Heights.W,1.f/Heights.H,(*Profile)->GetNumberField(TEXT("noise_weight")));
    const FLinearColor VolumeLight = bZone ? LinearRGB(*Zone,TEXT("light_rgb")) : FLinearColor::Black;
    auto& List = Volume->Settings.WeightedBlendables.Array;
    if (bVerify)
    {
        for (const auto& Entry : List)
        {
            auto* Mat = Cast<UMaterial>(Entry.Object);
            if (!Mat || Mat->GetPackage()->GetName()!=(Folder/TEXT("Materials")/MaterialName)) continue;
            if (Entry.Weight!=1.f || Mat->MaterialDomain!=MD_PostProcess ||
                Mat->BlendableLocation!=BL_SceneColorBeforeDOF) return false;
            auto* Expr = Cast<UMaterialExpressionCustom>(Mat->GetEditorOnlyData()->EmissiveColor.Expression);
            if (!Expr || Expr->Inputs.Num()!=(bZone ? 10 : 7)) return false;
            auto Check = [&](int32 Index,const FLinearColor& Value)
            {
                auto* V = Cast<UMaterialExpressionConstant3Vector>(Expr->Inputs[Index].Input.Expression);
                return V && V->Constant.Equals(Value,1.e-6f);
            };
            if (!Heights.Check(Folder,Expr->Inputs[3].Input.Expression) ||
                !Check(4,Response) || !Check(5,Radiance) || !Check(6,Sampling)) return false;
            if (bZone && (!Colors.Check(Folder,Expr->Inputs[7].Input.Expression) ||
                          !Params.Check(Folder,Expr->Inputs[8].Input.Expression) ||
                          !Check(9,VolumeLight))) return false;
            UE_LOG(LogSceneDumper,Display,TEXT("Verified terrain-following fog, R16 heights and %d volume maps"),bZone?2:0);
            return true;
        }
        return false;
    }
    auto* M = NewAsset<UMaterial>(Folder/TEXT("Materials"),MaterialName);
    M->MaterialDomain = MD_PostProcess;
    M->BlendableLocation = BL_SceneColorBeforeDOF;
    auto* Expr = Node<UMaterialExpressionCustom>(M,-390,0);
    Expr->Description = TEXT("Terrain-following mission fog");
    Expr->OutputType = CMOT_Float3;
    Expr->Inputs.Reset();
    auto Add = [&](const TCHAR* Name,UMaterialExpression* Value)
    {
        if (!Value) return false;
        auto& In = Expr->Inputs.AddDefaulted_GetRef();
        In.InputName = Name;
        In.Input.Connect(0,Value);
        return true;
    };
    auto* Scene = Node<UMaterialExpressionSceneTexture>(M,-910,-500);
    Scene->SceneTextureId = PPI_PostProcessInput0;
    Add(TEXT("LitScene"),Scene);
    Add(TEXT("SurfaceCm"),Node<UMaterialExpressionWorldPosition>(M,-910,-290));
    Add(TEXT("EyeCm"),Node<UMaterialExpressionCameraPositionWS>(M,-910,-100));
    if (!Add(TEXT("Heights"),Heights.Create(M,Folder,90))) return false;
    auto Vector = [&](const TCHAR* Name,FLinearColor Value,int Y)
    {
        auto* V = Node<UMaterialExpressionConstant3Vector>(M,-910,Y);
        V->Constant = Value;
        Add(Name,V);
    };
    Vector(TEXT("Falloff"),Response,370);
    Vector(TEXT("LightRGB"),Radiance,590);
    Vector(TEXT("GridStep"),Sampling,810);
    if (bZone)
    {
        if (!Add(TEXT("VolumeColor"),Colors.Create(M,Folder,1030)) ||
            !Add(TEXT("VolumeParams"),Params.Create(M,Folder,1310))) return false;
        Vector(TEXT("VolumeLight"),VolumeLight,1590);
    }
    Expr->Code = TEXT(R"FOG(
// volumetric_fog_calculate (693305af922bbc1f), cb6[0:1]. UE Y already
// points towards increasing rows. Only t6 samples include grid endpoints.
float3 delta = (SurfaceCm - EyeCm)*0.01;
float distanceM = length(delta);
float3 dir = delta/max(distanceM,0.001);
float3 eye = EyeCm*0.01;
float limit = min(200.0,distanceM);
float transmission = 1.0;
float3 inscatter = 0.0;
const int steps = 32;
float dt = limit/steps;
[loop] for (int i=0; i<steps; ++i)
{
    float t = (i+0.5)*dt;
    float3 p = eye + dir*t;
    if (any(abs(p.xy)>1024.0)) continue;
    float2 uv = p.xy*(1.0-GridStep.xy)/2048.0+0.5;
    float ground = Texture2DSampleLevel(Heights,HeightsSampler,uv,0).r*1000.0-500.0;
    float z = p.z-ground;
    if (z < -6.0) continue;
    float optical = pow(1.0-saturate(z/max(Falloff.x,0.001)),max(0.1,Falloff.y));
    float fade = saturate(t*0.33)*saturate(2.0-t*0.01);
    float density = optical*fade*(1.0-0.5*abs(dir.z))*Falloff.z*GridStep.z;
    float3 radiance = LightRGB;
)FOG");
    if (bZone) Expr->Code += TEXT(R"FOG(
    float2 vuv = p.xy/2048.0+0.5;
    float4 volume = Texture2DSampleLevel(VolumeColor,VolumeColorSampler,vuv,0);
    float2 shape = Texture2DSampleLevel(VolumeParams,VolumeParamsSampler,vuv,0).rg;
    float height = 40.0*shape.r;
    float weight = height>0.001 ? pow(1.0001-saturate(z/max(height,0.001)),max(0.001,6.0*shape.g)) : 0.0;
    float localDensity = weight * volume.a*volume.a/6.0;
    density += localDensity;
    radiance = lerp(radiance,volume.rgb*VolumeLight,localDensity/max(density,1.e-7));
)FOG");
    Expr->Code += TEXT(R"FOG(
    float depth = density*dt*sqrt(1.0001-saturate(t*0.01-1.0));
    float atten = exp(-depth);
    inscatter += transmission*(1.0-atten)*radiance;
    transmission *= atten;
}
return inscatter + transmission*LitScene.rgb;
)FOG");
    M->GetEditorOnlyData()->EmissiveColor.Connect(0,Expr);
    M->PostEditChange();
    if (!Save(M)) return false;
    List.Emplace(1.f,M);
    return true;
}
