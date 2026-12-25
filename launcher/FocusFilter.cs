// FocusFilter.exe: double-click to install (first time) and start focusfilter.
// Only a clickable front for start.ps1, which does the work and must sit in the same
// folder. If that script is missing or cut off, a good copy is fetched from GitHub, which
// then repairs the rest. Same options as start.bat. Rebuild with launcher\build.ps1.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text;

[assembly: AssemblyTitle("focusfilter")]
[assembly: AssemblyProduct("focusfilter")]
[assembly: AssemblyVersion("1.0.0.0")]

static class Launcher
{
    // Windows' rules for quoting one argument
    static string Quote(string a)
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

    const string LastLine = "# end of start.ps1";

    static bool Complete(string file)
    {
        try { return File.Exists(file) && File.ReadAllText(file).TrimEnd().EndsWith(LastLine); }
        catch (IOException) { return true; }   // in use: not broken
    }

    // A fresh start.ps1 in the user's .focusfilter folder, or null
    static string Fetch()
    {
        try
        {
            string home = Environment.GetEnvironmentVariable("FOCUSFILTER_HOME");
            if (string.IsNullOrEmpty(home))
                home = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".focusfilter");
            string branch = Environment.GetEnvironmentVariable("FOCUSFILTER_BRANCH");
            if (string.IsNullOrEmpty(branch)) branch = "main";
            string dir = Path.Combine(home, "repair");
            Directory.CreateDirectory(dir);
            string file = Path.Combine(dir, "start.ps1");
            System.Net.ServicePointManager.SecurityProtocol = (System.Net.SecurityProtocolType)3072;   // TLS 1.2
            using (var web = new System.Net.WebClient())
                web.DownloadFile("https://raw.githubusercontent.com/bmagnos/focus-filter/" + branch + "/start.ps1", file);
            return Complete(file) ? file : null;
        }
        catch (Exception e)
        {
            Console.Error.WriteLine("Couldn't download it: " + e.Message);
            return null;
        }
    }

    static int Main(string[] args)
    {
        int code = 1;
        try
        {
            Console.Title = "focusfilter";
            // Ctrl+C is for the program inside, which must unmute before it stops
            Console.CancelKeyPress += delegate(object o, ConsoleCancelEventArgs e) { e.Cancel = true; };
            string dir = AppDomain.CurrentDomain.BaseDirectory;
            string script = Path.Combine(dir, "start.ps1");
            if (!Complete(script))
            {
                Console.WriteLine("start.ps1 is missing or damaged. Getting a new one from GitHub...");
                script = Fetch();
                if (script == null)
                    throw new Exception("start.ps1 is missing or damaged. Check the internet connection and try again.");
            }
            var line = new StringBuilder("-NoProfile -ExecutionPolicy Bypass -File " + Quote(script));
            foreach (string a in args) line.Append(' ').Append(Quote(a));
            var info = new ProcessStartInfo(
                Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"), line.ToString());
            info.UseShellExecute = false;   // same window
            info.WorkingDirectory = dir;
            using (var p = Process.Start(info))
            {
                p.WaitForExit();
                code = p.ExitCode;
            }
        }
        catch (Exception e)
        {
            Console.Error.WriteLine("Problem: " + e.Message);
        }
        if (code != 0 && !Console.IsInputRedirected)
        {
            Console.WriteLine("Press any key to close this window.");
            Console.ReadKey(true);
        }
        return code;
    }
}
