// Terrain shader resources are grouped by semantic and pixel dimensions.
// Each group uses one SRV even if the mission references all 31 slots.
struct FGroundArrays
{
    struct FSlice
    {
        int32 Group, Index;
    };
    TArray<UTexture2DArray*> Textures;
    TMap<FString,FSlice> Slices;

    static FString Key(const FString& Field, const FString& File)
    {
        return Field + TEXT(":") + File;
    }

    static FString Name(int32 Group)
    {
        return FString::Printf(TEXT("GroundArray%d"),Group);
    }

    // Build from the original PNGs, or independently read them back and
    // compare against the source data of the saved, bound material arrays.
    bool Load(const FJson& Ground, const FString& Folder,
              const TMap<FString,UTexture2DArray*>* Saved=nullptr)
    {
        const TArray<TSharedPtr<FJsonValue>>* Groups;
        if (!Ground->TryGetArrayField(TEXT("arrays"),Groups)) return !Saved || Saved->IsEmpty();
        if (Saved && Saved->Num()!=Groups->Num()) return false;
        for (const auto& Entry : *Groups)
        {
            const auto& Group = Entry->AsObject();
            const FString Field = Group->GetStringField(TEXT("field"));
            const bool bColor = Field==TEXT("albedo");
            if (!bColor && Field!=TEXT("nar") && Field!=TEXT("displacement")) return false;
            const int32 W = Group->GetIntegerField(TEXT("width"));
            const int32 H = Group->GetIntegerField(TEXT("height"));
            const auto& Files = Group->GetArrayField(TEXT("files"));
            if (Files.IsEmpty() || Files.Num()>32 || W<1 || W>8192 || H<1 || H>8192) return false;
            const int32 Id = Textures.Num();
            const FString Asset = TEXT("TA_") + Name(Id);
            const int64 Stride = int64(W)*H*4;
            TArray64<uint8> Data;
            UTexture2DArray* Tex = nullptr;
            if (Saved)
            {
                Tex = Saved->FindRef(Asset);
                if (!Tex || Tex->SRGB!=bColor || Tex->Source.GetSizeX()!=W || Tex->Source.GetSizeY()!=H
                    || Tex->Source.GetNumSlices()!=Files.Num() || Tex->Source.GetFormat()!=TSF_BGRA8
                    || !Tex->Source.GetMipData(Data,0) || Data.Num()!=Stride*Files.Num()) return false;
            }
            else Data.SetNumUninitialized(Stride*Files.Num());

            for (int32 i=0;i<Files.Num();++i)
            {
                const FString Path = Files[i]->AsString();
                const FString Ref = Key(Field,Path);
                FImage Image;
                if (Slices.Contains(Ref) || !FImageUtils::LoadImage(*Path,Image)
                    || Image.SizeX!=W || Image.SizeY!=H) return false;
                Image.ChangeFormat(ERawImageFormat::BGRA8,Image.GammaSpace);
                if (Image.RawData.Num()!=Stride) return false;
                uint8* Dest = Data.GetData()+i*Stride;
                if (!Saved) FMemory::Memcpy(Dest,Image.RawData.GetData(),Stride);
                else if (FMemory::Memcmp(Dest,Image.RawData.GetData(),Stride)) return false;
                Slices.Add(Ref,FSlice{Id,i});
            }
            if (!Saved)
            {
                Tex = NewAsset<UTexture2DArray>(Folder / TEXT("Textures"),Asset);
                Tex->SRGB = bColor;
                Tex->CompressionSettings = bColor ? TC_Default : TC_Masks;
                Tex->bSourceGeneratedFromSourceTexturesArray = false;
                Tex->Source.Init(W,H,Files.Num(),1,TSF_BGRA8,Data.GetData());
                Tex->PostEditChange();
                if (!Save(Tex)) return false;
            }
            Textures.Add(Tex);
        }
        return true;
    }

    // Regular blend fallback for incomplete or unconfirmed projector sets.
    UMaterialExpressionTextureSample* Sample(UMaterial* M, const FString& Field,
        const FString& File, UMaterialExpression* UV, int32 Y) const
    {
        const FSlice* Ref = Slices.Find(Key(Field,File));
        if (!Ref) return nullptr;
        auto* Coord = Node<UMaterialExpressionAppendVector>(M,-930,Y);
        auto* Index = Node<UMaterialExpressionConstant>(M,-1100,Y+80);
        Index->R = Ref->Index;
        Coord->A.Connect(0,UV);
        Coord->B.Connect(0,Index);
        auto* Map = Node<UMaterialExpressionTextureSample>(M,-745,Y);
        Map->Texture = Textures[Ref->Group];
        Map->SamplerType = Field==TEXT("albedo") ? SAMPLERTYPE_Color : SAMPLERTYPE_Masks;
        Map->SamplerSource = SSM_Wrap_WorldGroupSettings;
        Map->Coordinates.Connect(0,Coord);
        return Map;
    }
};
