using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("StellaSora Gacha Analyzer Launcher")]
[assembly: AssemblyDescription("星塔旅人抽卡分析仪无黑窗桌面启动器")]
[assembly: AssemblyProduct("StellaSora Gacha Analyzer")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

namespace StellaGachaLauncher
{
    internal static class Program
    {
        private const string AppTitle = "星塔旅人抽卡分析仪";

        [STAThread]
        private static int Main()
        {
            string rootDir = Path.GetFullPath(
                AppDomain.CurrentDomain.BaseDirectory.TrimEnd(
                    Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar
                )
            );

            if (rootDir.StartsWith(@"\\", StringComparison.Ordinal))
            {
                MessageBox.Show(
                    "安全拦截：禁止从 UNC 网络共享路径直接启动本程序，请复制到本地磁盘后再运行。",
                    AppTitle,
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }

            // 1. 源码开发态优先启动项目 .venv 中的 pythonw.exe（零黑窗 + -P -s 安全路径隔离）
            string pywPath = Path.Combine(rootDir, ".venv", "Scripts", "pythonw.exe");
            if (File.Exists(pywPath))
            {
                return LaunchProcess(pywPath, "-P -s -m stella_gacha", rootDir);
            }

            // 2. 若已构建独立冻结版 EXE，则直接拉起主程序
            string[] frozenCandidates = new[]
            {
                Path.Combine(rootDir, "StellaSora-Gacha-Analyzer.exe"),
                Path.Combine(rootDir, "dist", "StellaSora-Gacha-Analyzer", "StellaSora-Gacha-Analyzer.exe"),
            };
            foreach (string candidate in frozenCandidates)
            {
                if (File.Exists(candidate))
                {
                    string workDir = Path.GetDirectoryName(candidate) ?? rootDir;
                    return LaunchProcess(candidate, string.Empty, workDir);
                }
            }

            MessageBox.Show(
                "未找到运行环境（.venv\\Scripts\\pythonw.exe 或独立主程序）。\n\n" +
                "请先在项目目录执行：\n" +
                "  py -3.11 -m venv .venv\n" +
                "  .\\.venv\\Scripts\\pip.exe install -e \".[ui,ocr]\"",
                AppTitle,
                MessageBoxButtons.OK,
                MessageBoxIcon.Error
            );
            return 1;
        }

        private static int LaunchProcess(string fileName, string arguments, string workingDir)
        {
            try
            {
                var info = new ProcessStartInfo
                {
                    FileName = fileName,
                    Arguments = arguments,
                    WorkingDirectory = workingDir,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                };
                info.EnvironmentVariables["PYTHONUTF8"] = "1";
                using (Process proc = Process.Start(info))
                {
                    return proc != null ? 0 : 1;
                }
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "启动失败：" + ex.Message,
                    AppTitle,
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }
        }
    }
}
