// FocusFilter.exe: the browser that blocks commercials in live streams.
//
//   FocusFilter.exe [address]    open the window, or bring the open one to the front
//   FocusFilter.exe --quit       close the window of this copy and wait for it (the setup does this)
//
// The setup installs it together with engine\, which has the detector (engine.exe) and the
// parts of the browser (engine\browser). Build it with packaging\build.ps1.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("FocusFilter")]
[assembly: AssemblyProduct("FocusFilter")]
[assembly: AssemblyDescription("Blocks commercials in live streams")]

static class App
{
    public static readonly string Exe = Application.ExecutablePath, Folder = Path.GetDirectoryName(Exe);
    public static readonly string Engine = Path.Combine(Folder, @"engine\engine.exe");
    public static readonly string Parts = Path.Combine(Folder, @"engine\browser");
    // <home>\user holds everything that belongs to the user. An update never touches it.
    public static readonly string Home = Env("FOCUSFILTER_HOME",
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".focusfilter"));
    public static readonly string User = Env("FOCUSFILTER_USER", Path.Combine(Home, "user"));
    // Tests: "1" stays off the screen and silent, "2" only off the screen
    public static readonly string Test = Env("FOCUSFILTER_BROWSER_TEST", "");

    // Names what belongs to this copy of the file
    static readonly string Id = "Local\\FocusFilter-" + BitConverter.ToString(
        MD5.Create().ComputeHash(Encoding.UTF8.GetBytes(Exe.ToLowerInvariant()))).Replace("-", "");

    public static string Env(string name, string otherwise)
    {
        string v = Environment.GetEnvironmentVariable(name);
        return string.IsNullOrEmpty(v) ? otherwise : v;
    }

    [DllImport("user32.dll")] static extern bool AllowSetForegroundWindow(int pid);

    [STAThread]
    static int Main(string[] args)
    {
        if (Array.IndexOf(args, "--quit") >= 0) return Quit();
        // Microsoft's libraries for the browser are in the parts folder
        AppDomain.CurrentDomain.AssemblyResolve += delegate(object o, ResolveEventArgs e)
        {
            string f = Path.Combine(Parts, new AssemblyName(e.Name).Name + ".dll");
            return File.Exists(f) ? Assembly.LoadFrom(f) : null;
        };
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        bool first;
        using (var show = new EventWaitHandle(false, EventResetMode.AutoReset, Id + "-show"))
        using (var quit = new EventWaitHandle(false, EventResetMode.AutoReset, Id + "-quit"))
        using (var one = new Mutex(true, Id, out first))
        {
            if (!first && !Free(one))      // free: the other one has just closed
            {
                AllowSetForegroundWindow(-1);
                show.Set();
                return 0;
            }
            quit.Reset();
            if (!File.Exists(Engine) || !Directory.Exists(Parts))
            {
                if (Test == "") MessageBox.Show("A part of FocusFilter is missing. Please install it again.", "FocusFilter",
                                                MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return 1;
            }
            FinishMoving();
            Open(Array.Find(args, a => !a.StartsWith("--")) ?? "", show, quit);
            one.ReleaseMutex();
        }
        return 0;
    }

    [MethodImpl(MethodImplOptions.NoInlining)]     // nothing of WebView2 may load before this
    static void Open(string address, WaitHandle show, WaitHandle quit)
    {
        Application.Run(new BrowserWindow(address, show, quit));
    }

    static bool Free(Mutex m)
    {
        try { return m.WaitOne(0); }
        catch (AbandonedMutexException) { return true; }
    }

    // Other processes of this user that run exactly this file
    static List<Process> Running(string file)
    {
        var found = new List<Process>();
        Process me = Process.GetCurrentProcess();
        foreach (Process p in Process.GetProcessesByName(Path.GetFileNameWithoutExtension(file)))
        {
            try
            {
                if (p.Id != me.Id && p.SessionId == me.SessionId &&
                    string.Equals(p.MainModule.FileName, file, StringComparison.OrdinalIgnoreCase)) found.Add(p);
            }
            catch (Exception) { }     // just ended, or not ours to look at
        }
        return found;
    }

    // 0 when nothing of this copy runs any more
    static int Quit()
    {
        DateTime end = DateTime.UtcNow.AddSeconds(30);
        using (var quit = new EventWaitHandle(false, EventResetMode.AutoReset, Id + "-quit"))
        {
            while (true)
            {
                List<Process> windows = Running(Exe), left = Running(Engine);
                if (windows.Count == 0 && left.Count == 0) return 0;
                if (DateTime.UtcNow > end) return 1;
                if (windows.Count > 0) quit.Set();     // the engine ends with its window
                (windows.Count > 0 ? windows : left)[0].WaitForExit(1000);
            }
        }
    }

    // The setup replaced an installation from before there was one, and removing the files of
    // that one was cut off: go on with it
    static void FinishMoving()
    {
        string script = Path.Combine(Home, @"migrate\start.ps1");
        if (Test != "" || !File.Exists(script)) return;
        try
        {
            var info = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
                "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"" + script + "\" --finish");
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            using (Process.Start(info)) { }
        }
        catch (Exception) { }
    }
}
