using UnrealBuildTool;
public class SceneDumper : ModuleRules
{
    public SceneDumper(ReadOnlyTargetRules Target) : base(Target)
    {
        PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
        PrivateDependencyModuleNames.AddRange(new string[] {
            "Core", "CoreUObject", "Engine", "Json", "UnrealEd", "Landscape", "MeshDescription",
            "StaticMeshDescription", "AssetRegistry", "MaterialEditor", "ImageCore", "RenderCore", "Foliage"
        });
    }
}

