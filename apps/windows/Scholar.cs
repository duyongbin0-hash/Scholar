// Scholar for Windows: a window onto the cloud Scholar. Pages, design and data live on the server.
// Built with the C# compiler that ships with Windows (C# 5), see build.ps1.
using System;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

[assembly: AssemblyTitle("Scholar")]
[assembly: AssemblyProduct("Scholar")]
[assembly: AssemblyVersion("1.0.0.0")]

internal static class Program
{
    private const string MutexName = "Local\\ScholarCloudApp";

    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] private static extern bool ShowWindow(IntPtr window, int command);
    [DllImport("user32.dll")] private static extern bool IsIconic(IntPtr window);

    [STAThread]
    private static void Main()
    {
        bool first;
        using (new Mutex(true, MutexName, out first))
        {
            if (!first) { ShowRunningWindow(); return; }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm());
        }
    }

    private static void ShowRunningWindow()
    {
        Process me = Process.GetCurrentProcess();
        foreach (Process p in Process.GetProcessesByName(me.ProcessName))
        {
            if (p.Id == me.Id || p.MainWindowHandle == IntPtr.Zero) continue;
            if (IsIconic(p.MainWindowHandle)) ShowWindow(p.MainWindowHandle, 9);
            SetForegroundWindow(p.MainWindowHandle);
        }
    }
}

internal sealed class MainForm : Form
{
    private const string Host = "example.com";
    private const string Home = "https://example.com/scholar/";
    private static readonly string DataDir = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Scholar");
    private static readonly string WindowFile = Path.Combine(DataDir, "window.txt");

    [DllImport("dwmapi.dll")] private static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);

    private readonly WebView2 web = new WebView2();

    internal MainForm()
    {
        Text = "Scholar";
        AutoScaleMode = AutoScaleMode.Dpi;
        BackColor = Color.FromArgb(0x16, 0x1b, 0x24);
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        RestoreWindow();
        web.Dock = DockStyle.Fill;
        web.DefaultBackgroundColor = BackColor;
        Controls.Add(web);
        Load += delegate { Start(); };
        FormClosing += delegate { SaveWindow(); };
    }

    private async void Start()
    {
        try
        {
            CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(DataDir, "WebView2"), null);
            await web.EnsureCoreWebView2Async(env);
        }
        catch (WebView2RuntimeNotFoundException)
        {
            DialogResult answer = MessageBox.Show(
                "这台电脑缺少微软的 WebView2 组件。点「确定」打开微软的下载页面，安装后再启动 Scholar。",
                "Scholar", MessageBoxButtons.OKCancel, MessageBoxIcon.Information);
            if (answer == DialogResult.OK) OpenOutside("https://go.microsoft.com/fwlink/p/?LinkId=2124703");
            Close();
            return;
        }
        catch (Exception e)
        {
            MessageBox.Show("Scholar 启动失败：" + e.Message, "Scholar", MessageBoxButtons.OK, MessageBoxIcon.Error);
            Close();
            return;
        }
        CoreWebView2 core = web.CoreWebView2;
        core.Settings.UserAgent += " ScholarApp/1.0";
        core.Settings.IsStatusBarEnabled = false;
        core.Settings.IsPasswordAutosaveEnabled = true;
        core.DocumentTitleChanged += delegate { Text = core.DocumentTitle; };
        core.WebMessageReceived += OnMessage;
        core.NavigationStarting += delegate(object s, CoreWebView2NavigationStartingEventArgs e)
        {
            if (IsScholar(e.Uri) || e.Uri.StartsWith("data:", StringComparison.Ordinal) || e.Uri == "about:blank") return;
            e.Cancel = true;
            OpenOutside(e.Uri);
        };
        core.NewWindowRequested += delegate(object s, CoreWebView2NewWindowRequestedEventArgs e)
        {
            e.Handled = true;
            // Exports open as downloads, which leave the current page in place.
            if (IsScholar(e.Uri) && e.Uri.Contains("/export?")) core.Navigate(e.Uri);
            else OpenOutside(e.Uri);
        };
        core.NavigationCompleted += delegate(object s, CoreWebView2NavigationCompletedEventArgs e)
        {
            if (e.IsSuccess || e.HttpStatusCode != 0) return;
            if (e.WebErrorStatus == CoreWebView2WebErrorStatus.OperationCanceled) return;
            if (e.WebErrorStatus == CoreWebView2WebErrorStatus.ConnectionAborted) return; // a download took over
            core.NavigateToString(OfflinePage);
        };
        core.ProcessFailed += delegate(object s, CoreWebView2ProcessFailedEventArgs e)
        {
            if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited) core.Reload();
        };
        core.Navigate(Home);
    }

    private static bool IsScholar(string address)
    {
        Uri uri;
        return Uri.TryCreate(address, UriKind.Absolute, out uri) && uri.Scheme == "https" && uri.Host == Host
            && uri.AbsolutePath.StartsWith("/scholar/", StringComparison.Ordinal);
    }

    private static void OpenOutside(string address)
    {
        Uri uri;
        if (!Uri.TryCreate(address, UriKind.Absolute, out uri)) return;
        if (uri.Scheme != "https" && uri.Scheme != "http" && uri.Scheme != "mailto") return;
        try { Process.Start(new ProcessStartInfo(uri.AbsoluteUri) { UseShellExecute = true }); }
        catch (System.ComponentModel.Win32Exception) { }
    }

    // The page reports its colors so that the title bar matches it: "colors|#rrggbb|true"
    private void OnMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        if (!IsScholar(e.Source)) return;
        string[] parts;
        try { parts = e.TryGetWebMessageAsString().Split('|'); }
        catch (ArgumentException) { return; }
        int rgb;
        if (parts.Length != 3 || parts[0] != "colors" || parts[1].Length != 7) return;
        if (!int.TryParse(parts[1].Substring(1), NumberStyles.HexNumber, CultureInfo.InvariantCulture, out rgb)) return;
        Color c = Color.FromArgb(255, Color.FromArgb(rgb));
        BackColor = c;
        web.DefaultBackgroundColor = c;
        int dark = parts[2] == "true" ? 1 : 0;
        int bgr = ColorTranslator.ToWin32(c);
        DwmSetWindowAttribute(Handle, 20, ref dark, 4); // dark title bar buttons and text
        DwmSetWindowAttribute(Handle, 35, ref bgr, 4);  // title bar color (Windows 11)
    }

    private void RestoreWindow()
    {
        Rectangle area = Screen.PrimaryScreen.WorkingArea;
        float scale;
        using (Graphics g = Graphics.FromHwnd(IntPtr.Zero)) scale = g.DpiX / 96f;
        MinimumSize = new Size((int)(420 * scale), (int)(480 * scale));
        Size = new Size(Math.Min((int)(1360 * scale), area.Width * 9 / 10), Math.Min((int)(900 * scale), area.Height * 9 / 10));
        StartPosition = FormStartPosition.CenterScreen;
        try
        {
            int[] v = Array.ConvertAll(File.ReadAllText(WindowFile).Split(','), int.Parse);
            Rectangle saved = new Rectangle(v[0], v[1], v[2], v[3]);
            bool visible = false;
            foreach (Screen screen in Screen.AllScreens)
            {
                Rectangle seen = Rectangle.Intersect(screen.WorkingArea, saved);
                visible |= seen.Width > 200 && seen.Height > 200;
            }
            if (!visible) return;
            StartPosition = FormStartPosition.Manual;
            Bounds = saved;
            if (v[4] == 1) WindowState = FormWindowState.Maximized;
        }
        catch (Exception) { } // no saved position yet
    }

    private void SaveWindow()
    {
        Rectangle b = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
        try
        {
            Directory.CreateDirectory(DataDir);
            File.WriteAllText(WindowFile, string.Join(",", new object[] {
                b.X, b.Y, b.Width, b.Height, WindowState == FormWindowState.Maximized ? 1 : 0 }));
        }
        catch (IOException) { }
    }

    private const string OfflinePage =
        "<!DOCTYPE html><meta charset=utf-8><title>Scholar</title><style>body{margin:0;height:100vh;display:flex;flex-direction:column;" +
        "align-items:center;justify-content:center;gap:16px;background:#161b24;color:#e6ecf5;font:16px 'Microsoft YaHei',sans-serif}" +
        "a{padding:10px 28px;border-radius:8px;background:#7ba3ff;color:#0b1020;text-decoration:none;font-weight:bold}</style>" +
        "<div>连接不上云端 Scholar，请检查网络</div><a href='" + Home + "'>重试</a>";
}
