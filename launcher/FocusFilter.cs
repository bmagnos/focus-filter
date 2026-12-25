// FocusFilter.exe: double-click to install (first time) and start focusfilter.
// Only a clickable front for start.ps1, which does the work and must sit in the same
// folder. Same options as start.bat. Rebuild with launcher\build.ps1.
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
            if (!File.Exists(script))
                throw new Exception("FocusFilter.exe must stay in the focusfilter folder, next to start.ps1. To start it from the desktop, make a shortcut to it.");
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
