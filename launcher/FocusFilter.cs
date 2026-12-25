// FocusFilter.exe: the program people see. The same file installs, runs and removes
// FocusFilter. It shows one window with instructions and the current state, and runs
// start.ps1 (which installs, updates and starts run.py) hidden behind it. Closing the
// window stops everything.
//
// start.ps1 normally sits in the same folder. If it is missing or cut off, for example when
// only this file was downloaded, a good copy is fetched from GitHub.
//
//   FocusFilter.exe                 the window; run.py options are passed on
//   FocusFilter.exe --setup-only    no window: install or update, then exit (also --help)
//   FocusFilter.exe --uninstall     remove it (Windows' list of apps uses this)
//
// Rebuild with launcher\build.ps1.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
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
[assembly: AssemblyVersion("2.0.0.0")]

static class Program
{
    const string LastLine = "# end of start.ps1";
    public static readonly string Exe = Application.ExecutablePath;
    public static readonly string Base = Env("FOCUSFILTER_HOME",
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".focusfilter"));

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

    // start.ps1 without a window of its own. Every line it prints goes to `line`.
    public static Process Start(IEnumerable<string> args, Action<string> line, IDictionary<string, string> env)
    {
        string script = Script();
        var a = new StringBuilder("-NoProfile -NonInteractive -ExecutionPolicy Bypass -File " + Quote(script));
        foreach (string x in args) a.Append(' ').Append(Quote(x));
        var info = new ProcessStartInfo(
            Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"), a.ToString());
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.WorkingDirectory = Path.GetDirectoryName(script);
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
        return Process.Start(info);
    }

    // Stops every running copy the careful way: the sound comes back on
    public static void StopRunning()
    {
        string py = Path.Combine(Base, @"env\Scripts\python.exe");
        string stop = Path.Combine(Base, @"app\replace_old.py");
        if (!File.Exists(py) || !File.Exists(stop)) return;
        try { using (var p = Hidden(py, Quote(stop))) p.WaitForExit(30000); }
        catch (Exception) { }
    }

    [DllImport("user32.dll")] static extern bool AllowSetForegroundWindow(int pid);

    [STAThread]
    static int Main(string[] args)
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        if (Array.IndexOf(args, "--uninstall") >= 0) return Uninstaller.Ask();
        if (Array.IndexOf(args, "--uninstall-now") >= 0) return Uninstaller.Run();
        if (Array.IndexOf(args, "--setup-only") >= 0 || Array.IndexOf(args, "--help") >= 0)
        {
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
        string id = "Local\\FocusFilter-" + BitConverter.ToString(
            MD5.Create().ComputeHash(Encoding.UTF8.GetBytes(Exe.ToLowerInvariant()))).Replace("-", "");
        bool first;
        using (var show = new EventWaitHandle(false, EventResetMode.AutoReset, id + "-show"))
        using (var one = new Mutex(true, id, out first))
        {
            if (!first)
            {
                AllowSetForegroundWindow(-1);
                show.Set();
                return 0;
            }
            Application.Run(new MainWindow(args, show, one));
        }
        return 0;
    }
}

class MainWindow : Form
{
    [DllImport("user32.dll")] static extern bool SetWindowDisplayAffinity(IntPtr hwnd, uint how);

    static readonly Color Ink = Color.FromArgb(32, 36, 44), Navy = Color.FromArgb(24, 38, 66),
        Green = Color.FromArgb(28, 122, 70), Blue = Color.FromArgb(36, 92, 164),
        Amber = Color.FromArgb(168, 98, 8), Red = Color.FromArgb(170, 44, 40), Grey = Color.FromArgb(92, 98, 110);

    readonly string[] args;
    readonly EventWaitHandle show;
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
    Label title;
    Control steps, buttons;
    Process work;
    StreamWriter log;
    string problem = "";
    bool running;      // run.py is up: it must be asked to stop, so it turns the sound on
    bool closing;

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

    public MainWindow(string[] args, EventWaitHandle show, Mutex one)
    {
        this.args = args;
        this.show = show;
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
            string f = Path.Combine(Program.Base, "log.txt");
            if (File.Exists(f)) try { Process.Start("notepad.exe", Program.Quote(f)); } catch (Exception) { }
        };

        timer.Interval = 250;
        timer.Tick += delegate { if (show.WaitOne(0)) Front(); };
        timer.Start();
        IntPtr made = Handle;   // needed before the first line of output arrives

        if (Program.Installed) Begin(); else Welcome();
        Rectangle area = Screen.PrimaryScreen.WorkingArea;
        StartPosition = FormStartPosition.Manual;
        Location = Program.Installed   // out of the way of the video
            ? new Point(area.Right - Width - S(12), area.Bottom - Height - S(12))
            : new Point(area.Left + (area.Width - Width) / 2, Math.Max(area.Top, area.Top + (area.Height - Height) / 2));
    }

    // The overlay stays on top of everything, except of this window while it is in use
    protected override void OnActivated(EventArgs e) { base.OnActivated(e); TopMost = true; }
    protected override void OnDeactivate(EventArgs e) { base.OnDeactivate(e); TopMost = false; }

    void Front()
    {
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        Show();
        Activate();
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
        title.Text = head;
        steps = list;
        page.Controls.Add(title);
        if (withBox) page.Controls.Add(box);
        page.Controls.Add(steps);
        page.Controls.Add(buttons);
        foot.Text = footer;
        page.Controls.Add(foot);
        if (withBox) page.Controls.Add(details);
        ResumeLayout();
        Fit();
    }

    void Fit()
    {
        page.PerformLayout();
        ClientSize = page.PreferredSize;
        Rectangle area = Screen.FromControl(this).WorkingArea;   // grew: stay on the screen
        if (Bottom > area.Bottom) Top = Math.Max(area.Top, area.Bottom - Height);
    }

    void Status(Color color, string head, string text, bool busy)
    {
        box.BackColor = color;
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

    void Buttons(bool canPause, string pauseText, bool canCorrect, string wrongText, string mainText)
    {
        pause.Visible = wrong.Visible = mainText == null;
        main.Visible = mainText != null;
        if (mainText != null) main.Text = mainText;
        pause.Enabled = canPause;
        pause.Text = pauseText;
        wrong.Enabled = canCorrect;
        wrong.Text = wrongText;
    }

    void Welcome()
    {
        Buttons(false, "Pause", false, "", "Install FocusFilter");
        Arrange("Welcome to FocusFilter", List(this, "It hides the commercials in the streams you watch.", new[] {
            "Click the green button. FocusFilter downloads what it needs. That takes 2 to 10 minutes and 1 GB of space.",
            "It starts by itself when it is ready, and puts a FocusFilter picture on your desktop.",
            "Next time, just double-click that picture." }), false,
            "You can remove it at any time in Windows under Settings, Apps.");
    }

    void HowTo()
    {
        Buttons(false, "Pause", false, "Wrong: this is an ad", null);
        Status(Blue, "Getting ready...", Program.Installed ? "Checking for a newer version. This takes a few seconds."
            : "Starting the installation. You can keep using your computer.", true);
        Arrange("FocusFilter", List(this, "How to use it", new[] {
            "Open your stream in Chrome, Edge or Firefox and press play.",
            "Leave FocusFilter open. It finds the video by itself and watches the show for about 15 seconds first.",
            "When commercials start, it turns the sound off and shows a painting. When the show is back, so are the picture and the sound.",
            "If it gets it wrong, click the blue button below, or press F9." }), true,
            "To stop FocusFilter, close this window.");
    }

    void Begin()
    {
        problem = "";
        running = false;
        HowTo();
        try
        {
            Directory.CreateDirectory(Program.Base);
            if (log != null) log.Dispose();
            log = new StreamWriter(Path.Combine(Program.Base, "log.txt"), false, new UTF8Encoding(false));
            log.AutoFlush = true;
        }
        catch (Exception) { log = null; }   // another copy writes it
        var env = new Dictionary<string, string>();
        env["FOCUSFILTER_UI"] = Process.GetCurrentProcess().Id.ToString();
        env["FOCUSFILTER_UI_HWND"] = Handle.ToInt64().ToString();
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
        if (s.StartsWith("@ui ")) running = true;
        try { lock (args) if (log != null) log.WriteLine(s); } catch (Exception) { }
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
        SetWindowDisplayAffinity(Handle, s == "loading" || s == "browser" ? 0u : 0x11u);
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
        SetWindowDisplayAffinity(Handle, 0);
        running = false;
        if (code == 0) { Close(); return; }   // replaced by a newer copy
        string why = problem == "" ? "Something went wrong." : problem;
        Status(Red, "FocusFilter could not start", why +
            "\nCheck your internet connection and click Try again. It goes on where it stopped.", false);
        Buttons(false, "Pause", false, "", "Try again");
        Fit();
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
        if (busy && !running && !Program.Installed && e.CloseReason == CloseReason.UserClosing &&
            MessageBox.Show(this, "FocusFilter is not installed completely yet. Stop now?\n\n" +
                "Next time it goes on where it stopped.", "FocusFilter", MessageBoxButtons.YesNo,
                MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.Yes)
        {
            e.Cancel = true;
            return;
        }
        closing = true;
        Hide();
        one.ReleaseMutex();      // starting it again now opens a new one
        if (!busy || p.HasExited) return;
        if (running)
        {
            press["quit"].Set();
            int wait = e.CloseReason == CloseReason.WindowsShutDown ? 4000 : 15000;
            if (!p.WaitForExit(wait)) Program.StopRunning();
        }
        if (!p.HasExited) KillTree(p);   // still installing or updating: the next start goes on
    }
}

// Removes everything: the installed copy, its Python, the shortcuts and the entry in
// Windows' list of apps.
static class Uninstaller
{
    const string Key = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\FocusFilter";

    public static int Ask()
    {
        if (MessageBox.Show("Remove FocusFilter from this computer?\n\nThis also deletes its paintings and the corrections you made with F9.",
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
        string home = Path.GetFullPath(Program.Base).TrimEnd('\\');
        bool quiet = Program.Env("FOCUSFILTER_QUIET", "") != "";   // for tests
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
                try { Delete(new DirectoryInfo(home)); break; }
                catch (Exception) { if (i == 9) throw; Thread.Sleep(500); }
            }
            foreach (string dir in new[] {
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
