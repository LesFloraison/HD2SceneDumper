using UnrealBuildTool;
public class SceneDumperEditorTarget : TargetRules
{
    public SceneDumperEditorTarget(TargetInfo Target) : base(Target)
    {
        Type = TargetType.Editor;
        DefaultBuildSettings = BuildSettingsVersion.V5;
        IncludeOrderVersion = EngineIncludeOrderVersion.Unreal5_6;
        ExtraModuleNames.Add("SceneDumper");
    }
}
