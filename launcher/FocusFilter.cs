// FocusFilter.exe: the program people see. It shows one window with instructions and the
// current state, and an icon next to the clock. Minimizing leaves only that icon, closing
// the window stops everything.
//
// The setup installs it together with engine\engine.exe, which does the work and is started
// from here. Without that file (a copy from before the setup, or the source code) it runs
// start.ps1 instead, which installs, updates and starts run.py. start.ps1 normally sits in
// the same folder. If it is missing or cut off, a good copy is fetched from GitHub.
//
//   FocusFilter.exe                    the window; run.py options are passed on
//   FocusFilter.exe --tray             the same, but only the icon next to the clock at first
//   FocusFilter.exe --quit             close the running window of this copy, and wait for it
//   FocusFilter.exe --forget-startup   no longer start with Windows
//   FocusFilter.exe --setup-only       no window: install or update, then exit (also --help)
//   FocusFilter.exe --uninstall        remove a copy that was installed without the setup
//
// Rebuild with launcher\build.ps1.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("FocusFilter")]
[assembly: AssemblyProduct("FocusFilter")]
[assembly: AssemblyDescription("Blocks commercials in live streams")]

static class Program
{
    const string LastLine = "# end of start.ps1";
    public static readonly string Exe = Application.ExecutablePath;
    public static readonly string Base = Env("FOCUSFILTER_HOME",
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".focusfilter"));
    public static readonly string User = Env("FOCUSFILTER_USER", Path.Combine(Base, "user"));
    // for tests: windows stay off the screen and without the focus, and the sound is left alone
    public static readonly bool Quiet = Env("FOCUSFILTER_QUIET", "") != "";
    public static readonly string Engine = Path.Combine(Path.GetDirectoryName(Exe), @"engine\engine.exe");

    public static bool HasEngine { get { return File.Exists(Engine); } }

    // Installed by the setup, even if engine.exe has gone missing since
    public static bool FromSetup
    {
        get
        {
            return Directory.Exists(Path.GetDirectoryName(Engine)) ||
                   File.Exists(Path.Combine(Path.GetDirectoryName(Exe), "unins000.exe"));
        }
    }

    public static string Env(string name, string otherwise)
    {
        string v = Environment.GetEnvironmentVariable(name);
        return string.IsNullOrEmpty(v) ? otherwise : v;
    }

    public static bool Installed
    {
        get
        {
            return File.Exists(Path.Combine(Base, @"env\setup-done.txt")) &&
                   File.Exists(Path.Combine(Base, @"app\installed.json"));
        }
    }

    // Windows' rules for quoting one argument
    public static string Quote(string a)
    {
        var s = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in a)
        {
            if (c == '\\') { slashes++; continue; }
            s.Append('\\', c == '"' ? slashes * 2 + 1 : slashes);
            slashes = 0;
            s.Append(c);
        }
        return s.Append('\\', slashes * 2).Append('"').ToString();
    }

    static bool Complete(string file)
    {
        try { return File.Exists(file) && File.ReadAllText(file).TrimEnd().EndsWith(LastLine); }
        catch (IOException) { return true; }   // in use: not broken
    }

    // start.ps1 next to this file, or a fresh one from GitHub
    static string Script()
    {
        string script = Path.Combine(Path.GetDirectoryName(Exe), "start.ps1");
        if (Complete(script)) return script;
        try
        {
            string dir = Path.Combine(Base, "repair");
            Directory.CreateDirectory(dir);
            string file = Path.Combine(dir, "start.ps1");
            System.Net.ServicePointManager.SecurityProtocol = (System.Net.SecurityProtocolType)3072;   // TLS 1.2
            using (var web = new System.Net.WebClient())
                web.DownloadFile("https://raw.githubusercontent.com/bmagnos/focus-filter/" +
                                 Env("FOCUSFILTER_BRANCH", "main") + "/start.ps1", file);
            if (Complete(file)) return file;
        }
        catch (Exception) { }
        throw new Exception("FocusFilter could not be downloaded.");
    }

    // The engine, or start.ps1, without a window of its own. Every line it prints goes to `line`.
    public static Process Start(IEnumerable<string> args, Action<string> line, IDictionary<string, string> env)
    {
        if (FromSetup && !HasEngine) throw new Exception("A part of FocusFilter is missing. Please install it again.");
        string file = Engine;
        var a = new StringBuilder();
        if (!HasEngine)
        {
            file = Script();
            a.Append("-NoProfile -NonInteractive -ExecutionPolicy Bypass -File " + Quote(file));
        }
        foreach (string x in args) a.Append(' ').Append(Quote(x));
        var info = new ProcessStartInfo(HasEngine ? file :
            Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"), a.ToString());
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.WorkingDirectory = Path.GetDirectoryName(file);
        info.RedirectStandardOutput = info.RedirectStandardError = true;
        info.StandardOutputEncoding = info.StandardErrorEncoding = Encoding.UTF8;
        info.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
        info.EnvironmentVariables["PYTHONUNBUFFERED"] = "1";
        if (env != null) foreach (var e in env) info.EnvironmentVariables[e.Key] = e.Value;
        var p = new Process();
        p.StartInfo = info;
        p.OutputDataReceived += delegate(object o, DataReceivedEventArgs e) { if (e.Data != null) line(e.Data); };
        p.ErrorDataReceived += delegate(object o, DataReceivedEventArgs e) { if (e.Data != null) line(e.Data); };
        p.Start();
        p.BeginOutputReadLine();
        p.BeginErrorReadLine();
        return p;
    }

    public static Process Hidden(string file, string args)
    {
        var info = new ProcessStartInfo(file, args);
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        if (HasEngine) info.EnvironmentVariables["FOCUSFILTER_USER"] = User;   // it writes nowhere else
        return Process.Start(info);
    }

    // Stops this copy's engine the careful way: the sound comes back on
    public static void StopRunning(string folder = null)
    {
        string py = Path.Combine(Base, @"env\Scripts\python.exe");
        string stop = Path.Combine(Base, @"app\replace_old.py");
        if (!HasEngine && (FromSetup || !File.Exists(py) || !File.Exists(stop))) return;
        try
        {
            using (var p = HasEngine ? Hidden(Engine, "--stop-others " + Quote(folder ?? Path.GetDirectoryName(Engine))) : Hidden(py, Quote(stop))) p.WaitForExit(30000);
        }
        catch (Exception) { }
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
            catch (Exception) { }   // just ended, or not ours to look at
        }
        return found;
    }

    static bool WaitFor(string file, int seconds, Action again)
    {
        DateTime end = DateTime.UtcNow.AddSeconds(seconds);
        List<Process> left;
        while ((left = Running(file)).Count > 0)
        {
            if (DateTime.UtcNow > end) return false;
            again();
            left[0].WaitForExit(1000);
        }
        return true;
    }

    // The setup calls this before it replaces the files. 0 when nothing of this copy runs any more.
    static int Quit()
    {
        bool gone;
        using (var quit = new EventWaitHandle(false, EventResetMode.AutoReset, Id + "-quit"))
            gone = WaitFor(Exe, 60, delegate { quit.Set(); });
        if (!HasEngine) return gone ? 0 : 1;
        // an engine that lost its window ends by itself
        if (!WaitFor(Engine, 10, delegate { })) { StopRunning(); gone = WaitFor(Engine, 5, delegate { }) && gone; }
        return gone ? 0 : 1;
    }

    // Names what belongs to this copy of the file
    static readonly string Id = "Local\\FocusFilter-" + BitConverter.ToString(
        MD5.Create().ComputeHash(Encoding.UTF8.GetBytes(Exe.ToLowerInvariant()))).Replace("-", "");

    // Removing the files of the version before the setup was cut off: go on with it
    static void FinishMoving()
    {
        string script = Path.Combine(Base, @"migrate\start.ps1");
        if (!FromSetup || Quiet || !File.Exists(script)) return;
        try
        {
            Hidden(Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
                   "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File " + Quote(script) + " --finish").Dispose();
        }
        catch (Exception) { }
    }

    static bool Free(Mutex m)
    {
        try { return m.WaitOne(0); }
        catch (AbandonedMutexException) { return true; }
    }

    [DllImport("user32.dll")] static extern bool AllowSetForegroundWindow(int pid);

    [STAThread]
    static int Main(string[] args)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        bool forget = Array.IndexOf(args, "--forget-startup") >= 0;
        if (forget) Startup.Set(false);
        if (Array.IndexOf(args, "--quit") >= 0) return Quit();
        if (forget) return 0;
        if (Array.IndexOf(args, "--uninstall") >= 0) return Uninstaller.Ask();
        if (Array.IndexOf(args, "--uninstall-now") >= 0) return Uninstaller.Run();
        if (Array.IndexOf(args, "--setup-only") >= 0 || Array.IndexOf(args, "--help") >= 0)
        {
            if (FromSetup && Array.IndexOf(args, "--setup-only") >= 0) return 0;   // the setup did it all
            try
            {
                object gate = new object();
                using (var p = Start(args, delegate(string s) { lock (gate) Console.WriteLine(s); }, null))
                {
                    p.WaitForExit();
                    return p.ExitCode;
                }
            }
            catch (Exception e) { Console.WriteLine("Problem: " + e.Message); return 1; }
        }

        // the same copy is open already: show that window instead
        bool tray = Array.IndexOf(args, "--tray") >= 0, first;
        args = Array.FindAll(args, delegate(string a) { return a != "--tray"; });
        using (var show = new EventWaitHandle(false, EventResetMode.AutoReset, Id + "-show"))
        using (var quit = new EventWaitHandle(false, EventResetMode.AutoReset, Id + "-quit"))
        using (var one = new Mutex(true, Id, out first))
        {
            if (!first && !Free(one))   // free: the other one is closing
            {
                if (tray) return 0;
                AllowSetForegroundWindow(-1);
                show.Set();
                return 0;
            }
            FinishMoving();
            Application.Run(new MainWindow(args, show, quit, one, tray));
        }
        return 0;
    }
}

// Turns the sound on when the engine is gone in the middle of a break and cannot do it any more
static class Sound
{
    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class Devices { }

    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IDevices
    {
        void EnumAudioEndpoints(int flow, int states, out IntPtr all);
        void GetDefaultAudioEndpoint(int flow, int role, out IDevice device);
    }

    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IDevice
    {
        void Activate(ref Guid what, int context, IntPtr options, [MarshalAs(UnmanagedType.IUnknown)] out object made);
    }

    // Only the last two are used; the others keep the order that Windows expects
    [ComImport, Guid("5CDF2C82-841E-4546-9722-0CF74078229A"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IVolume
    {
        void RegisterControlChangeNotify(IntPtr a);
        void UnregisterControlChangeNotify(IntPtr a);
        void GetChannelCount(out int a);
        void SetMasterVolumeLevel(float a, IntPtr b);
        void SetMasterVolumeLevelScalar(float a, IntPtr b);
        void GetMasterVolumeLevel(out float a);
        void GetMasterVolumeLevelScalar(out float a);
        void SetChannelVolumeLevel(int a, float b, IntPtr c);
        void SetChannelVolumeLevelScalar(int a, float b, IntPtr c);
        void GetChannelVolumeLevel(int a, out float b);
        void GetChannelVolumeLevelScalar(int a, out float b);
        void SetMute([MarshalAs(UnmanagedType.Bool)] bool mute, IntPtr context);
        void GetMute([MarshalAs(UnmanagedType.Bool)] out bool mute);
    }

    static IVolume Speakers()
    {
        IDevice d;
        object v;
        ((IDevices)new Devices()).GetDefaultAudioEndpoint(0, 1, out d);
        Guid id = typeof(IVolume).GUID;
        d.Activate(ref id, 23, IntPtr.Zero, out v);
        return (IVolume)v;
    }

    public static bool Muted { get { bool m; Speakers().GetMute(out m); return m; } }

    public static void On()
    {
        if (Program.Quiet) return;
        try { Speakers().SetMute(false, IntPtr.Zero); }
        catch (Exception) { }   // no sound device
    }
}

// FocusFilter's own icon with its dark background in the colour of the state
static class TrayIcon
{
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern int PrivateExtractIcons(string file, int index, int w, int h, out IntPtr icon, IntPtr id, int count, int flags);
    [DllImport("user32.dll")] static extern bool DestroyIcon(IntPtr icon);

    static readonly Dictionary<Color, Icon> made = new Dictionary<Color, Icon>();

    public static Icon Get(Color color)
    {
        Icon icon;
        if (!made.TryGetValue(color, out icon)) made[color] = icon = Make(color, SystemInformation.SmallIconSize.Width);
        return icon;   // one per colour, kept until the end
    }

    static Icon Make(Color color, int size)
    {
        using (var b = new Bitmap(size, size))
        {
            IntPtr h = IntPtr.Zero;
            try
            {
                if (PrivateExtractIcons(Program.Exe, 0, size, size, out h, IntPtr.Zero, 1, 0) > 0 && h != IntPtr.Zero)
                    using (Icon i = Icon.FromHandle(h))
                    using (Bitmap own = i.ToBitmap()) Paint(own, b, color);
                else h = IntPtr.Zero;
            }
            catch (Exception) { h = IntPtr.Zero; }
            if (h != IntPtr.Zero) DestroyIcon(h);
            else using (Graphics g = Graphics.FromImage(b)) using (var fill = new SolidBrush(color))   // still shows the state
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.FillEllipse(fill, 0, 0, size - 1, size - 1);
            }
            return Icon.FromHandle(b.GetHicon());
        }
    }

    // Dark becomes the colour; the white screen and the red sign in it become white
    static void Paint(Bitmap from, Bitmap to, Color color)
    {
        for (int y = 0; y < to.Height; y++)
            for (int x = 0; x < to.Width; x++)
            {
                Color c = from.GetPixel(x, y);
                double white = Math.Min(1, Math.Max(0, (Math.Max(c.R, c.B) - 60) / 130.0));
                to.SetPixel(x, y, Color.FromArgb(c.A, Mix(color.R, white), Mix(color.G, white), Mix(color.B, white)));
            }
    }

    static int Mix(int c, double white) { return (int)Math.Round(c + (255 - c) * white); }
}

class MainWindow : Form
{
    [DllImport("user32.dll")] static extern bool SetWindowDisplayAffinity(IntPtr hwnd, uint how);
    [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr hwnd, int how);

    static readonly Color Ink = Color.FromArgb(32, 36, 44), Navy = Color.FromArgb(24, 38, 66),
        Green = Color.FromArgb(28, 122, 70), Blue = Color.FromArgb(36, 92, 164),
        Amber = Color.FromArgb(168, 98, 8), Red = Color.FromArgb(170, 44, 40), Grey = Color.FromArgb(92, 98, 110);

    readonly string[] args;
    readonly EventWaitHandle show, quit;
    readonly Mutex one;
    readonly Dictionary<string, EventWaitHandle> press = new Dictionary<string, EventWaitHandle>();
    readonly float dpi;
    readonly TableLayoutPanel page;
    readonly Panel box;
    readonly Label big, small, foot;
    readonly ProgressBar bar;
    readonly Button pause, wrong, main;
    readonly LinkLabel details;
    readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer();
    readonly NotifyIcon tray = new NotifyIcon();
    readonly ToolStripMenuItem openItem, updateItem, pauseItem, startupItem, closeItem;
    readonly CheckBox startup;
    readonly Panel newer;      // the bar that offers a new version
    readonly Label newerText;
    readonly Button newerButton;
    Label title;
    Control steps, buttons;
    Process work;
    StreamWriter log;
    string problem = "";
    bool running;      // run.py is up: it must be asked to stop, so it turns the sound on
    bool blocking;     // it says that it covers a break: the sound is off
    bool closing, quitting;
    bool startHidden;  // --tray: do not show the window at the start
    uint affinity;     // see NewState
    string version;    // the newer one, once found
    bool updating;
    DateTime checkedAt;

    int S(double x) { return (int)Math.Round(x * dpi); }

    Label Words(string s, float size, FontStyle style, Color color, int width)
    {
        var l = new Label();
        l.Text = s;
        l.Font = new Font("Segoe UI", size, style);
        l.ForeColor = color;
        l.AutoSize = true;
        l.MaximumSize = new Size(S(width), 0);
        l.Margin = new Padding(0);
        l.UseMnemonic = false;
        return l;
    }

    Button Push(string s, Color back, int width)
    {
        var b = new Button();
        b.Text = s;
        b.Font = new Font("Segoe UI", 12.5f, FontStyle.Bold);
        b.FlatStyle = FlatStyle.Flat;
        b.FlatAppearance.BorderSize = 0;
        b.BackColor = back;
        b.ForeColor = Color.White;
        b.Size = new Size(S(width), S(52));
        b.Margin = new Padding(0, 0, S(12), 0);
        b.UseMnemonic = false;
        b.EnabledChanged += delegate { b.BackColor = b.Enabled ? back : Color.FromArgb(205, 209, 216); };
        return b;
    }

    public MainWindow(string[] args, EventWaitHandle show, EventWaitHandle quit, Mutex one, bool hidden)
    {
        this.args = args;
        this.show = show;
        this.quit = quit;
        this.one = one;
        using (Graphics g = CreateGraphics()) dpi = g.DpiX / 96f;
        foreach (string n in new[] { "pause", "wrong", "quit" })
            press[n] = new EventWaitHandle(false, EventResetMode.AutoReset,
                "Local\\FocusFilter-" + Process.GetCurrentProcess().Id + "-" + n);

        Text = "FocusFilter";
        try { Icon = Icon.ExtractAssociatedIcon(Program.Exe); } catch (Exception) { }
        BackColor = Color.White;
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        AutoScaleMode = AutoScaleMode.None;

        page = new TableLayoutPanel();
        page.ColumnCount = 1;
        page.AutoSize = true;
        page.AutoSizeMode = AutoSizeMode.GrowAndShrink;
        page.Padding = new Padding(S(26), S(20), S(26), S(18));
        Controls.Add(page);

        title = Words("", 20, FontStyle.Bold, Navy, 520);
        title.Margin = new Padding(0, 0, 0, S(12));

        box = new Panel();
        box.Width = S(520);
        box.Margin = new Padding(0, 0, 0, S(16));
        big = Words("", 15, FontStyle.Bold, Color.White, 484);
        small = Words("", 11.5f, FontStyle.Regular, Color.White, 484);
        bar = new ProgressBar();
        bar.Style = ProgressBarStyle.Marquee;
        bar.Size = new Size(S(484), S(14));
        box.Controls.AddRange(new Control[] { big, small, bar });

        pause = Push("Pause", Grey, 160);
        pause.Click += delegate { press["pause"].Set(); };
        wrong = Push("Wrong: this is an ad", Blue, 336);
        wrong.Click += delegate { press["wrong"].Set(); };
        main = Push("Install FocusFilter", Green, 336);
        main.Click += delegate { Begin(); };
        var row = new FlowLayoutPanel();
        row.AutoSize = true;
        row.WrapContents = false;
        row.Margin = new Padding(0, S(4), 0, S(16));
        row.Controls.AddRange(new Control[] { pause, wrong, main });
        buttons = row;

        foot = Words("", 11, FontStyle.Bold, Ink, 520);
        details = new LinkLabel();
        details.Text = "Show technical details";
        details.Font = new Font("Segoe UI", 9.5f);
        details.AutoSize = true;
        details.Margin = new Padding(0, S(8), 0, 0);
        details.LinkClicked += delegate
        {
            string f = LogFile;
            if (File.Exists(f)) try { Process.Start("notepad.exe", Program.Quote(f)); } catch (Exception) { }
        };

        startup = new CheckBox();
        startup.Text = "Start FocusFilter together with Windows";
        startup.Font = new Font("Segoe UI", 11);
        startup.ForeColor = Ink;
        startup.AutoSize = true;
        startup.AutoCheck = false;
        startup.Margin = new Padding(S(2), S(10), 0, 0);
        startup.Click += delegate { SetStartup(!startup.Checked); };

        newer = new Panel();
        newer.Size = new Size(S(520), S(64));
        newer.BackColor = Color.FromArgb(226, 236, 249);
        newer.Margin = new Padding(0, 0, 0, S(14));
        newerText = Words("", 11.5f, FontStyle.Regular, Ink, 340);
        newerButton = Push("Update", Blue, 130);
        newerButton.Size = new Size(S(130), S(42));
        newerButton.Location = new Point(S(520 - 130 - 11), S(11));
        newerButton.Click += delegate { Update(version); };
        newer.Controls.AddRange(new Control[] { newerText, newerButton });

        var menu = new ContextMenuStrip();
        menu.Font = new Font("Segoe UI", 11);
        openItem = Item(menu, "Open FocusFilter", delegate { Front(); });
        openItem.Font = new Font(menu.Font, FontStyle.Bold);
        updateItem = Item(menu, "Update to the new version", delegate { Front(); Update(version); });
        updateItem.Visible = false;
        pauseItem = Item(menu, "Pause", delegate { press["pause"].Set(); });
        startupItem = Item(menu, "Start with Windows", delegate { SetStartup(!startupItem.Checked); });
        menu.Items.Add(new ToolStripSeparator());
        closeItem = Item(menu, "Close FocusFilter", delegate { Close(); });
        tray.ContextMenuStrip = menu;
        tray.MouseClick += delegate(object o, MouseEventArgs e) { if (e.Button == MouseButtons.Left) Front(); };
        tray.BalloonTipClicked += delegate { Front(); };

        timer.Interval = 250;
        timer.Tick += delegate
        {
            if (quit.WaitOne(0)) { quitting = true; Close(); return; }
            if (show.WaitOne(0)) Front();
            // it can run for weeks, and right after Windows starts there may be no internet yet
            if (Program.HasEngine && DateTime.UtcNow - checkedAt > TimeSpan.FromHours(12)) CheckForUpdate();
        };
        timer.Start();
        IntPtr made = Handle;   // needed before the first line of output arrives

        try { Startup.Repair(); } catch (Exception) { }
        bool ready = Program.FromSetup || Program.Installed;
        startHidden = hidden && ready;
        if (ready) Begin(); else Welcome();
        tray.Visible = true;
        Rectangle area = Screen.PrimaryScreen.WorkingArea;
        StartPosition = FormStartPosition.Manual;
        Location = Program.Quiet ? new Point(-4000, 100) : ready   // out of the way of the video
            ? new Point(area.Right - Width - S(12), area.Bottom - Height - S(12))
            : new Point(area.Left + (area.Width - Width) / 2, Math.Max(area.Top, area.Top + (area.Height - Height) / 2));
    }

    // The overlay stays on top of everything, except of this window while it is in use
    protected override void OnActivated(EventArgs e) { base.OnActivated(e); TopMost = true; }
    protected override void OnDeactivate(EventArgs e) { base.OnDeactivate(e); TopMost = false; }

    protected override bool ShowWithoutActivation { get { return Program.Quiet; } }

    protected override void SetVisibleCore(bool value)
    {
        if (value && startHidden) { startHidden = false; value = false; }
        base.SetVisibleCore(value);
    }

    // Hiding and showing keeps the window's handle, which the engine knows. Changing
    // ShowInTaskbar would make a new one.
    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        if (WindowState == FormWindowState.Minimized && !closing) Post(ToTray);
    }

    void ToTray()
    {
        if (closing || !Visible || WindowState != FormWindowState.Minimized) return;
        Hide();
        if (Settings.Get("tray_hint_shown")) return;
        Settings.Set("tray_hint_shown", true);
        Balloon("FocusFilter is still on", "It is down here, next to the clock. Click its picture to open it again. " +
            "If you don't see it, click the small arrow there first.", ToolTipIcon.Info);
    }

    void Balloon(string head, string text, ToolTipIcon kind)
    {
        Log("Message next to the clock: " + head);
        if (!Program.Quiet) tray.ShowBalloonTip(15000, head, text, kind);
    }

    void Front()
    {
        if (closing) return;
        bool small = WindowState == FormWindowState.Minimized;
        if (!Visible) Show();
        if (small) ShowWindow(Handle, Program.Quiet ? 4 : 9);   // 9: restore; 4: without the focus
        Fit();
        SetWindowDisplayAffinity(Handle, affinity);   // hiding may have undone it
        if (!Program.Quiet) Activate();
    }

    static ToolStripMenuItem Item(ContextMenuStrip menu, string text, EventHandler click)
    {
        var i = new ToolStripMenuItem(text, null, click);
        i.Padding = new Padding(0, 4, 0, 4);
        menu.Items.Add(i);
        return i;
    }

    void SetStartup(bool on)
    {
        Startup.Set(on);
        ShowStartup();
    }

    // Not before the installation is complete: the file may still move
    void ShowStartup()
    {
        startup.Checked = startupItem.Checked = Startup.On;
        startup.Enabled = startupItem.Enabled = Program.HasEngine || Program.Installed;
    }

    void CheckForUpdate()
    {
        checkedAt = DateTime.UtcNow;
        Updater.CheckInBackground(delegate(string v) { Post(delegate { Offer(v); }); });
    }

    void Offer(string v)
    {
        if (closing || updating) return;
        version = v;
        updateItem.Visible = true;
        NewerText("A new version is ready.\nUpdating takes about a minute.", "Update", true);
        if (newer.Parent != null) return;
        page.Controls.Add(newer);
        page.Controls.SetChildIndex(newer, 0);
        Fit();
    }

    void NewerText(string text, string button, bool canClick)
    {
        newerText.Text = text;
        newerText.Location = new Point(S(13), (newer.Height - newerText.GetPreferredSize(new Size(S(340), 0)).Height) / 2);
        newerButton.Text = button;
        newerButton.Enabled = updateItem.Enabled = canClick;
    }

    // Only ever after a click. The stream goes on during the download.
    void Update(string v)
    {
        if (updating || closing || v == null) return;
        updating = true;
        NewerText("Getting the new version...", "Update", false);
        ThreadPool.QueueUserWorkItem(delegate
        {
            string error = null;
            bool ok = false;
            try
            {
                ok = Updater.DownloadAndRun(v, delegate(int n)
                {
                    Post(delegate { NewerText("Getting the new version: " + n + " %", "Update", false); });
                }, out error);
            }
            catch (Exception e) { error = e.Message; }
            Post(delegate
            {
                updating = false;
                if (ok) { quitting = true; Close(); return; }   // the setup waits until this is closed
                Log("Update: " + error);
                NewerText("The update did not work.\nPlease try again later.", "Try again", true);
            });
        });
    }

    static Control List(MainWindow w, string head, string[] items)
    {
        var t = new TableLayoutPanel();
        t.ColumnCount = 2;
        t.AutoSize = true;
        t.Margin = new Padding(0, 0, 0, w.S(8));
        var h = w.Words(head, 13, FontStyle.Bold, Navy, 500);
        h.Margin = new Padding(0, 0, 0, w.S(6));
        t.Controls.Add(h, 0, 0);
        t.SetColumnSpan(h, 2);
        for (int i = 0; i < items.Length; i++)
        {
            var n = w.Words((i + 1) + ".", 12, FontStyle.Bold, Blue, 40);
            var x = w.Words(items[i], 12, FontStyle.Regular, Ink, 480);
            x.Margin = n.Margin = new Padding(0, 0, w.S(6), w.S(7));
            t.Controls.Add(n, 0, i + 1);
            t.Controls.Add(x, 1, i + 1);
        }
        return t;
    }

    void Arrange(string head, Control list, bool withBox, string footer)
    {
        SuspendLayout();
        page.Controls.Clear();
        if (version != null) page.Controls.Add(newer);
        title.Text = head;
        steps = list;
        page.Controls.Add(title);
        if (withBox) page.Controls.Add(box);
        page.Controls.Add(steps);
        page.Controls.Add(buttons);
        foot.Text = footer;
        page.Controls.Add(foot);
        if (withBox) page.Controls.Add(startup);
        if (withBox) page.Controls.Add(details);
        ResumeLayout();
        Fit();
    }

    void Fit()
    {
        if (WindowState == FormWindowState.Minimized) return;   // Front() does it
        page.PerformLayout();
        ClientSize = page.PreferredSize;
        Rectangle area = Screen.FromControl(this).WorkingArea;   // grew: stay on the screen
        if (Bottom > area.Bottom) Top = Math.Max(area.Top, area.Bottom - Height);
    }

    void Status(Color color, string head, string text, bool busy)
    {
        box.BackColor = color;
        Tray(color, head);
        big.Text = head;
        small.Text = text;
        bar.Visible = busy;
        int x = S(18), y = S(14);
        big.Location = new Point(x - S(3), y);
        y += big.GetPreferredSize(new Size(S(484), 0)).Height + S(4);
        small.Location = new Point(x - S(1), y);
        y += small.GetPreferredSize(new Size(S(484), 0)).Height;
        if (busy) { bar.Location = new Point(x, y + S(10)); y += S(24); }
        box.Height = y + S(16);
        if (box.Parent != null) Fit();
    }

    // Blue is the window's colour for "one moment, please"
    void Tray(Color color, string text)
    {
        tray.Icon = TrayIcon.Get(color == Green ? Color.FromArgb(30, 150, 80) : color == Red ? Color.FromArgb(214, 44, 38) :
                                 color == Grey ? Color.FromArgb(118, 124, 136) : Color.FromArgb(222, 134, 10));
        tray.Text = "FocusFilter: " + text;
    }

    void Buttons(bool canPause, string pauseText, bool canCorrect, string wrongText, string mainText)
    {
        pause.Visible = wrong.Visible = mainText == null;
        main.Visible = mainText != null;
        if (mainText != null) main.Text = mainText;
        pause.Enabled = pauseItem.Enabled = canPause;
        pause.Text = pauseItem.Text = pauseText;
        wrong.Enabled = canCorrect;
        wrong.Text = wrongText;
    }

    void Welcome()
    {
        Buttons(false, "Pause", false, "", "Install FocusFilter");
        Tray(Grey, "not installed yet");
        ShowStartup();
        Arrange("Welcome to FocusFilter", List(this, "It hides the commercials in the streams you watch.", new[] {
            "Click the green button. FocusFilter downloads what it needs. That takes 2 to 10 minutes and 1 GB of space.",
            "It starts by itself when it is ready, and puts a FocusFilter picture on your desktop.",
            "Next time, just double-click that picture." }), false,
            "You can remove it at any time in Windows under Settings, Apps.");
    }

    void HowTo()
    {
        Buttons(false, "Pause", false, "Wrong: this is an ad", null);
        ShowStartup();
        Status(Blue, "Getting ready...", Program.FromSetup ? "This takes a few seconds." : Program.Installed ? "Checking for a newer version. This takes a few seconds."
            : "Starting the installation. You can keep using your computer.", true);
        Arrange("FocusFilter", List(this, "How to use it", new[] {
            "Open your stream in Chrome, Edge or Firefox and press play.",
            "Leave FocusFilter open. It finds the video by itself and watches the show for about 15 seconds first.",
            "When commercials start, it turns the sound off and shows a painting. When the show is back, so are the picture and the sound.",
            "If it gets it wrong, click the blue button below, or press F9." }), true,
            "To stop FocusFilter, close this window.\nTo only hide it, minimize it.");
    }

    static string LogFile { get { return Path.Combine(Program.FromSetup ? Program.User : Program.Base, "log.txt"); } }

    void Log(string s)
    {
        try { lock (args) if (log != null) log.WriteLine(s); } catch (Exception) { }
    }

    void Begin()
    {
        problem = "";
        running = blocking = false;
        HowTo();
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(LogFile));
            if (log != null) log.Dispose();
            log = new StreamWriter(LogFile, false, new UTF8Encoding(false));
            log.AutoFlush = true;
        }
        catch (Exception) { log = null; }   // another copy writes it
        var env = new Dictionary<string, string>();
        env["FOCUSFILTER_UI"] = Process.GetCurrentProcess().Id.ToString();
        env["FOCUSFILTER_UI_HWND"] = Handle.ToInt64().ToString();
        if (Program.HasEngine) env["FOCUSFILTER_USER"] = Program.User;
        // the script itself may have to be downloaded: not on this thread
        ThreadPool.QueueUserWorkItem(delegate
        {
            try
            {
                Process p = Program.Start(args, Line, env);
                work = p;
                if (closing && !running) { KillTree(p); return; }
                p.WaitForExit();
                Post(delegate { Ended(p.ExitCode); });
            }
            catch (Exception e)
            {
                string m = e.Message;
                Post(delegate { problem = m; Ended(1); });
            }
        });
    }

    void Post(MethodInvoker what)
    {
        try { if (!IsDisposed) BeginInvoke(what); }
        catch (InvalidOperationException) { }   // closing
    }

    void Line(string s)
    {
        if (s.StartsWith("@ui ")) { running = true; blocking = s.Trim() == "@ui ad"; }
        Log(s);
        Post(delegate { Show(s); });
    }

    void Show(string s)
    {
        if (s.StartsWith("Problem: ")) problem = s.Substring(9);
        if (s.StartsWith("@ui ")) { NewState(s.Substring(4).Trim()); return; }
        if (s.StartsWith("The installation is damaged")) running = false;
        if (closing || running) return;
        Match m = Regex.Match(s, @"^\[(\d)/4\]");
        string rest = " You can keep using your computer.";
        if (m.Success)
        {
            string[] what = { "Getting the installer.", "Getting Python, which FocusFilter runs on.",
                "Downloading the main parts. This is the longest step, please give it a few minutes.",
                "Checking that everything works." };
            int n = Math.Max(1, Math.Min(4, int.Parse(m.Groups[1].Value)));
            Status(Blue, "Installing, step " + n + " of 4", what[n - 1] + rest, true);
        }
        else if (s.StartsWith("Updating focusfilter")) Status(Blue, "Getting the newest version...", "This takes a moment.", true);
        else if (s.StartsWith("Repairing ") || s.StartsWith("The installation is damaged"))
            Status(Blue, "Repairing FocusFilter...", "Some of its files were damaged. This fixes itself.", true);
        else if (s.StartsWith("Installing the Microsoft Visual C++"))
            Status(Amber, "Please click Yes", "Windows asks if it may install a part made by Microsoft. FocusFilter needs it.", true);
    }

    void NewState(string s)
    {
        if (closing) return;
        // Over the video this window must not end up in the picture that is analysed. Without
        // a browser there is nothing to analyse, so it can be seen in screen sharing then.
        affinity = s == "loading" || s == "browser" ? 0u : 0x11u;
        SetWindowDisplayAffinity(Handle, affinity);
        if (s == "loading") ShowStartup();
        switch (s)
        {
            case "loading": Status(Blue, "Starting...", "This takes a few seconds.", true); break;
            case "browser": Status(Amber, "Open your stream", "Open it in Chrome, Edge or Firefox and press play.", false); break;
            case "looking": Status(Amber, "Looking for the video...", "Make sure it is playing and that no other window covers it.", true); break;
            case "waiting": Status(Blue, "Found the video", "Watching until it is sure that the show is on. Then it starts to block commercials.", true); break;
            case "watching": Status(Green, "On. Enjoy the show", "Commercials will be blocked. You can minimize this window.", false); break;
            case "ad": Status(Green, "Commercials: blocked", "The sound and the picture come back with the show.", false); break;
            case "frozen": Status(Amber, "The video stands still", "Nothing is blocked. FocusFilter goes on when the video does.", false); break;
            case "hidden": Status(Grey, "The video is not visible", "Nothing is blocked. FocusFilter goes on when you can see the video again.", false); break;
            case "paused": Status(Grey, "Paused", "Commercials are not blocked. Click Resume to go on.", false); break;
        }
        bool sees = s == "waiting" || s == "watching" || s == "ad" || s == "frozen";
        Buttons(s != "loading", s == "paused" ? "Resume" : "Pause", sees,
                s == "ad" ? "Wrong: the show is on" : "Wrong: this is an ad", null);
    }

    void Ended(int code)
    {
        if (closing) return;
        affinity = 0;
        SetWindowDisplayAffinity(Handle, 0);
        bool ran = running;
        if (code != 0) SoundOn();
        running = false;
        if (code == 0) { Close(); return; }   // replaced by a newer copy
        string why = problem == "" ? "Something went wrong." : problem;
        string head = ran ? "FocusFilter has stopped" : "FocusFilter could not start";
        Status(Red, head, why + (Program.FromSetup
            ? "\nClick Try again. If that does not help, restart the computer."
            : "\nCheck your internet connection and click Try again. It goes on where it stopped."), false);
        Buttons(false, "Pause", false, "", "Try again");
        steps.Visible = false;   // only what matters now
        Fit();
        if (!Visible) Balloon(head, "Commercials are not blocked now. Click here to open FocusFilter.", ToolTipIcon.Warning);
    }

    // The engine is gone. If that was during a break, it left the sound off.
    void SoundOn()
    {
        if (!blocking) return;
        blocking = false;
        Sound.On();
        Log("It ended during a break: the sound is on again.");
    }

    static void KillTree(Process p)
    {
        try
        {
            using (var k = Program.Hidden(Path.Combine(Environment.SystemDirectory, "taskkill.exe"), "/T /F /PID " + p.Id))
                k.WaitForExit(5000);
        }
        catch (Exception) { }
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        base.OnFormClosing(e);
        if (closing || e.Cancel) return;
        Process p = work;
        bool busy = p != null && !p.HasExited;
        if (busy && !running && !quitting && !Program.FromSetup && !Program.Installed && e.CloseReason == CloseReason.UserClosing &&
            MessageBox.Show(this, "FocusFilter is not installed completely yet. Stop now?\n\n" +
                "Next time it goes on where it stopped.", "FocusFilter", MessageBoxButtons.YesNo,
                MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
        {
            e.Cancel = true;
            return;
        }
        closing = true;
        Hide();
        tray.Visible = false;
        one.ReleaseMutex();      // starting it again now opens a new one
        if (!busy) return;
        bool clean = false;
        if (running && !p.HasExited)
        {
            press["quit"].Set();
            bool shutdown = e.CloseReason == CloseReason.WindowsShutDown;   // Windows waits 5 seconds
            clean = p.WaitForExit(shutdown ? 4000 : 15000);
            if (!clean && !shutdown) Program.StopRunning();
        }
        if (!p.HasExited) KillTree(p);   // still installing or updating: the next start goes on
        if (!clean || p.ExitCode != 0) SoundOn();
    }
}

// Removes everything: the installed copy, its Python, the shortcuts and the entry in
// Windows' list of apps.
static class Uninstaller
{
    const string Key = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\FocusFilter";

    // Where the setup puts FocusFilter
    static bool SetupCopyExists
    {
        get
        {
            return File.Exists(Path.Combine(Program.Env("FOCUSFILTER_APP", Path.Combine(Environment.GetFolderPath(
                Environment.SpecialFolder.LocalApplicationData), @"Programs\FocusFilter")), @"engine\engine.exe"));
        }
    }

    // What the setup installed, only the setup's own uninstaller removes
    static bool NotHere()
    {
        if (!Program.FromSetup) return false;
        if (!Program.Quiet) MessageBox.Show("To remove FocusFilter, open Windows Settings, choose Apps, then FocusFilter, then Uninstall.",
                                            "FocusFilter", MessageBoxButtons.OK, MessageBoxIcon.Information);
        return true;
    }

    public static int Ask()
    {
        if (NotHere()) return 1;
        if (MessageBox.Show("Remove FocusFilter from this computer?\n\n" + (SetupCopyExists
                ? "This removes only the old version. The new one stays."
                : "This also deletes its paintings and the corrections you made with F9."),
                "FocusFilter", MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
            return 1;
        // from a copy outside the folder that is about to go
        string copy = Path.Combine(Path.GetTempPath(), "FocusFilter-remove.exe");
        File.Copy(Program.Exe, copy, true);
        var info = new ProcessStartInfo(copy, "--uninstall-now");
        info.UseShellExecute = false;
        info.WorkingDirectory = Path.GetTempPath();
        Process.Start(info);
        return 0;
    }

    public static int Run()
    {
        if (NotHere()) return 1;
        string home = Path.GetFullPath(Program.Base).TrimEnd('\\');
        bool quiet = Program.Quiet;
        bool keep = SetupCopyExists;   // it uses the user folder in here, and has the shortcuts now
        try
        {
            // only ever our own folder
            if (!File.Exists(Path.Combine(home, @"app\installed.json")) || !File.Exists(Path.Combine(home, @"app\run.py")))
                throw new Exception("There is no complete FocusFilter in " + home + ".");
            Program.StopRunning();
            foreach (Process p in Process.GetProcesses())
            {
                try
                {
                    if (p.MainModule.FileName.StartsWith(home + "\\", StringComparison.OrdinalIgnoreCase))
                    {
                        p.Kill();
                        p.WaitForExit(5000);
                    }
                }
                catch (Exception) { }   // not ours to look at
            }
            for (int i = 0; ; i++)
            {
                try
                {
                    if (!keep) Delete(new DirectoryInfo(home));
                    else
                    {
                        foreach (DirectoryInfo d in new DirectoryInfo(home).GetDirectories())
                            if (!d.Name.Equals("user", StringComparison.OrdinalIgnoreCase)) Delete(d);
                        foreach (FileInfo f in new DirectoryInfo(home).GetFiles()) { f.Attributes = FileAttributes.Normal; f.Delete(); }
                    }
                    break;
                }
                catch (Exception) { if (i == 9) throw; Thread.Sleep(500); }
            }
            if (!keep) Startup.Set(false);
            if (!keep) foreach (string dir in new[] {
                Program.Env("FOCUSFILTER_DESKTOP", Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory)),
                Program.Env("FOCUSFILTER_DESKTOP", Environment.GetFolderPath(Environment.SpecialFolder.Programs)) })
            {
                string lnk = Path.Combine(dir, "FocusFilter.lnk");
                if (File.Exists(lnk)) File.Delete(lnk);
            }
            if (Program.Env("FOCUSFILTER_HOME", "") == "")
                Microsoft.Win32.Registry.CurrentUser.DeleteSubKeyTree(Key, false);
            if (!quiet) MessageBox.Show("FocusFilter has been removed.", "FocusFilter", MessageBoxButtons.OK, MessageBoxIcon.Information);
            return 0;
        }
        catch (Exception e)
        {
            if (!quiet) MessageBox.Show("FocusFilter could not be removed completely.\n\n" + e.Message, "FocusFilter",
                                        MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return 1;
        }
    }

    // Links to other folders are removed, never followed
    static void Delete(DirectoryInfo d)
    {
        if ((d.Attributes & FileAttributes.ReparsePoint) != 0) { d.Delete(); return; }
        foreach (DirectoryInfo x in d.GetDirectories()) Delete(x);
        foreach (FileInfo f in d.GetFiles())
        {
            f.Attributes = FileAttributes.Normal;
            f.Delete();
        }
        d.Delete();
    }
}
