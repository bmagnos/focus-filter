// The browser window. Any site, with uBlock Origin Lite inside and rules against pop-ups on
// top. ahead.js looks a few seconds ahead in the stream, and engine.exe (ahead.py) finds the
// commercials in what it sees.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text.RegularExpressions;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Timer = System.Windows.Forms.Timer;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

class BrowserWindow : Form
{
    readonly WebView2 web = new WebView2();
    readonly TextBox address = new TextBox();
    readonly Label status = new Label(), blockedText = new Label();
    readonly Panel top = new Panel(), blockedBar = new Panel(), newerBar = new Panel();
    readonly Label newerText = new Label();
    readonly Button open = new Button(), update = new Button();
    readonly string first;
    readonly Button wrong, pause, star, view, remove;
    readonly Timer nearTop = new Timer { Interval = 120 };
    bool clean;
    Process engine;
    bool covered, paused, stopping;
    readonly string user = App.User;
    string stream = "", now = "0", lead = "", note = "", state = "";
    CoreWebView2BrowserExtension blocker;
    string blockedUrl = "", typed = "";   // typed: the user asked for this one, redirects included
    int blocked;
    readonly float dpi;
    FormWindowState before;
    Rectangle old;

    int S(int x) { return (int)(x * dpi); }

    // Dark, slim toolbar. Icons from the Windows icon font.
    static readonly Color Dark = Color.FromArgb(27, 29, 34), Field = Color.FromArgb(16, 17, 20), Light = Color.FromArgb(226, 229, 235);
    const int BAR = 46;
    readonly ToolTip tips = new ToolTip();
    readonly Panel edge = new Panel();

    Button Tool(string text, string tip, int w, EventHandler click)
    {
        bool icon = text.Length == 1;
        var b = new Button { Text = text, Top = S(6), Width = S(w), Height = S(34), FlatStyle = FlatStyle.Flat, BackColor = Dark, ForeColor = Light, TabStop = false };
        if (icon) b.Font = new Font("Segoe MDL2 Assets", 11.5f);
        b.FlatAppearance.BorderSize = 0;
        b.FlatAppearance.MouseOverBackColor = Color.FromArgb(52, 56, 65);
        b.Click += click;
        tips.SetToolTip(b, tip);
        top.Controls.Add(b);
        return b;
    }

    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr window, int what, ref int value, int size);
    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        int yes = 1;
        DwmSetWindowAttribute(Handle, 20, ref yes, 4);     // dark title bar
    }

    public BrowserWindow(string url, WaitHandle show, WaitHandle quit)
    {
        first = url;
        using (Graphics g = CreateGraphics()) dpi = g.DpiX / 96f;
        Text = "FocusFilter";
        Font = new Font("Segoe UI", 10.5f);
        BackColor = Field;
        try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch (Exception) { }
        ClientSize = new Size(S(1100), S(720));
        StartPosition = FormStartPosition.CenterScreen;

        top.Dock = DockStyle.Top;
        top.Height = S(BAR);
        top.BackColor = Dark;
        var left = new[] {
            Tool("\uE72B", "Back", 38, delegate { if (web.CanGoBack) { typed = "back"; web.GoBack(); } }),
            Tool("\uE72C", "Load again", 38, delegate { typed = "reload"; web.Reload(); }),
            Tool("\uE80F", "Start page", 38, delegate { GoHome(); }) };
        star = Tool("\uE734", "Keep this site on the start page", 38, delegate { Star(); });
        view = Tool("\uE7F4", "Clean view: only the video (F10)", 38, delegate { ToPage("{\"look\":\"toggle\"}"); web.Focus(); });
        remove = Tool("\uE75C", "Remove things from this page by clicking them", 38, delegate { ToPage("{\"look\":\"remove\"}"); web.Focus(); });
        Button whole = Tool("\uE740", "Full screen (F11)", 38, delegate { byUser = true; FullScreen(); });
        pause = Tool("\uE769", "Stop blocking for now (F8)", 38, delegate { Pause(); });
        wrong = Tool("Wrong: this is an ad", "Tell the program that it is mistaken (F9)", 172, delegate { Wrong(); });
        wrong.BackColor = Color.FromArgb(52, 56, 65);
        web.KeyDown += Key;
        address.BorderStyle = BorderStyle.None;
        address.BackColor = Field;
        address.ForeColor = Light;
        edge.BackColor = Field;
        edge.Height = S(32);
        edge.Top = S(7);
        edge.Controls.Add(address);
        edge.Click += delegate { address.Focus(); };
        address.Enter += delegate { BeginInvoke((MethodInvoker)address.SelectAll); };
        address.KeyDown += delegate(object o, KeyEventArgs e)
        {
            if (e.KeyCode == Keys.Enter) { e.SuppressKeyPress = true; Go(address.Text); }
        };
        status.SetBounds(0, S(6), S(150), S(34));
        status.TextAlign = ContentAlignment.MiddleLeft;
        status.AutoEllipsis = true;
        Say("Starting", Color.Gray, "");
        top.Controls.Add(edge); top.Controls.Add(status);
        top.Resize += delegate
        {
            int x = S(6);
            foreach (Button b in left) { b.Left = x; x += b.Width + S(2); }
            edge.Left = x + S(6);
            x = top.Width - S(8);
            foreach (Control b in new Control[] { wrong, pause, whole, remove, view, status, star }) { x -= b.Width; b.Left = x; x -= S(b == wrong ? 8 : 2); }
            edge.Width = Math.Max(S(60), x - edge.Left);
            address.SetBounds(S(12), (edge.Height - address.Height) / 2, edge.Width - S(24), address.Height);
        };
        nearTop.Tick += delegate
        {
            if (!clean || full || App.Test != "") return;
            Point m = PointToClient(Cursor.Position);
            ShowBar(m.X >= 0 && m.X < ClientSize.Width && m.Y >= 0 && m.Y < S(top.Visible ? BAR + 12 : 8) && ContainsFocus);
        };
        nearTop.Start();

        blockedBar.Dock = DockStyle.Top;
        blockedBar.Height = S(40);
        blockedBar.BackColor = Color.FromArgb(66, 54, 28);
        blockedBar.Visible = false;
        blockedText.SetBounds(S(10), S(10), S(800), S(24));
        blockedText.ForeColor = open.ForeColor = Color.FromArgb(255, 226, 160);
        open.FlatStyle = FlatStyle.Flat;
        open.Text = "Open it anyway";
        open.AutoSize = true;
        open.Click += delegate { blockedBar.Visible = false; if (blockedUrl != "") Go(blockedUrl); };
        blockedBar.Controls.Add(blockedText); blockedBar.Controls.Add(open);
        blockedBar.Resize += delegate { open.Location = new Point(blockedBar.Width - open.Width - S(12), S(4)); };

        newerBar.Dock = DockStyle.Top;
        newerBar.Height = S(40);
        newerBar.BackColor = Color.FromArgb(30, 52, 92);
        newerBar.Visible = false;
        newerText.SetBounds(S(10), S(10), S(800), S(24));
        newerText.ForeColor = update.ForeColor = Color.White;
        update.FlatStyle = FlatStyle.Flat;
        update.AutoSize = true;
        update.Click += delegate { GetNewer(); };
        newerBar.Controls.Add(newerText); newerBar.Controls.Add(update);
        newerBar.Resize += delegate { update.Location = new Point(newerBar.Width - update.Width - S(12), S(4)); };

        web.Dock = DockStyle.Fill;
        web.DefaultBackgroundColor = Field;
        Controls.Add(web); Controls.Add(blockedBar); Controls.Add(newerBar); Controls.Add(top);
        asked.Tick += delegate
        {
            if (quit.WaitOne(0)) { Close(); return; }
            if (show.WaitOne(0)) Front();
            // it can stay open for days
            if (DateTime.UtcNow - checkedAt > TimeSpan.FromHours(12)) CheckForNewer();
        };
        asked.Start();
        if (App.Test != "")   // out of sight, silent, never in front
        {
            StartPosition = FormStartPosition.Manual;
            Location = new Point(-3000, 100);
            ShowInTaskbar = false;
        }
        Load += async delegate
        {
            string problem = null;
            try { await Begin(); }
            catch (WebView2RuntimeNotFoundException) { problem = "A part of Windows that FocusFilter needs is missing (Microsoft Edge WebView2). Please install FocusFilter again: that adds it."; }
            catch (Exception e) { problem = e.Message; }
            if (stopping) return;
            if (problem != null) { if (App.Test != "") { Log("problem " + problem); Close(); return; } Say("Problem", Color.Tomato, problem); MessageBox.Show(this, problem, "FocusFilter"); Log("problem " + problem); }
        };
    }

    static bool Silent { get { return App.Test == "1"; } }     // "2": a test of the sound itself
    static string Env(string name) { return Environment.GetEnvironmentVariable(name) ?? ""; }
    protected override bool ShowWithoutActivation { get { return App.Test != ""; } }

    async Task Begin()
    {
        CoreWebView2Environment.SetLoaderDllFolderPath(App.Parts);
        Directory.CreateDirectory(user);
        logFile = Path.Combine(user, "browser-log.txt");
        try { File.Delete(logFile); } catch (Exception) { }
        var options = new CoreWebView2EnvironmentOptions();
        options.AreBrowserExtensionsEnabled = true;
        if (App.Test != "")   // out of sight, but not asleep
            options.AdditionalBrowserArguments = "--disable-features=CalculateNativeWinOcclusion --disable-backgrounding-occluded-windows";
        var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(user, "browser"), options);
        for (int i = 0; ; i++)      // just closed: the last one may still hold the profile; or a virus scanner
        {
            bool busy = false;
            try { await web.EnsureCoreWebView2Async(env); }
            catch (COMException e) { if (i >= 20) throw; busy = true; Log("start failed: " + e.Message.Trim()); }
            if (!busy) break;
            await Task.Delay(1000);
            env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(user, "browser"), options);
        }
        CoreWebView2 c = web.CoreWebView2;

        // uBlock Origin Lite, unpacked next to this program
        // The profile remembers it: added again when an update brought another version of it.
        string ubol = Path.Combine(App.Parts, "ubol"), note = Path.Combine(user, "browser", "ublock.txt"), has = "";
        string brings = ubol + " " + Value(Regex.Replace(File.ReadAllText(Path.Combine(ubol, "manifest.json")), "\"\\s*:\\s*", "\":"), "version");
        try { has = File.ReadAllText(note); } catch (IOException) { }
        foreach (var x in await c.Profile.GetBrowserExtensionsAsync())
            if (x.Name.StartsWith("uBlock"))
            {
                if (has == brings) blocker = x; else await x.RemoveAsync();
            }
        if (blocker == null)
        {
            blocker = await c.Profile.AddBrowserExtensionAsync(ubol);
            File.WriteAllText(note, brings);
            Log("added " + brings);
        }
        if (blocker == null) throw new Exception("uBlock Origin Lite is missing. Please install again.");
        if (!blocker.IsEnabled) await blocker.EnableAsync(true);

        c.Profile.PreferredColorScheme = CoreWebView2PreferredColorScheme.Dark;
        c.SetVirtualHostNameToFolderMapping(HOST, Path.Combine(App.Parts, "start"), CoreWebView2HostResourceAccessKind.Deny);
        c.Settings.AreDefaultScriptDialogsEnabled = false;   // "Your PC is infected!"
        c.Settings.IsPasswordAutosaveEnabled = false;
        c.Settings.IsGeneralAutofillEnabled = false;
        c.Settings.IsStatusBarEnabled = false;
        c.NewWindowRequested += delegate(object o, CoreWebView2NewWindowRequestedEventArgs e)
        {
            e.Handled = true;
            Block("pop-up", e.Uri);
        };
        c.NavigationStarting += delegate(object o, CoreWebView2NavigationStartingEventArgs e)
        {
            if (typed != "" || Same(e.Uri, c.Source) || c.Source == "about:blank") return;
            e.Cancel = true;
            Block("jump to another site", e.Uri);
        };
        c.NavigationCompleted += delegate { typed = ""; stream = ""; note = ""; Status(); if (covered) Mute(false); if (picture != null) ToPage(picture); Log("loaded " + c.Source); };
        c.SourceChanged += delegate { if (!address.Focused) address.Text = OnStart ? "" : c.Source; ShowStar(); };
        c.DownloadStarting += delegate(object o, CoreWebView2DownloadStartingEventArgs e) { e.Cancel = true; e.Handled = true; Block("download", ""); };
        c.PermissionRequested += delegate(object o, CoreWebView2PermissionRequestedEventArgs e) { e.State = CoreWebView2PermissionState.Deny; };
        c.LaunchingExternalUriScheme += delegate(object o, CoreWebView2LaunchingExternalUriSchemeEventArgs e) { e.Cancel = true; Block("attempt to start another program", ""); };
        c.ContainsFullScreenElementChanged += delegate { byPage = c.ContainsFullScreenElement; if (!byPage) byUser = false; FullScreen(); };
        c.WebMessageReceived += delegate(object o, CoreWebView2WebMessageReceivedEventArgs e) { if (e.Source.StartsWith(START)) FromStart(e.TryGetWebMessageAsString()); else FromPage(e.TryGetWebMessageAsString()); };
        await c.AddScriptToExecuteOnDocumentCreatedAsync(File.ReadAllText(Path.Combine(App.Parts, "ahead.js")));
        await c.AddScriptToExecuteOnDocumentCreatedAsync(File.ReadAllText(Path.Combine(App.Parts, "clean.js")));
        c.IsMuted = Silent;
        Log("uBlock " + (blocker != null ? blocker.Name + " on=" + blocker.IsEnabled : "missing"));
        if (stopping) return;
        StartEngine();
        if (App.Test != "") Steps(Env("FOCUSFILTER_BROWSER_STEPS"));
        Status();
        if (first != "") Go(first); else GoHome();
    }

    // Tests: "24000 full;26000 shot C:\\x.png;27000 wrong", milliseconds after the start
    async void Steps(string list)
    {
        var clock = Stopwatch.StartNew();
        CoreWebView2 c = web.CoreWebView2;
        foreach (string step in list.Split(new[] { ';' }, StringSplitOptions.RemoveEmptyEntries))
        {
            string[] p = step.Split(new[] { ' ' }, 3);
            int wait = int.Parse(p[0]) - (int)clock.ElapsedMilliseconds;
            if (wait > 0) await Task.Delay(wait);
            Log("step " + step);
            if (p[1] == "full") await c.CallDevToolsProtocolMethodAsync("Runtime.evaluate", "{\"userGesture\":true,\"expression\":\"v.requestFullscreen()\"}");
            else if (p[1] == "unfull") await c.CallDevToolsProtocolMethodAsync("Runtime.evaluate", "{\"expression\":\"document.exitFullscreen()\"}");
            else if (p[1] == "mouse") await c.CallDevToolsProtocolMethodAsync("Input.dispatchMouseEvent", "{\"type\":\"mouseMoved\",\"x\":300,\"y\":" + p[2] + "}");
            else if (p[1] == "click") foreach (string kind in new[] { "mouseMoved", "mousePressed", "mouseReleased" })
                await c.CallDevToolsProtocolMethodAsync("Input.dispatchMouseEvent", "{\"type\":\"" + kind + "\",\"button\":\"left\",\"clickCount\":1,\"x\":" + p[2].Split(',')[0] + ",\"y\":" + p[2].Split(',')[1] + "}");
            else if (p[1] == "js") Log("js " + await web.ExecuteScriptAsync(p[2]));
            else if (p[1] == "go") Go(p[2]);
            else if (p[1] == "home") GoHome();
            else if (p[1] == "star") Star();
            else if (p[1] == "bar") ShowBar(p[2] == "on");
            else if (p[1] == "look") ToPage("{\"look\":\"" + p[2] + "\"}");
            else if (p[1] == "wrong") Wrong();
            else if (p[1] == "pause") Pause();
            else if (p[1] == "update") GetNewer();
            else if (p[1] == "close") Close();
            else if (p[1] == "shot")
            {
                using (var b = new Bitmap(ClientSize.Width, ClientSize.Height))
                using (var ms = new MemoryStream())
                {
                    await c.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, ms);
                    using (Graphics g = Graphics.FromImage(b)) using (Image page = Image.FromStream(ms)) g.DrawImage(page, web.Bounds);
                    if (top.Visible) top.DrawToBitmap(b, top.Bounds);
                    b.Save(p[2]);
                }
            }
        }
    }

    void Go(string url)
    {
        url = url.Trim();
        if (url == "" || web.CoreWebView2 == null) return;
        if (!Regex.IsMatch(url, "^[a-z]+://", RegexOptions.IgnoreCase))
            url = url.Contains(".") && !url.Contains(" ") ? "https://" + url : "https://duckduckgo.com/?q=" + Uri.EscapeDataString(url);
        if (!Regex.IsMatch(url, "^https?://", RegexOptions.IgnoreCase)) return;
        typed = url;
        blockedBar.Visible = false;
        try { web.CoreWebView2.Navigate(url); } catch (ArgumentException) { Say("Not an address", Color.Goldenrod, ""); }
        web.Focus();
    }

    // The last two parts of the name, three for the likes of .co.uk
    static string SiteOf(string url)
    {
        Uri u;
        if (!Uri.TryCreate(url, UriKind.Absolute, out u) || (u.Scheme != "http" && u.Scheme != "https")) return "?" + url;
        string[] p = u.Host.ToLowerInvariant().Split('.');
        int n = p.Length > 2 && p[p.Length - 1].Length == 2 && p[p.Length - 2].Length <= 3 ? 3 : 2;
        return u.HostNameType != UriHostNameType.Dns || p.Length <= n ? u.Host : string.Join(".", p, p.Length - n, n);
    }

    static bool Same(string a, string b) { return SiteOf(a) == SiteOf(b); }

    void Block(string what, string url)
    {
        blocked++;
        blockedUrl = url.StartsWith("http") ? url : "";
        blockedText.Text = "Blocked a " + what + (blockedUrl != "" ? " to " + SiteOf(url) : "") + ".   " + blocked + " so far.";
        open.Visible = blockedUrl != "";
        blockedBar.Visible = !full && !clean;
        Log("blocked " + what + " " + url);
    }

    // Full screen, asked for by the page (the player's own button) or by F11 and our button.
    // The whole window fills the monitor either way: no title bar, no taskbar.
    bool byPage, byUser, full;
    void FullScreen()
    {
        bool on = byPage || byUser;
        if (on == full) return;
        full = on;
        SuspendLayout();
        if (on)
        {
            before = WindowState;
            WindowState = FormWindowState.Normal;
            old = Bounds;
            Rectangle screen = Screen.FromControl(this).Bounds;
            if (App.Test != "") screen.X = -3000;
            FormBorderStyle = FormBorderStyle.None;
            Bounds = screen;
        }
        else
        {
            FormBorderStyle = FormBorderStyle.Sizable;
            Bounds = old;
            WindowState = before;
        }
        top.Visible = !on && !clean;
        blockedBar.Visible = false;
        ShowNewer();
        ResumeLayout();
        web.Focus();
        Log("full screen " + on + " window " + Bounds + " page " + web.Bounds);
    }

    void Key(object o, KeyEventArgs e)
    {
        if (e.KeyCode == Keys.F11) byUser = !byUser;
        else if (e.KeyCode == Keys.F10) { ToPage("{\"look\":\"toggle\"}"); e.Handled = true; return; }
        else if (e.KeyCode == Keys.F9) { Wrong(); e.Handled = true; return; }
        else if (e.KeyCode == Keys.F8) { Pause(); e.Handled = true; return; }
        else if (e.KeyCode == Keys.Escape && byUser && !byPage) byUser = false;
        else return;
        e.Handled = true;
        FullScreen();
    }

    static string Value(string text, string name)
    {
        Match m = Regex.Match(text, "\"" + name + "\":(\"([^\"]*)\"|[-0-9.a-z]+)");
        return !m.Success ? "" : m.Groups[2].Success ? m.Groups[2].Value : m.Groups[1].Value;
    }

    // ---- the detector (ahead.py): early frames in, cuts out
    DateTime engineStarted;
    void StartEngine()
    {
        engineStarted = DateTime.UtcNow;
        var info = new ProcessStartInfo(App.Engine);
        info.UseShellExecute = false;
        info.CreateNoWindow = true;
        info.WorkingDirectory = Path.GetDirectoryName(App.Engine);
        info.RedirectStandardInput = info.RedirectStandardOutput = info.RedirectStandardError = true;
        info.EnvironmentVariables["FOCUSFILTER_USER"] = user;
        info.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
        engine = new Process { StartInfo = info, EnableRaisingEvents = true };
        engine.OutputDataReceived += delegate(object o, DataReceivedEventArgs e) { if (e.Data != null) Post(delegate { FromEngine(e.Data); }); };
        engine.ErrorDataReceived += delegate(object o, DataReceivedEventArgs e) { if (e.Data != null) Log("engine: " + e.Data); };
        engine.Exited += delegate { Post(EngineGone); };
        engine.Start();
        engine.PriorityClass = ProcessPriorityClass.BelowNormal;
        engine.BeginOutputReadLine();
        engine.BeginErrorReadLine();
    }

    // Never leave a video covered or silent. Once in a while it may start again by itself.
    void EngineGone()
    {
        Log("engine ended");
        state = "stopped";
        ToPage("{\"clear\":1}");
        Mute(false);
        if (DateTime.UtcNow - engineStarted < TimeSpan.FromMinutes(1)) return;
        lock (gate) { orders.Clear(); frame = null; writing = false; }
        state = "";
        StartEngine();
        if (paused) ToEngine("{\"cmd\":\"pause\",\"on\":true}", false);
        Status();
    }

    // ---- newer versions: found in the background, installed only after a click
    readonly Timer asked = new Timer { Interval = 250 };
    DateTime checkedAt;
    string newer;
    bool updating;

    void CheckForNewer()
    {
        checkedAt = DateTime.UtcNow;
        Updater.CheckInBackground(delegate(string v) { Post(delegate
        {
            if (updating) return;
            newer = v;
            Log("newer version " + v);
            Newer("A new version of FocusFilter is ready. Updating takes about a minute.", "Update", true);
        }); });
    }

    void Newer(string text, string button, bool canClick)
    {
        newerText.Text = text;
        update.Text = button;
        update.Enabled = canClick;
        ShowNewer();
    }

    void ShowNewer() { newerBar.Visible = newer != null && !full && !clean; }

    void GetNewer()
    {
        if (updating || newer == null) return;
        updating = true;
        string v = newer;
        Newer("Getting the new version...", "Update", false);
        Task.Run(delegate
        {
            string error = null;
            bool ok = false;
            try { ok = Updater.DownloadAndRun(v, delegate(int n) { Post(delegate { Newer("Getting the new version: " + n + " %", "Update", false); }); }, out error); }
            catch (Exception e) { error = e.Message; }
            Post(delegate
            {
                updating = false;
                if (ok) { Close(); return; }      // the setup waits for that, and opens the new one
                Log("update: " + error);
                Newer("The update did not work. Please try again later.", "Try again", true);
            });
        });
    }

    void Front()
    {
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        if (App.Test == "") Activate();
    }

    void Post(MethodInvoker what)
    {
        try { if (!stopping && !IsDisposed) BeginInvoke(what); } catch (InvalidOperationException) { }
    }

    // Written from another thread: a slow detector must not hold up the window. When it is
    // behind, the newest frame replaces the waiting one.
    readonly object gate = new object();
    readonly Queue<string> orders = new Queue<string>();
    string frame;
    bool writing;
    void ToEngine(string line, bool isFrame)
    {
        if (engine == null || engine.HasExited) return;
        lock (gate)
        {
            if (isFrame) frame = line; else orders.Enqueue(line);
            if (writing) return;
            writing = true;
        }
        Task.Run(delegate
        {
            try
            {
                while (true)
                {
                    string x;
                    lock (gate)
                    {
                        x = orders.Count > 0 ? orders.Dequeue() : frame;
                        if (x == frame) frame = null;
                        if (x == null) { writing = false; return; }
                    }
                    engine.StandardInput.WriteLine(x);
                    engine.StandardInput.Flush();
                }
            }
            catch (Exception) { }     // it ended; Exited deals with that
        });
    }

    string picture;     // the one for the next break, for pages that load later
    void FromEngine(string line)
    {
        if (line.StartsWith("{\"picture\"")) { picture = line; ToPage(line); return; }
        Log("engine " + line);
        if (Value(line, "cut") != "") ToPage(line);
        string s = Value(line, "state");
        if (s != "") { state = s; Status(); }
    }

    void ToPage(string text)
    {
        try { if (web.CoreWebView2 != null) web.CoreWebView2.PostWebMessageAsJson(text); } catch (InvalidOperationException) { }
    }

    void Mute(bool on)
    {
        covered = on;
        if (web.CoreWebView2 != null) web.CoreWebView2.IsMuted = on || Silent;
        wrong.Text = on ? "Wrong: the show is on" : "Wrong: this is an ad";
        Status();
    }

    void Wrong()
    {
        if (stream != "") ToEngine("{\"cmd\":\"wrong\",\"s\":\"" + stream + "\",\"now\":" + now + ",\"shown\":" + (covered ? "true" : "false") + "}", false);
    }

    void Pause()
    {
        paused = !paused;
        pause.Text = paused ? "\uE768" : "\uE769";
        tips.SetToolTip(pause, paused ? "Block commercials again (F8)" : "Stop blocking for now (F8)");
        Status();
        ToEngine("{\"cmd\":\"pause\",\"on\":" + (paused ? "true" : "false") + "}", false);
        if (paused) ToPage("{\"clear\":1}");
    }

    string saidLast;
    void Say(string s, Color color, string more)
    {
        status.Text = "\u25CF " + s;
        status.ForeColor = color;
        tips.SetToolTip(status, more == "" ? s : more);
        if (s != saidLast) { saidLast = s; Log("status: " + s + (note != "" ? " (" + note + ")" : "")); }
    }

    void Status()
    {
        string sees = lead != "" ? " It sees " + lead + " s ahead." : "";
        if (state == "stopped") Say("Stopped", Color.Tomato, "The detector stopped. Close this window and open it again.");
        else if (paused) Say("Paused", Color.Gray, "Commercials are not blocked.");
        else if (note == "copy-protected") Say("Protected video", Color.Goldenrod, "Commercials can't be blocked on copy-protected video.");
        else if (note != "") Say("Can't block here", Color.Goldenrod, "Commercials can't be blocked on this player yet (" + note + ").");
        else if (stream == "") Say("No video yet", Color.Gray, "Open your stream and press play.");
        else if (covered) Say("Ad blocked", Color.CornflowerBlue, "A commercial break is covered and muted." + sees);
        else if (state == "waiting") Say("Getting ready", Color.Goldenrod, "Found the video. Watching until it is sure that the show is on." + sees);
        else Say("On", Color.MediumSeaGreen, "Commercials will be blocked." + sees);
    }

    // ---- clean view: the toolbar lies over the page and only shows with the mouse at the top
    void View(bool on)
    {
        if (on == clean) return;
        clean = on;
        view.ForeColor = on ? Color.CornflowerBlue : Light;
        blockedBar.Visible = false;
        if (on)
        {
            top.Dock = DockStyle.None;
            top.SetBounds(0, 0, ClientSize.Width, S(BAR));
            top.Anchor = AnchorStyles.Left | AnchorStyles.Right | AnchorStyles.Top;
            top.BringToFront();
            top.Visible = false;
        }
        else
        {
            top.Dock = DockStyle.Top;
            Controls.SetChildIndex(web, 0); Controls.SetChildIndex(blockedBar, 1); Controls.SetChildIndex(newerBar, 2); Controls.SetChildIndex(top, 3);
            top.Visible = !full;
        }
        ShowNewer();
        Log("view " + (on ? "clean" : "page"));
    }

    void ShowBar(bool on) { if (top.Visible != on) { top.Visible = on; if (on) top.BringToFront(); } }

    // ---- start page: the user's own sites, in <user folder>\sites.json
    const string HOST = "start.focusfilter.example", START = "https://" + HOST + "/";
    readonly JavaScriptSerializer json = new JavaScriptSerializer();
    public class Kept { public string name { get; set; } public string url { get; set; } }
    List<Kept> kept;

    bool OnStart { get { return web.CoreWebView2 != null && web.CoreWebView2.Source.StartsWith(START); } }
    void GoHome() { if (web.CoreWebView2 == null) return; typed = "home"; blockedBar.Visible = false; web.CoreWebView2.Navigate(START + "start.html"); }

    List<Kept> Sites()
    {
        if (kept != null) return kept;
        try { kept = json.Deserialize<List<Kept>>(File.ReadAllText(Path.Combine(user, "sites.json"))); } catch (Exception) { }
        kept = kept ?? new List<Kept>();
        kept.RemoveAll(k => k == null || string.IsNullOrEmpty(k.name) || string.IsNullOrEmpty(k.url));
        return kept;
    }

    void Keep()
    {
        try { File.WriteAllText(Path.Combine(user, "sites.json"), json.Serialize(kept)); } catch (IOException) { }
        ShowStar();
        if (OnStart) ToPage(json.Serialize(new Dictionary<string, object> { { "sites", kept } }));
    }

    void ShowStar()
    {
        bool have = web.CoreWebView2 != null && Sites().Exists(k => k.url == web.CoreWebView2.Source);
        star.Text = have ? "\uE735" : "\uE734";
        star.ForeColor = have ? Color.Gold : Light;
        star.Enabled = !OnStart;
    }

    void Star()
    {
        if (web.CoreWebView2 == null || OnStart) return;
        string url = web.CoreWebView2.Source;
        if (!url.StartsWith("http")) return;
        if (Sites().RemoveAll(k => k.url == url) == 0) kept.Add(new Kept { name = SiteOf(url), url = url });
        Keep();
    }

    void FromStart(string text)
    {
        Dictionary<string, object> m;
        try { m = json.Deserialize<Dictionary<string, object>>(text); } catch (Exception) { return; }
        if (m == null) return;
        if (m.ContainsKey("hello")) { Sites(); Keep(); }
        else if (m.ContainsKey("go")) Go(m["go"] as string ?? "");
        else if (m.ContainsKey("drop")) { Sites().RemoveAll(k => k.url == m["drop"] as string); Keep(); }
        else if (m.ContainsKey("rename"))
        {
            string name = ((m["name"] as string) ?? "").Trim();
            foreach (Kept k in Sites()) if (k.url == m["rename"] as string && name != "") k.name = name.Length > 40 ? name.Substring(0, 40) : name;
            Keep();
        }
    }

    static bool Number(string s) { return Regex.IsMatch(s, "^-?[0-9]{1,12}(\\.[0-9]{1,6})?$"); }

    // From the page, so not to be trusted: only plain numbers, names and base64 go on
    int messages;
    void FromPage(string text)
    {
        if (text == null || text.Length > 400000) return;
        string look = Value(text, "view");
        if (look != "") { View(look == "clean"); return; }
        string s = Value(text, "s"), t = Value(text, "now"), mute = Value(text, "mute");
        if (!Regex.IsMatch(s, "^[a-z0-9]{1,20}$") || !Number(t)) return;
        now = t;
        if (mute != "") { Log("cover " + mute + " at " + t); Mute(mute == "true"); return; }
        if (stream != s) { if (covered) Mute(false); stream = s; }
        string sound = Value(text, "sound"), heard = Value(text, "heard");
        if (sound != "")
        {
            if (Number(heard) && Regex.IsMatch(sound, "^[A-Za-z0-9+/=]+$"))
                ToEngine("{\"s\":\"" + s + "\",\"heard\":" + heard + ",\"sound\":\"" + sound + "\"}", false);
            return;
        }
        note = Value(text, "note"); if (note.Length > 60) note = note.Substring(0, 60);
        lead = Number(Value(text, "lead")) ? Value(text, "lead") : "";
        string at = Value(text, "at"), p = Value(text, "picture");
        if (Number(at) && Regex.IsMatch(p, "^[A-Za-z0-9+/=]+$"))
            ToEngine("{\"s\":\"" + s + "\",\"at\":" + at + ",\"jpeg\":\"" + p + "\"}", true);
        if (++messages % 8 == 0)
        {
            Status();
            Log("video " + Regex.Replace(text, "\"picture\":\"[^\"]*\",?", ""));
        }
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        base.OnFormClosing(e);
        stopping = true;
        try { if (engine != null && !engine.HasExited) { engine.StandardInput.Close(); if (!engine.WaitForExit(2000)) engine.Kill(); } } catch (Exception) { }
    }

    // For finding out later what went wrong; stays on this computer, started anew each time.
    static string logFile;
    static readonly object logGate = new object();
    static void Log(string s)
    {
        string f = Env("FOCUSFILTER_BROWSER_LOG");
        if (f == "") { f = logFile; if (s.StartsWith("video ") && !s.Contains("\"back\"")) return; }
        if (string.IsNullOrEmpty(f)) return;
        lock (logGate) try { File.AppendAllText(f, DateTime.Now.ToString("HH:mm:ss.f ") + s + "\r\n"); } catch (Exception) { }
    }
}
