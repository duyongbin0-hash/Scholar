// Installer and uninstaller for Scholar. Installs for the current user only, so it needs no admin rights.
//   Scholar-Setup.exe             asks, installs, starts Scholar
//   Scholar-Setup.exe /quiet      installs without asking or starting
//   Uninstall.exe                 the same program under another name: removes Scholar
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("Scholar 安装程序")]
[assembly: AssemblyProduct("Scholar")]
[assembly: AssemblyVersion("1.0.0.0")]

internal static class Setup
{
    private const string UninstallKey = "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ScholarCloud";
    private static readonly string AppDir = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "Scholar");
    private static readonly string Exe = Path.Combine(AppDir, "Scholar.exe");
    private static readonly string Uninstaller = Path.Combine(AppDir, "Uninstall.exe");
    private static readonly string[] Links = {
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "Scholar.lnk"),
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Scholar.lnk") };

    [STAThread]
    private static int Main(string[] args)
    {
        Application.EnableVisualStyles();
        bool quiet = Array.IndexOf(args, "/quiet") >= 0;
        bool remove = Path.GetFileNameWithoutExtension(Application.ExecutablePath).Equals("Uninstall", StringComparison.OrdinalIgnoreCase)
            || Array.IndexOf(args, "/uninstall") >= 0;
        try
        {
            if (remove) return Remove(quiet, args);
            if (!quiet && !Ask("安装 Scholar 到这台电脑？\n\n会在桌面和开始菜单添加图标，不需要管理员权限。")) return 1;
            Install();
            if (!quiet) Process.Start(new ProcessStartInfo(Exe) { UseShellExecute = true, WorkingDirectory = AppDir });
            return 0;
        }
        catch (Exception e)
        {
            if (quiet) Console.Error.WriteLine(e);
            else MessageBox.Show("没有完成：" + e.Message, "Scholar", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 2;
        }
    }

    private static bool Ask(string question)
    {
        return MessageBox.Show(question, "Scholar", MessageBoxButtons.OKCancel, MessageBoxIcon.Question) == DialogResult.OK;
    }

    // Only the copy inside our own folder is stopped.
    private static void StopRunning()
    {
        foreach (Process p in Process.GetProcessesByName("Scholar"))
        {
            string path;
            try { path = p.MainModule.FileName; } catch (Exception) { continue; }
            if (!path.Equals(Exe, StringComparison.OrdinalIgnoreCase)) continue;
            p.CloseMainWindow();
            if (!p.WaitForExit(5000)) { p.Kill(); p.WaitForExit(5000); }
        }
    }

    private static void Install()
    {
        StopRunning();
        Directory.CreateDirectory(AppDir);
        long total = 0;
        Assembly me = Assembly.GetExecutingAssembly();
        foreach (string name in me.GetManifestResourceNames())
        {
            if (!name.StartsWith("app/", StringComparison.Ordinal)) continue;
            string target = Path.Combine(AppDir, name.Substring(4).Replace('/', '\\'));
            Directory.CreateDirectory(Path.GetDirectoryName(target));
            using (Stream from = me.GetManifestResourceStream(name))
            using (FileStream to = File.Create(target)) { from.CopyTo(to); total += to.Length; }
        }
        File.Copy(Application.ExecutablePath, Uninstaller, true);
        foreach (string link in Links) MakeLink(link);
        using (RegistryKey k = Registry.CurrentUser.CreateSubKey(UninstallKey))
        {
            k.SetValue("DisplayName", "Scholar");
            k.SetValue("DisplayVersion", "1.0");
            k.SetValue("DisplayIcon", Exe);
            k.SetValue("InstallLocation", AppDir);
            k.SetValue("UninstallString", "\"" + Uninstaller + "\"");
            k.SetValue("NoModify", 1);
            k.SetValue("NoRepair", 1);
            k.SetValue("EstimatedSize", (int)((total + new FileInfo(Uninstaller).Length) / 1024));
        }
    }

    private static void MakeLink(string path)
    {
        // A link left by an older Scholar keeps hidden properties, so start from a new file.
        if (File.Exists(path)) File.Delete(path);
        object shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
        object link = shell.GetType().InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { path });
        Action<string, string> set = delegate(string name, string value)
        {
            link.GetType().InvokeMember(name, BindingFlags.SetProperty, null, link, new object[] { value });
        };
        set("TargetPath", Exe);
        set("WorkingDirectory", AppDir);
        set("IconLocation", Exe + ",0");
        set("Description", "Scholar 云端学术工作站");
        link.GetType().InvokeMember("Save", BindingFlags.InvokeMethod, null, link, null);
    }

    private static int Remove(bool quiet, string[] args)
    {
        if (Array.IndexOf(args, "/from-temp") < 0)
        {
            if (!quiet && !Ask("从这台电脑卸载 Scholar？\n\n云端的对话和文件不受影响。")) return 1;
            // A running program cannot delete its own folder, so continue from a copy.
            string copy = Path.Combine(Path.GetTempPath(), "ScholarUninstall-" + Guid.NewGuid().ToString("N") + ".exe");
            File.Copy(Application.ExecutablePath, copy);
            Process.Start(new ProcessStartInfo(copy, "/uninstall /from-temp" + (quiet ? " /quiet" : "")) { UseShellExecute = false });
            return 0;
        }
        Thread.Sleep(1000);
        StopRunning();
        foreach (string link in Links) if (File.Exists(link)) File.Delete(link);
        // Only files this installer put there, in case the folder holds anything else.
        foreach (string name in Assembly.GetExecutingAssembly().GetManifestResourceNames())
        {
            if (!name.StartsWith("app/", StringComparison.Ordinal)) continue;
            File.Delete(Path.Combine(AppDir, name.Substring(4).Replace('/', '\\')));
        }
        File.Delete(Uninstaller);
        foreach (string dir in new[] { "runtimes\\win-x64\\native", "runtimes\\win-x86\\native", "runtimes\\win-arm64\\native",
            "runtimes\\win-x64", "runtimes\\win-x86", "runtimes\\win-arm64", "runtimes", "" })
        {
            string full = Path.Combine(AppDir, dir);
            if (Directory.Exists(full) && Directory.GetFileSystemEntries(full).Length == 0) Directory.Delete(full);
        }
        Registry.CurrentUser.DeleteSubKeyTree(UninstallKey, false);
        if (!quiet) MessageBox.Show("Scholar 已卸载。", "Scholar");
        return 0;
    }
}
