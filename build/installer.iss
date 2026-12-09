; Inno Setup 6 Script for PDF Smart Utility – Offline Desktop Edition
; Produces: dist\PDFSmartUtility_Setup.exe
; Note: This installer is UNSIGNED unless signed with a code-signing certificate.

#define MyAppName "PDF Smart Utility – Offline Desktop Edition"
#define MyAppShortName "PDF Smart Utility"
#ifndef MyAppVersion
#define MyAppVersion "1.0.0"
#endif
#define MyAppPublisher "Samiran Bordoloi — Panchayat and Rural Development"
#define MyAppExeName "PDFSmartUtility.exe"

[Setup]
AppId={{7B6F5C4E-8F21-4E53-9B0D-6C2A8E4D91A2}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppShortName}
DefaultGroupName={#MyAppShortName}
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=PDFSmartUtility_Setup
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
WizardImageFile=..\src\pdf_smart_utility\assets\installer_sidebar.bmp
WizardSmallImageFile=..\src\pdf_smart_utility\assets\installer_header.bmp
WizardImageStretch=no
DisableWelcomePage=no
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=..\src\pdf_smart_utility\assets\app_icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
WelcomeLabel1=Welcome to PDF Smart Utility
WelcomeLabel2=This wizard will install PDF Smart Utility v{#MyAppVersion} (Offline Desktop Edition) on your computer.%n%nDesign and Developed by:%nSamiran Bordoloi%nState Program Executive, Panchayat and Rural Development%n%nIncludes offline PDF to Excel/Word, Compressor, Split/Merge, and In-App Wi-Fi File Transfer.
FinishedHeadingLabel=PDF Smart Utility is Ready!
FinishedLabel=Setup has finished installing PDF Smart Utility v{#MyAppVersion} on your computer. Click Finish to launch the application.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
; Fast-startup --onedir bundle (includes bundled offline Tesseract OCR & tessdata)
Source: "..\dist\PDFSmartUtility\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Documentation & Security Audit
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\SECURITY.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\DEPENDENCIES_AND_LICENSES.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppShortName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppShortName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppShortName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppShortName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{localappdata}\PDFSmartUtility"
