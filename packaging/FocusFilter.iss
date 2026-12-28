; Inno Setup script for FocusFilter-Setup.exe. build.ps1 calls it and defines:
;   AppVersion   from the file VERSION
;   Files        folder with FocusFilter.exe, engine\ (with engine\browser) and VERSION
;   Picture      image for the first and the last page
;   TEST         optional: another name and entry in the list of apps, shortcuts only in
;                FOCUSFILTER_DESKTOP, and it refuses to run without the test variables
;
; Installs for one user, without administrator rights. A silent update is
;   FocusFilter-Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /NOCLOSEAPPLICATIONS /RELAUNCH=1

#ifdef TEST
  #define AppName "FocusFilter Test"
  #define Id "FocusFilterTest"
  #define Desktop "{%FOCUSFILTER_DESKTOP}"
  #define Programs "{%FOCUSFILTER_DESKTOP}\Programs"
#else
  #define AppName "FocusFilter"
  #define Id "FocusFilter"
  #define Desktop "{userdesktop}"
  #define Programs "{userprograms}"
#endif

[Setup]
AppId={#Id}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=bmagnos
AppPublisherURL=https://github.com/bmagnos/focus-filter
VersionInfoVersion={#AppVersion}
VersionInfoDescription={#AppName} Setup
DefaultDirName={localappdata}\Programs\{#AppName}
PrivilegesRequired=lowest
MinVersion=10.0.19041
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupMutex={#Id}Setup
; FocusFilter.exe --quit does this, so that the sound comes back on
CloseApplications=no
RestartApplications=no
UninstallDisplayName={#AppName}
UninstallDisplayIcon={app}\FocusFilter.exe
; three pages: welcome, progress, finished
DisableWelcomePage=no
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
WizardStyle=modern
WizardSizePercent=120
WizardImageFile={#Picture}
SetupIconFile=..\launcher\FocusFilter.ico
Compression=lzma2/max
SolidCompression=yes
LZMANumBlockThreads=1

[Messages]
SetupWindowTitle=%1
WelcomeLabel1=Install {#AppName}
WelcomeLabel2=FocusFilter is a browser for live streams that blocks the commercials: it turns the sound off and shows a painting until the show is back.%n%nClick Install. It only takes a minute.
FinishedHeadingLabel=FocusFilter is ready
FinishedLabel=You find it on your desktop and in the start menu.%n%nOpen it, go to your stream and press play. It does the rest.
FinishedLabelNoIcons=You find it on your desktop and in the start menu.%n%nOpen it, go to your stream and press play. It does the rest.
ClickFinish=
ClickNext=
WinVersionTooLowError=FocusFilter needs Windows 10, version 2004 or newer. Please install the updates for Windows first, then open this setup again.
OnlyOnTheseArchitectures=FocusFilter needs a 64-bit version of Windows.
PreparingDesc=Getting everything ready. This can take a minute.
ConfirmUninstall=Remove %1 from this computer?
UninstalledAll=%1 has been removed.

[Files]
; The version file comes last: if anything goes wrong before, the old version still counts
Source: "{#Files}\engine\*"; DestDir: "{app}\engine"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "{#Files}\FocusFilter.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#Files}\VERSION"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{#Desktop}\{#AppName}"; Filename: "{app}\FocusFilter.exe"; WorkingDir: "{app}"; Comment: "Live streams without the commercials"; Check: WantDesktop
Name: "{#Programs}\{#AppName}"; Filename: "{app}\FocusFilter.exe"; WorkingDir: "{app}"; Comment: "Live streams without the commercials"

[Run]
Filename: "{app}\FocusFilter.exe"; Description: "Start FocusFilter"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\engine"
Type: filesandordirs; Name: "{app}\engine.old"
Type: dirifempty; Name: "{app}"

[Code]
var
  AppDir: String;       { set once the files are about to be replaced }
  Moved, Done, Update, DeleteData: Boolean;

function Running: String;
begin
  Result := 'FocusFilter is still running and could not be closed.' + #13#10#13#10 +
    'Close its window, or restart the computer, and try again.';
end;

{ Test builds never touch the real shortcuts, settings or start with Windows }
function TestReady: Boolean;
begin
  Result := True;
#ifdef TEST
  Result := (GetEnv('FOCUSFILTER_HOME') <> '') and (GetEnv('FOCUSFILTER_DESKTOP') <> '');
  if not Result then
    SuppressibleMsgBox('This is a test build. It needs FOCUSFILTER_HOME and FOCUSFILTER_DESKTOP.', mbError, MB_OK, IDOK);
#endif
end;

function InitializeSetup: Boolean;
begin
  Result := TestReady;
  { The N editions of Windows come without these, and the engine needs them }
  if Result and not (FileExists(ExpandConstant('{sys}\mf.dll')) and FileExists(ExpandConstant('{sys}\mfplat.dll')) and
      FileExists(ExpandConstant('{sys}\mfreadwrite.dll'))) then
  begin
    SuppressibleMsgBox('This edition of Windows comes without the parts for playing media, and FocusFilter needs them.' + #13#10#13#10 +
      'Open the Windows settings, search for "optional features", add the "Media Feature Pack", restart the computer and open this setup again.',
      mbError, MB_OK, IDOK);
    Result := False;
  end;
end;

{ The browser itself is a part of Windows: Edge WebView2. Windows 11 always has it, Windows 10
  nearly always. Where it is missing, Microsoft's own small setup adds it. }
function HasWebView: Boolean;
var
  Key, V: String;
begin
#ifdef TEST
  if GetEnv('FOCUSFILTER_TEST_WEBVIEW') <> '' then
  begin
    Result := FileExists(GetEnv('FOCUSFILTER_TEST_WEBVIEW'));
    Exit;
  end;
#endif
  Key := 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  Result := (RegQueryStringValue(HKLM32, Key, 'pv', V) or RegQueryStringValue(HKCU, Key, 'pv', V)) and (V <> '') and (V <> '0.0.0.0');
end;

function AddWebView: Boolean;
var
  Url: String;
  Code: Integer;
begin
  Result := HasWebView;
  if Result then Exit;
  Url := 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';
#ifdef TEST
  if GetEnv('FOCUSFILTER_TEST_WEBVIEW_URL') <> '' then Url := GetEnv('FOCUSFILTER_TEST_WEBVIEW_URL');
#endif
  try
    DownloadTemporaryFile(Url, 'MicrosoftEdgeWebview2Setup.exe', '', nil);
    Exec(ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe'), '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, Code);
  except
    Log('WebView2: ' + GetExceptionMessage);
  end;
  Result := HasWebView;
end;

procedure InitializeWizard;
begin
  WizardForm.WelcomeLabel1.Font.Size := 18;
  WizardForm.WelcomeLabel2.Font.Size := 12;
  WizardForm.FinishedHeadingLabel.Font.Size := 18;
  WizardForm.FinishedLabel.Font.Size := 12;
  WizardForm.RunList.Font.Size := 12;
end;

{ There is nothing to choose, so the first page starts it }
procedure CurPageChanged(PageID: Integer);
begin
  if PageID = wpWelcome then
    WizardForm.NextButton.Caption := SetupMessage(msgButtonInstall);
end;

{ Who removed the shortcut from the desktop does not get it back with every update }
function WantDesktop: Boolean;
begin
  Result := not (Update and WizardSilent) or FileExists(ExpandConstant('{#Desktop}\{#AppName}.lnk'));
end;

{ An engine folder of ours, not just any folder with that name }
function IsEngine(Dir: String): Boolean;
begin
  Result := FileExists(Dir + '\engine.exe') or FileExists(Dir + '\_internal\paintings.json');
end;

{ True if nothing of the installed copy runs any more }
function QuitApp(Dir, Params: String): Boolean;
var
  Code: Integer;
begin
  Result := not FileExists(Dir + '\FocusFilter.exe') or
    (Exec(Dir + '\FocusFilter.exe', Params, ExpandConstant('{sys}'), SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0));
end;

{ The old engine is set aside as a whole: nothing of it stays behind, it fails if a part
  of it is still in use, and it can be put back if the installation does not work out }
function SetAside(Dir: String): Boolean;
var
  I: Integer;
begin
  if IsEngine(Dir + '\engine.old') then
  begin
    { left by a setup that was cut off: that new engine may be incomplete }
    if IsEngine(Dir + '\engine') then
      DelTree(Dir + '\engine.old', True, True, True)
    else
      RenameFile(Dir + '\engine.old', Dir + '\engine');
  end;
  Result := not IsEngine(Dir + '\engine');
  for I := 1 to 20 do
  begin
    if Result then Exit;
    Moved := RenameFile(Dir + '\engine', Dir + '\engine.old');
    Result := Moved;
    if not Result then Sleep(500);   { antivirus software may be looking at it }
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  AppDir := ExpandConstant('{app}');
  Update := FileExists(AppDir + '\FocusFilter.exe');
  if not AddWebView then
  begin
    AppDir := '';     { nothing has been touched yet }
    Result := 'FocusFilter needs a part from Microsoft (Edge WebView2), and it could not be downloaded.' + #13#10#13#10 +
      'Check the internet connection and open this setup again.';
  end
  else if not QuitApp(AppDir, '--quit') or not SetAside(AppDir) then
    Result := Running;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    Done := True;
end;

procedure DeinitializeSetup;
var
  Code: Integer;
begin
  if AppDir = '' then Exit;
  if Moved then
  begin
    if Done then
      DelTree(AppDir + '\engine.old', True, True, True)
    else begin
      DelTree(AppDir + '\engine', True, True, True);
      RenameFile(AppDir + '\engine.old', AppDir + '\engine');
    end;
  end;
  { after an update, or with the old version if it did not work }
  if (ExpandConstant('{param:RELAUNCH|0}') = '1') and FileExists(AppDir + '\FocusFilter.exe') then
    Exec(AppDir + '\FocusFilter.exe', '', AppDir, SW_SHOWNORMAL, ewNoWait, Code);
end;

{ ---- removing it ---- }

{ The same folder as in browser\Program.cs }
function UserDir: String;
var
  Home: String;
begin
  Result := GetEnv('FOCUSFILTER_USER');
  if Result <> '' then Exit;
  Home := GetEnv('FOCUSFILTER_HOME');
  if Home = '' then Home := GetEnv('USERPROFILE') + '\.focusfilter';
  Result := Home + '\user';
end;

{ Only what FocusFilter itself puts there }
procedure DeleteUserData(Dir: String);
begin
  DelTree(Dir + '\data', True, True, True);
  DelTree(Dir + '\paintings', True, True, True);
  DelTree(Dir + '\browser', True, True, True);
  DeleteFile(Dir + '\sites.json');
  DeleteFile(Dir + '\browser-log.txt');
  DeleteFile(Dir + '\region.json');
  DeleteFile(Dir + '\settings.json');
  DeleteFile(Dir + '\settings.json.tmp');
  DeleteFile(Dir + '\log.txt');
  if RemoveDir(Dir) then
    RemoveDir(ExtractFileDir(Dir));   { .focusfilter, if nothing else is in it }
end;

function InitializeUninstall: Boolean;
begin
  Result := TestReady;
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step = usUninstall then
  begin
    if not QuitApp(ExpandConstant('{app}'), '--quit') then
    begin
      SuppressibleMsgBox(Running, mbError, MB_OK, IDOK);
      Abort;
    end;
    DeleteData := DirExists(UserDir) and (SuppressibleMsgBox('Keep your saved sites, sign-ins and paintings?' + #13#10#13#10 +
      'Yes: they are there again if you install FocusFilter later.' + #13#10 + 'No: they are deleted for good.',
      mbConfirmation, MB_YESNO, IDYES) = IDNO);
  end;
  if (Step = usPostUninstall) and DeleteData then
    DeleteUserData(UserDir);
end;
