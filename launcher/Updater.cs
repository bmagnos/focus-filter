// New versions from GitHub Releases. Used by FocusFilter.exe, and by start.ps1 to move
// an installation from before there were releases.
//
// A release has two files: FocusFilter-Setup.exe and FocusFilter-Setup.exe.sha256. The setup
// is only started if its size and SHA-256 are right and everything came over HTTPS from
// GitHub's own hosts. Whatever goes wrong while looking for a version is silent.
//
// For tests, FOCUSFILTER_RELEASES replaces the address that releases are looked up under:
// http://127.0.0.1:<port> or http://localhost:<port>, nothing else.
//
// C# 5: it is built with the compiler that is part of Windows.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;

public static class Updater
{
    const string Repo = "bmagnos/focus-filter";
    const string SetupName = "FocusFilter-Setup.exe";
    const string Silent = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS=no /RELAUNCH=1";
    const string TempName = "FocusFilter-update-";
    const long MaxSetup = 2000L * 1024 * 1024;
    static readonly string[] Hosts = { "api.github.com", "github.com",
        "objects.githubusercontent.com", "release-assets.githubusercontent.com" };

    // A checked setup. The file can't be changed or replaced until Release or Dispose.
    public sealed class Setup : IDisposable
    {
        public string Version { get; internal set; }
        public string File { get; internal set; }
        internal FileStream Hold;

        public void Release() { if (Hold != null) { Hold.Dispose(); Hold = null; } }

        public void Dispose()
        {
            Release();
            if (File != null) RemoveFolder(Path.GetDirectoryName(File));
        }
    }

    class Found
    {
        public Version Version;
        public string SetupUrl, HashUrl;
        public long Size;
    }

    // From the file VERSION next to the exe
    public static string Current
    {
        get
        {
            try
            {
                string s = File.ReadAllText(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "VERSION")).Trim();
                if (Parse(s) != null) return s;
            }
            catch (Exception) { }
            return "0.0.0";
        }
    }

    // Calls found(number), on a thread of its own, if there is a newer version
    public static void CheckInBackground(Action<string> found)
    {
        var t = new Thread(delegate()
        {
            try
            {
                RemoveLeftovers();
                Found f = Latest();
                if (f.Version > Parse(Current)) found(f.Version.ToString());
            }
            catch (Exception) { }
        });
        t.IsBackground = true;
        t.Start();
    }

    // Downloads the newest release (normally the version that was found), checks it and
    // starts its setup. The caller must exit right after true.
    public static bool DownloadAndRun(string version, Action<int> percent, out string error)
    {
        error = null;
        Setup s = null;
        try
        {
            s = Download(Current, percent);
            var info = new ProcessStartInfo(s.File, Silent);
            info.UseShellExecute = false;
            info.WorkingDirectory = Path.GetTempPath();
            using (Process.Start(info)) { }
            s.Release();
            return true;
        }
        catch (Exception e)
        {
            if (s != null) s.Dispose();
            error = e is WebException ? "The download did not work. Check the internet connection and try again."
                : e is InvalidDataException ? e.Message
                : "The update could not be installed (" + e.Message + ").";
            return false;
        }
    }

    // The newest release's setup, downloaded and checked. Throws on any problem, also when
    // the release isn't newer than the given version.
    public static Setup Download(string newerThan, Action<int> percent)
    {
        RemoveLeftovers();
        Found f = Latest();
        if (f.Version <= (Parse(newerThan) ?? new Version(0, 0, 0)))
            throw new InvalidDataException("There is no newer version.");
        Match want = Regex.Match(Encoding.ASCII.GetString(Read(f.HashUrl, 1024)),
                                 @"^([0-9a-fA-F]{64})[ \t]+\*?" + Regex.Escape(SetupName) + @"\s*$");
        if (!want.Success) throw new InvalidDataException("The update's checksum is missing or damaged.");

        string dir = Path.Combine(Path.GetTempPath(), TempName + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(dir);
        var s = new Setup();
        s.Version = f.Version.ToString();
        s.File = Path.Combine(dir, SetupName);
        try
        {
            using (var to = new FileStream(s.File, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                Fetch(f.SetupUrl, to, f.Size, percent);
            // checked through the same handle that then keeps others from changing it
            s.Hold = new FileStream(s.File, FileMode.Open, FileAccess.Read, FileShare.Read);
            if (s.Hold.Length != f.Size) throw new InvalidDataException("The download was cut off. Try again.");
            using (var sha = SHA256.Create())
            {
                string have = BitConverter.ToString(sha.ComputeHash(s.Hold)).Replace("-", "");
                if (!have.Equals(want.Groups[1].Value, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("The download is damaged. Try again.");
            }
            return s;
        }
        catch (Exception)
        {
            s.Dispose();
            throw;
        }
    }

    static Version Parse(string s)
    {
        Match m = Regex.Match(s ?? "", @"^(\d{1,8})\.(\d{1,8})\.(\d{1,8})\z");
        return m.Success ? new Version(int.Parse(m.Groups[1].Value), int.Parse(m.Groups[2].Value),
                                       int.Parse(m.Groups[3].Value)) : null;
    }

    // Tests: the local server. Null: the real thing.
    static Uri TestServer()
    {
        string s = Environment.GetEnvironmentVariable("FOCUSFILTER_RELEASES");
        if (string.IsNullOrEmpty(s)) return null;
        if (!Regex.IsMatch(s, @"^http://(127\.0\.0\.1|localhost)(:\d{1,5})?/?\z"))
            throw new InvalidDataException("FOCUSFILTER_RELEASES must be a local address.");
        return new Uri(s);
    }

    static Found Latest()
    {
        Uri test = TestServer();
        string root = test != null ? test.GetLeftPart(UriPartial.Authority) : "https://api.github.com/repos/" + Repo;
        var r = new JavaScriptSerializer().DeserializeObject(
            Encoding.UTF8.GetString(Read(root + "/releases/latest", 1024 * 1024))) as Dictionary<string, object>;
        if (r == null || !false.Equals(Value(r, "draft")) || !false.Equals(Value(r, "prerelease")))
            throw new InvalidDataException("There is no release.");
        string tag = Value(r, "tag_name") as string ?? "";
        var f = new Found();
        f.Version = tag.StartsWith("v") ? Parse(tag.Substring(1)) : null;
        if (f.Version == null) throw new InvalidDataException("The release has no version number.");
        string from = (test != null ? root : "https://github.com/" + Repo) + "/releases/download/" + tag + "/";
        foreach (object o in Value(r, "assets") as object[] ?? new object[0])
        {
            var a = o as Dictionary<string, object>;
            if (a == null) continue;
            string name = Value(a, "name") as string, url = Value(a, "browser_download_url") as string;
            if (name != SetupName && name != SetupName + ".sha256") continue;
            if (!string.Equals(url, from + name, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("The release points somewhere else.");
            if (name == SetupName) { f.SetupUrl = url; f.Size = Convert.ToInt64(Value(a, "size")); }
            else f.HashUrl = url;
        }
        if (f.SetupUrl == null || f.HashUrl == null || f.Size <= 0 || f.Size > MaxSetup)
            throw new InvalidDataException("The release is not complete.");
        return f;
    }

    static object Value(Dictionary<string, object> d, string key)
    {
        object o;
        return d.TryGetValue(key, out o) ? o : null;
    }

    static byte[] Read(string url, long limit)
    {
        using (var m = new MemoryStream())
        {
            Fetch(url, m, limit, null);
            return m.ToArray();
        }
    }

    // Follows redirects itself, so every address is checked before it is asked
    static HttpWebResponse Open(string url)
    {
        ServicePointManager.SecurityProtocol |= (SecurityProtocolType)3072;   // TLS 1.2
        Uri test = TestServer();
        var u = new Uri(url);
        for (int i = 0; i < 6; i++)
        {
            bool ok = test != null
                ? u.Scheme == test.Scheme && u.Host == test.Host && u.Port == test.Port
                : u.Scheme == "https" && u.IsDefaultPort && Array.IndexOf(Hosts, u.Host) >= 0;
            if (!ok || u.UserInfo != "") throw new InvalidDataException("The download points to an unknown address.");
            var q = (HttpWebRequest)WebRequest.Create(u);
            q.AllowAutoRedirect = false;
            q.UserAgent = "FocusFilter";
            q.Timeout = 10000;
            q.ReadWriteTimeout = 30000;
            if (test != null) q.Proxy = null;
            var a = (HttpWebResponse)q.GetResponse();
            int code = (int)a.StatusCode;
            if (code == 200) return a;
            string next = a.Headers["Location"];
            a.Close();
            if (code < 301 || code > 308 || string.IsNullOrEmpty(next))
                throw new WebException("Unexpected answer " + code);
            u = new Uri(u, next);
        }
        throw new WebException("Too many redirects");
    }

    static void Fetch(string url, Stream to, long limit, Action<int> percent)
    {
        using (HttpWebResponse a = Open(url))
        using (Stream s = a.GetResponseStream())
        {
            var b = new byte[65536];
            long got = 0;
            int last = -1, n;
            while ((n = s.Read(b, 0, b.Length)) > 0)
            {
                got += n;
                if (got > limit) throw new InvalidDataException("The download is larger than it should be.");
                to.Write(b, 0, n);
                int p = (int)(got * 100 / limit);
                if (percent != null && p != last) percent(last = p);
            }
        }
    }

    // An update can't remove the setup it is running from: that happens later, here
    static void RemoveLeftovers()
    {
        try
        {
            foreach (string d in Directory.GetDirectories(Path.GetTempPath(), TempName + "*"))
                if (Directory.GetCreationTimeUtc(d) < DateTime.UtcNow.AddDays(-1)) RemoveFolder(d);
        }
        catch (Exception) { }
    }

    static void RemoveFolder(string dir)
    {
        try { Directory.Delete(dir, true); }
        catch (Exception) { }
    }
}
