; StellaSora Gacha Analyzer Windows 安装向导脚本（Inno Setup 6）
; 由 scripts/build_exe.py 自动调用 ISCC.exe 编译输出 dist/StellaSora-Gacha-Analyzer-v<ver>-Setup.exe

#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif

#define MyAppName "星塔旅人抽卡分析仪"
#define MyAppEnName "StellaSora Gacha Analyzer"
#define MyAppPublisher "StellaSora-OpenSource"
#define MyAppURL "https://github.com/Heluowen/StellaSora-Gacha-Analyzer"
#define MyAppExeName "StellaSora-Gacha-Analyzer.exe"

[Setup]
AppId={{7A9D5E62-4C1B-4F8A-9E3D-2B6F8C1A4D90}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} v{#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\StellaSora-Gacha-Analyzer
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\dist
OutputBaseFilename=StellaSora-Gacha-Analyzer-v{#MyAppVersion}-Setup
SetupIconFile=..\assets\stella_gacha.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName} v{#MyAppVersion}
LicenseFile=..\LICENSE
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "zh_cn"; MessagesFile: "compiler:Default.isl"

[Messages]
SetupWindowTitle=安装 - {#MyAppName} v{#MyAppVersion}
UninstallAppTitle=卸载 {#MyAppName}
UninstallAppFullTitle={#MyAppName} 卸载向导
ButtonBack=< 上一步(&B)
ButtonNext=下一步(&N) >
ButtonInstall=立即安装(&I)
ButtonFinish=完成(&F)
ButtonCancel=取消
ButtonBrowse=浏览(&R)...
WelcomeLabel1=欢迎使用 [name] 安装向导
WelcomeLabel2=即将把 [name/ver] 安装到您的电脑中。%n%n本软件为纯本地离线《星塔旅人》视觉 OCR 抽卡记录分析工具，不包含任何网络上传或进程注入行为。
WizardLicense=开源许可协议
LicenseLabel=继续安装前，请先阅读以下 MIT 开源许可协议：
LicenseAccepted=我同意此协议(&A)
LicenseNotAccepted=我不同意此协议(&D)
WizardSelectDir=选择安装目录
SelectDirDesc=您希望将 [name] 安装到哪个文件夹？
SelectDirLabel3=安装程序将把 [name] 安装到以下文件夹中。
SelectDirBrowseLabel=单击“下一步”继续，或单击“浏览”选择其他安装目录。
WizardSelectTasks=选择附加任务
SelectTasksDesc=安装过程中需要执行哪些附加操作？
SelectTasksLabel2=请选择安装 [name] 时要执行的附加任务，然后单击“下一步”：
WizardReady=准备安装
ReadyLabel1=安装程序现已准备就绪，可以开始安装 [name]。
ReadyLabel2a=单击“立即安装”开始安装，如需调整设置请单击“上一步”。
WizardInstalling=正在安装
InstallingLabel=正在解压并部署 [name]，请稍候…
FinishedHeadingLabel=已完成 [name] 安装
FinishedLabelNoIcons=安装程序已成功将 [name] 安装到您的电脑。
FinishedLabel=安装程序已成功将 [name] 安装到您的电脑，可通过桌面或开始菜单快捷方式随时启动。
ClickFinish=单击“完成”退出安装向导。
ExitSetupTitle=退出安装
ExitSetupMessage=安装尚未完成，确定要现在退出吗？

[CustomMessages]
AdditionalIcons=快捷方式：
CreateDesktopIcon=创建桌面快捷方式(&D)
LaunchProgram=立即运行 {#MyAppName}
UninstallLink=卸载 {#MyAppName}

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\StellaSora-Gacha-Analyzer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{group}\{cm:UninstallLink}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram}"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent
