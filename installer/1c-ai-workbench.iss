#define AppName "1C AI Workbench"
#define AppIdValue GetEnv("APP_ID")
#if AppIdValue == ""
  #define AppIdValue "8F3E09B8-5D2F-4B98-8EA4-1C0A1F0B1C01"
#endif
#define AppVersion GetEnv("APP_VERSION")
#if AppVersion == ""
  #define AppVersion "0.1.0"
#endif
#define AppVersionNumeric GetEnv("APP_VERSION_NUMERIC")
#if AppVersionNumeric == ""
  #define AppVersionNumeric "0.1.0.0"
#endif
#define SourceRoot GetEnv("WORKBENCH_ROOT")
#if SourceRoot == ""
  #define SourceRoot ".."
#endif
#define OutputRoot GetEnv("INSTALLER_OUTPUT_DIR")
#if OutputRoot == ""
  #define OutputRoot "..\dist\installer"
#endif
#define OfflineWheelhouse GetEnv("OFFLINE_WHEELHOUSE")
#define OfflineWheelhouseGeneration GetEnv("OFFLINE_WHEELHOUSE_GENERATION")
#define OfflinePayloadLockSHA256 GetEnv("OFFLINE_PAYLOAD_LOCK_SHA256")
#define OfflinePayloadRequest GetEnv("OFFLINE_PAYLOAD_REQUEST")
#define ReleaseEvidenceDir GetEnv("RELEASE_EVIDENCE_DIR")
#if OfflinePayloadRequest == ""
  #error "Use scripts/19_build_windows_installer.ps1 to build the verified payload request."
#endif
#if OfflineWheelhouse != "" && OfflineWheelhouseGeneration == ""
  #error "Verified offline wheelhouse generation required."
#endif

[Setup]
AppId={{{#AppIdValue}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=1C AI Workbench
DefaultDirName={localappdata}\1c-ai-workbench
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
OutputDir={#OutputRoot}
OutputBaseFilename=1c-ai-workbench-setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
AllowNetworkDrive=no
AllowUNCPath=no
SetupLogging=yes
UninstallDisplayName={#AppName}
VersionInfoVersion={#AppVersionNumeric}
VersionInfoCompany=1C AI Workbench
VersionInfoDescription=Local read-only AI workbench for 1C configuration analysis
VersionInfoProductName={#AppName}

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#SourceRoot}\.gitignore"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\AI_RULES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\AUTHORS.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\CHANGELOG.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\CODE_OF_CONDUCT.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\NOTICE"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\opencode.jsonc"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\requirements.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\requirements-production.in"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\requirements-production.lock"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\SECURITY.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\START_HERE.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\START_HERE.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceRoot}\installer\1c-ai-workbench.iss"; DestDir: "{app}\installer"; Flags: ignoreversion
Source: "{#SourceRoot}\configs\*"; DestDir: "{app}\configs"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".git,.env,.env.*,*.env,*.db,*.sqlite,*.sqlite3,__pycache__,*.pyc,*.log,tmp_*,dist,generated,logs,.opencode,.qoder,.codegraph,.agents,.claude"
Source: "{#SourceRoot}\demo-answers\*"; DestDir: "{app}\demo-answers"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".git,.env,.env.*,*.env,*.db,*.sqlite,*.sqlite3,__pycache__,*.pyc,*.log,tmp_*,dist,generated,logs"
Source: "{#SourceRoot}\demo-questions\*"; DestDir: "{app}\demo-questions"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".git,.env,.env.*,*.env,*.db,*.sqlite,*.sqlite3,__pycache__,*.pyc,*.log,tmp_*,dist,generated,logs"
Source: "{#SourceRoot}\demo-showcase\*"; DestDir: "{app}\demo-showcase"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".git,.env,.env.*,*.env,*.db,*.sqlite,*.sqlite3,__pycache__,*.pyc,*.log,tmp_*,dist,generated,logs"
Source: "{#SourceRoot}\prototypes\workbench-desktop\index.html"; DestDir: "{app}\prototypes\workbench-desktop"; Flags: ignoreversion
Source: "{#SourceRoot}\prototypes\workbench-desktop\review.html"; DestDir: "{app}\prototypes\workbench-desktop"; Flags: ignoreversion
Source: "{#SourceRoot}\prototypes\workbench-desktop\shell-theme.css"; DestDir: "{app}\prototypes\workbench-desktop"; Flags: ignoreversion
Source: "{#SourceRoot}\prototypes\workbench-desktop\shell-theme.js"; DestDir: "{app}\prototypes\workbench-desktop"; Flags: ignoreversion
Source: "{#SourceRoot}\prototypes\workbench-desktop\review.css"; DestDir: "{app}\prototypes\workbench-desktop"; Flags: ignoreversion
Source: "{#SourceRoot}\prototypes\workbench-desktop\review-core.js"; DestDir: "{app}\prototypes\workbench-desktop"; Flags: ignoreversion
Source: "{#SourceRoot}\prototypes\workbench-desktop\decision-core.js"; DestDir: "{app}\prototypes\workbench-desktop"; Flags: ignoreversion
Source: "{#SourceRoot}\prototypes\workbench-desktop\review.js"; DestDir: "{app}\prototypes\workbench-desktop"; Flags: ignoreversion
Source: "{#SourceRoot}\docs\*"; DestDir: "{app}\docs"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".git,.env,.env.*,*.env,*.db,*.sqlite,*.sqlite3,__pycache__,*.pyc,*.log,*.log.err,tmp_*,dist,generated,logs"
Source: "{#SourceRoot}\prompts\*"; DestDir: "{app}\prompts"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".git,.env,.env.*,*.env,*.db,*.sqlite,*.sqlite3,__pycache__,*.pyc,*.log,tmp_*,dist,generated,logs"
Source: "{#SourceRoot}\rules\*"; DestDir: "{app}\rules"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".git,.env,.env.*,*.env,*.db,*.sqlite,*.sqlite3,__pycache__,*.pyc,*.log,tmp_*,dist,generated,logs"
Source: "{#SourceRoot}\scripts\*"; DestDir: "{app}\scripts"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".git,.env,.env.*,*.env,*.db,*.sqlite,*.sqlite3,__pycache__,*.pyc,*.log,tmp_*,dist,generated,logs,test_*.ps1"
Source: "{#SourceRoot}\tools\cc-1c-skills\LICENSE"; DestDir: "{app}\tools\cc-1c-skills"; Flags: ignoreversion
Source: "{#SourceRoot}\tools\code-index-mcp\LICENSE"; DestDir: "{app}\tools\code-index-mcp"; Flags: ignoreversion
Source: "{#SourceRoot}\tools\code-index-mcp\target\release\bsl-indexer.exe"; DestDir: "{app}\tools\code-index-mcp\target\release"; Flags: ignoreversion
Source: "{#SourceRoot}\tools\ibcmd-bridge\*"; DestDir: "{app}\tools\ibcmd-bridge"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".git,.env,*.env,*.db,__pycache__,*.pyc,*.log,tmp_*,.venv"
Source: "{#SourceRoot}\tools\prompt-gallery\*"; DestDir: "{app}\tools\prompt-gallery"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".git,.env,*.env,*.db,__pycache__,*.pyc,*.log,tmp_*,.venv"
Source: "{#SourceRoot}\tools\help-index-mcp\*"; DestDir: "{app}\tools\help-index-mcp"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".git,.env,*.env,*.db,__pycache__,*.pyc,*.log,tmp_*,.venv"
Source: "{#SourceRoot}\tools\skills-bridge\*"; DestDir: "{app}\tools\skills-bridge"; Flags: recursesubdirs createallsubdirs ignoreversion; Excludes: ".git,.env,*.env,*.db,__pycache__,*.pyc,*.log,tmp_*,.venv"
Source: "{#SourceRoot}\tools\cc-1c-skills\.claude\skills\cf-info\*"; DestDir: "{app}\tools\cc-1c-skills\.claude\skills\cf-info"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#SourceRoot}\tools\cc-1c-skills\.claude\skills\cfe-diff\*"; DestDir: "{app}\tools\cc-1c-skills\.claude\skills\cfe-diff"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#SourceRoot}\tools\cc-1c-skills\.claude\skills\form-validate\*"; DestDir: "{app}\tools\cc-1c-skills\.claude\skills\form-validate"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#SourceRoot}\tools\cc-1c-skills\.claude\skills\meta-validate\*"; DestDir: "{app}\tools\cc-1c-skills\.claude\skills\meta-validate"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#SourceRoot}\tools\cc-1c-skills\.claude\skills\mxl-info\*"; DestDir: "{app}\tools\cc-1c-skills\.claude\skills\mxl-info"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#SourceRoot}\tools\cc-1c-skills\.claude\skills\subsystem-info\*"; DestDir: "{app}\tools\cc-1c-skills\.claude\skills\subsystem-info"; Flags: recursesubdirs createallsubdirs ignoreversion
#if ReleaseEvidenceDir != ""
Source: "{#ReleaseEvidenceDir}\THIRD_PARTY_RUST.json"; DestDir: "{app}\release-evidence"; Flags: ignoreversion
Source: "{#ReleaseEvidenceDir}\THIRD_PARTY_RUST.txt"; DestDir: "{app}\release-evidence"; Flags: ignoreversion
Source: "{#ReleaseEvidenceDir}\RELEASE_SBOM.cdx.json"; DestDir: "{app}\release-evidence"; Flags: ignoreversion
Source: "{#ReleaseEvidenceDir}\RELEASE_SBOM.cdx.json.sha256"; DestDir: "{app}\release-evidence"; Flags: ignoreversion
#endif
#if OfflineWheelhouse != ""
; The generation dir is content-addressed by SHA256 of the manifest, which
; binds the lock via metadata. Never overlay different generations.
Source: "{#SourceRoot}\requirements-production.lock"; DestDir: "{app}\offline-payloads\{#OfflineWheelhouseGeneration}"; Flags: onlyifdoesntexist uninsneveruninstall; Check: ShouldStageOfflineGeneration
Source: "{#OfflineWheelhouse}\*"; DestDir: "{app}\offline-payloads\{#OfflineWheelhouseGeneration}\wheelhouse"; Flags: onlyifdoesntexist uninsneveruninstall; Check: ShouldStageOfflineGeneration
#endif
; This is a pending installer selection, not the committed active runtime.
Source: "{#OfflinePayloadRequest}"; DestDir: "{app}"; DestName: "offline-payload-request.json"; Flags: ignoreversion

[Dirs]
Name: "{app}\generated"; Permissions: users-modify
Name: "{app}\logs"; Permissions: users-modify

[Registry]
Root: HKCU; Subkey: "Software\1C AI Workbench\Installations\{#AppIdValue}"; ValueType: string; ValueName: "InstallerVersion"; ValueData: "{#AppVersionNumeric}"; Flags: uninsdeletekey

[Icons]
; Default links open only a folder (no editor or document association required).
; Keep link names stable across upgrades. The optional PowerShell menu
; respects the machine's existing execution/application-control policy.
Name: "{group}\1C AI Workbench"; Filename: "{app}"; WorkingDir: "{app}"; Comment: "Open the installed folder. Read START_HERE.md."
Name: "{group}\PowerShell menu (approved policy only)"; Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -File ""{app}\START_HERE.ps1"" -WorkbenchRoot ""{app}"""; WorkingDir: "{app}"
Name: "{group}\Open Workbench Folder"; Filename: "{app}"
Name: "{group}\Uninstall 1C AI Workbench"; Filename: "{uninstallexe}"
Name: "{autodesktop}\1C AI Workbench"; Filename: "{app}"; WorkingDir: "{app}"; Comment: "Open the installed folder. Read START_HERE.md."; Tasks: desktopicon

[Run]
Filename: "{app}"; Verb: "open"; Description: "Open the installed folder (guide: START_HERE.md)"; Flags: postinstall shellexec skipifsilent unchecked

[UninstallDelete]
; Runtime caches are reproducible and safe to delete. User-created indexes,
; reports and logs under generated/logs are deliberately preserved.
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\tools\skills-bridge\__pycache__"
Type: filesandordirs; Name: "{app}\tools\ibcmd-bridge\__pycache__"
Type: filesandordirs; Name: "{app}\tools\prompt-gallery\__pycache__"
Type: filesandordirs; Name: "{app}\tools\help-index-mcp\__pycache__"

[Code]
var
  GenerationDecisionReady, StageOfflineGeneration: Boolean;

function HasUnsafePathEntry(const Path: String; ExpectDirectory: Boolean): Boolean;
var
  Item: TFindRec;
begin
  Result := False;
  if FindFirst(Path, Item) then
  begin
    try
      Result := ((Item.Attributes and FILE_ATTRIBUTE_REPARSE_POINT) <> 0) or
        (((Item.Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0) <> ExpectDirectory);
    finally
      FindClose(Item);
    end;
  end
  else
    Result := FileExists(Path) or DirExists(Path);
end;

function ShouldStageOfflineGeneration(): Boolean;
begin
  { Check can be called during size estimation before PrepareToInstall. }
  if GenerationDecisionReady then
    Result := StageOfflineGeneration
  else
    Result := not DirExists(ExpandConstant('{app}\offline-payloads\{#OfflineWheelhouseGeneration}'));
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  AppPath, ParentPath, PayloadRoot, GenerationRoot, ManifestPath, LockPath: String;
begin
  Result := '';
  GenerationDecisionReady := False;
  AppPath := ExpandConstant('{app}');
  ParentPath := AppPath;
  { Walk existing local path ancestors; avoid following static junctions. }
  while Length(ParentPath) > 3 do
  begin
    if HasUnsafePathEntry(ParentPath, True) then
    begin
      Result := 'Unsafe installation path. Choose a private ordinary local directory.';
      exit;
    end;
    ParentPath := ExtractFileDir(ParentPath);
  end;
  if FileExists(AppPath + '\.setup-runtime.pending.json') or
     DirExists(AppPath + '\.setup-runtime.pending.json') or
     HasUnsafePathEntry(AppPath + '\.setup-runtime.pending.json', False) then
  begin
    Result := 'Unfinished runtime transaction; resolve recovery before upgrading.';
    exit;
  end;
  if HasUnsafePathEntry(AppPath + '\offline-payload-request.json', False) then
  begin
    Result := 'Unsafe offline payload request path.';
    exit;
  end;
  StageOfflineGeneration := False;
#if OfflineWheelhouse != ""
  PayloadRoot := AppPath + '\offline-payloads';
  GenerationRoot := PayloadRoot + '\{#OfflineWheelhouseGeneration}';
  if HasUnsafePathEntry(PayloadRoot, True) or HasUnsafePathEntry(GenerationRoot, True) then
  begin
    Result := 'Unsafe offline payload generation path.';
    exit;
  end;
  StageOfflineGeneration := not DirExists(GenerationRoot);
  if not StageOfflineGeneration then
  begin
    { Reuse only a generation whose manifest and local lock identify it. Do
      not copy any files into an already existing generation. Setup checks
      the complete file set and individual wheel hashes before using it. }
    ManifestPath := GenerationRoot + '\wheelhouse\SHA256SUMS.txt';
    LockPath := GenerationRoot + '\requirements-production.lock';
    if HasUnsafePathEntry(GenerationRoot + '\wheelhouse', True) or
       HasUnsafePathEntry(ManifestPath, False) or HasUnsafePathEntry(LockPath, False) or
       not FileExists(ManifestPath) or not FileExists(LockPath) then
    begin
      Result := 'Existing offline generation is incomplete or unsafe. Preserve it for diagnosis; installer will not overwrite it.';
      exit;
    end;
    try
      if (CompareText(GetSHA256OfFile(ManifestPath), '{#OfflineWheelhouseGeneration}') <> 0) or
         (CompareText(GetSHA256OfFile(LockPath), '{#OfflinePayloadLockSHA256}') <> 0) then
      begin
        Result := 'Existing offline generation has invalid identity. Installer will not overwrite it.';
        exit;
      end;
    except
      Result := 'Cannot verify existing offline generation. Installer will not overwrite it.';
      exit;
    end;
    Log('Retaining existing offline generation; setup will verify all wheel bytes.');
  end;
#endif
  GenerationDecisionReady := True;
end;

function InitializeSetup(): Boolean;
var
  InstalledVersionText: String;
  InstalledVersion: Int64;
  CandidateVersion: Int64;
  VersionKey: String;
begin
  Result := True;
  VersionKey := 'Software\1C AI Workbench\Installations\{#AppIdValue}';
  if RegQueryStringValue(HKCU, VersionKey, 'InstallerVersion', InstalledVersionText) and
     StrToVersion(InstalledVersionText, InstalledVersion) and
     StrToVersion('{#AppVersionNumeric}', CandidateVersion) and
     (ComparePackedVersion(CandidateVersion, InstalledVersion) < 0) and
     (ExpandConstant('{param:ALLOWDOWNGRADE|0}') <> '1') then
  begin
    SuppressibleMsgBox(
      'A newer 1C AI Workbench version is already installed. ' +
      'Downgrade is blocked to protect the managed runtime. ' +
      'Use /ALLOWDOWNGRADE=1 only for an approved rollback.',
      mbError,
      MB_OK,
      IDOK
    );
    Result := False;
  end;
end;
